"""Control Plane v2 Voice Pipeline Orchestrator for single-pass neural synthesis and 5-Gate verification."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import Any, Optional, Sequence, Union

import httpx

from voice_pipeline.config import settings
from voice_pipeline.control_plane.circuit_breaker import (
    BunkerCircuitBreaker,
    CircuitBreakerOpenError,
)
from voice_pipeline.control_plane.db_wal import AsyncWALCheckpointDB
from voice_pipeline.control_plane.g2p.fst_compiler import TupiG2PCompiler
from voice_pipeline.control_plane.text_sanitizer import (
    SanitizationResult,
    TupiTextSanitizer,
    record_quarantine_entry,
)
from voice_pipeline.control_plane.webdataset_packager import WebDatasetPackager
from voice_pipeline.schemas import (
    AudioFormat,
    EngineChoice,
    SynthesizeAndVerifyRequest,
    SynthesizeAndVerifyResponse,
    UtteranceItem,
)


class PingPongVoiceOrchestrator:
    """Executes bounded-concurrency single-pass `/synthesize_and_verify` calls with WAL & WebDataset."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        db: AsyncWALCheckpointDB,
        packager: WebDatasetPackager,
        circuit_breaker: Optional[BunkerCircuitBreaker] = None,
        g2p: Optional[TupiG2PCompiler] = None,
        sanitizer: Optional[TupiTextSanitizer] = None,
        quarantine_path: Optional[Union[Path, str]] = None,
        max_concurrency: int = 2,
        engine: Optional[EngineChoice] = None,
        audio_format: Optional[AudioFormat] = None,
    ) -> None:
        self.client = client
        self.db = db
        self.packager = packager
        self.circuit_breaker = circuit_breaker or BunkerCircuitBreaker(
            failure_threshold=settings.circuit_breaker_failure_threshold,
            min_batch_size=settings.circuit_breaker_min_batch_size,
        )
        self.g2p = g2p or TupiG2PCompiler()
        self.sanitizer = sanitizer or TupiTextSanitizer()
        self.quarantine_path: Path = (
            Path(quarantine_path)
            if quarantine_path is not None
            else self.packager.output_dir / "corpus_quarantine.jsonl"
        )
        self.max_concurrency: int = max(1, int(max_concurrency))
        self.engine: EngineChoice = engine or settings.synthesis_engine
        self.audio_format: AudioFormat = audio_format or settings.audio_output_format
        self._state_lock = asyncio.Lock()

    def _prepare_item_with_sanitization(
        self, item: UtteranceItem
    ) -> tuple[UtteranceItem, SanitizationResult]:
        """Sanitize raw text pre-G2P/pre-VITS and compile IPA, Guaraní bridge, and Kokoro IPA."""
        san_res = self.sanitizer.sanitize_text(item.raw_text, variant=item.variant)
        sanitized_text = san_res.sanitized_text
        ipa = (
            item.ipa_phonemes.strip()
            if item.ipa_phonemes and item.ipa_phonemes.strip()
            else self.g2p.grapheme_to_ipa(sanitized_text, item.variant)
        )
        guarani_source = sanitized_text or ipa
        guarani_bridge = (
            item.guarani_bridge_text.strip()
            if item.guarani_bridge_text and item.guarani_bridge_text.strip()
            else self.g2p.to_guarani_bridge(guarani_source, item.variant)
        )
        kokoro_ipa = (
            item.kokoro_ipa_text.strip()
            if item.kokoro_ipa_text and item.kokoro_ipa_text.strip()
            else self.g2p.to_kokoro_ipa(ipa, item.variant)
        )
        prepared = item.model_copy(
            update={
                "raw_text": sanitized_text,
                "ipa_phonemes": ipa,
                "guarani_bridge_text": guarani_bridge,
                "kokoro_ipa_text": kokoro_ipa,
            }
        )
        return prepared, san_res

    def _prepare_item(self, item: UtteranceItem) -> UtteranceItem:
        """Compile deterministic IPA, Guaraní bridge, and Kokoro NFD IPA when missing."""
        prepared, _ = self._prepare_item_with_sanitization(item)
        return prepared

    async def process_utterance(
        self,
        item: UtteranceItem,
        *,
        engine: Optional[EngineChoice] = None,
        audio_format: Optional[AudioFormat] = None,
        upsert: bool = True,
    ) -> dict[str, Any]:
        """Run single-pass `/synthesize_and_verify`, decode lossless audio, package & commit WAL."""
        prepared, san_res = self._prepare_item_with_sanitization(item)
        if upsert:
            await self.db.upsert_utterances([prepared])

        if san_res.quarantined:
            async with self._state_lock:
                record_quarantine_entry(
                    self.quarantine_path,
                    utterance_id=item.id,
                    original_text=item.raw_text,
                    sanitized_text=san_res.sanitized_text,
                    variant=item.variant,
                    reasons=san_res.quarantine_reasons,
                    flagged_tokens=san_res.flagged_tokens,
                    metadata={
                        "speaker_id": item.speaker_id,
                        "chapter_id": item.chapter_id,
                        "rag_id": item.rag_id,
                    },
                )
            quarantine_diag: dict[str, Any] = {
                "quarantined": True,
                "quarantine_reasons": list(san_res.quarantine_reasons),
                "flagged_tokens": list(san_res.flagged_tokens),
                "original_raw_text": item.raw_text,
                "sanitized_raw_text": san_res.sanitized_text,
                "sanitization_rules": list(san_res.applied_rules),
            }
            await self.db.update_state(
                item.id,
                "GEMINI_REJECTED",
                failed_gate=None,
                reason=f"QUARANTINED: {', '.join(san_res.quarantine_reasons)}",
                ipa_phonemes=prepared.ipa_phonemes,
                diagnostics_json=quarantine_diag,
            )
            return {
                "id": item.id,
                "status": "QUARANTINED",
                "quarantine_reasons": list(san_res.quarantine_reasons),
                "flagged_tokens": list(san_res.flagged_tokens),
                "original_raw_text": item.raw_text,
                "sanitized_raw_text": san_res.sanitized_text,
            }

        req = SynthesizeAndVerifyRequest(
            id=prepared.id,
            variant=prepared.variant,
            speaker_id=prepared.speaker_id,
            raw_text=prepared.raw_text,
            ipa_phonemes=prepared.ipa_phonemes,
            guarani_bridge_text=prepared.guarani_bridge_text,
            kokoro_ipa_text=prepared.kokoro_ipa_text,
            prosody_tag=prepared.prosody_tag,
            engine=engine or self.engine,
            audio_format=audio_format or self.audio_format,
        )
        extra_headers = settings.remote_headers()
        if extra_headers and "x-colab-token" not in {
            k.lower() for k in self.client.headers.keys()
        }:
            resp = await self.client.post(
                "/synthesize_and_verify",
                json=req.model_dump(),
                headers=extra_headers,
            )
        else:
            resp = await self.client.post("/synthesize_and_verify", json=req.model_dump())
        resp.raise_for_status()
        verified = SynthesizeAndVerifyResponse.model_validate(resp.json())

        diagnostics_payload: dict[str, Any] = {
            "original_raw_text": item.raw_text,
            "sanitized_raw_text": prepared.raw_text,
            "sanitization_rules": list(san_res.applied_rules),
            "guarani_bridge_text": prepared.guarani_bridge_text,
            "kokoro_ipa_text": prepared.kokoro_ipa_text,
            "prosody_tag": prepared.prosody_tag,
            "vad_edge_clean": verified.security_metrics.vad_edge_clean,
        }

        if verified.status == "REJECTED":
            gate = verified.failed_gate or "UNKNOWN"
            reason = verified.failure_reason or f"Rejected at {gate}"
            await self.db.update_state(
                prepared.id,
                "BUNKER_REJECTED",
                failed_gate=gate,
                reason=reason,
                ipa_phonemes=prepared.ipa_phonemes,
                security_metrics=verified.security_metrics,
                engine_used=verified.engine_used,
                recognized_ipa=verified.recognized_ipa,
                sample_rate=verified.sample_rate,
                audio_format=verified.audio_format,
                duration_sec=verified.duration_sec,
                diagnostics_json=diagnostics_payload,
            )
            async with self._state_lock:
                self.circuit_breaker.record_failure(gate)
            return {
                "id": prepared.id,
                "status": "BUNKER_REJECTED",
                "failed_gate": gate,
                "failure_reason": reason,
                "engine_used": verified.engine_used,
                "recognized_ipa": verified.recognized_ipa,
                "sample_rate": verified.sample_rate,
                "audio_format": verified.audio_format,
                "duration_sec": verified.duration_sec,
                "security_metrics": verified.security_metrics.model_dump(),
            }

        if not verified.audio_b64:
            raise ValueError(
                f"Data Plane approved '{prepared.id}' but returned empty audio_b64."
            )
        audio_bytes = base64.b64decode(verified.audio_b64, validate=True)

        async with self._state_lock:
            shard_name = self.packager.add_utterance(
                prepared,
                audio_bytes,
                verified.security_metrics,
                audio_format=verified.audio_format,
                recognized_ipa=verified.recognized_ipa,
                engine_used=verified.engine_used,
                sample_rate=verified.sample_rate,
                duration_sec=verified.duration_sec,
                diagnostics=diagnostics_payload,
            )

        await self.db.update_state(
            prepared.id,
            "APPROVED_PACKAGED",
            ipa_phonemes=prepared.ipa_phonemes,
            shard_name=shard_name,
            security_metrics=verified.security_metrics,
            engine_used=verified.engine_used,
            recognized_ipa=verified.recognized_ipa,
            sample_rate=verified.sample_rate,
            audio_format=verified.audio_format,
            duration_sec=verified.duration_sec,
            diagnostics_json=diagnostics_payload,
        )
        async with self._state_lock:
            self.circuit_breaker.record_success()

        return {
            "id": prepared.id,
            "status": "APPROVED_PACKAGED",
            "shard_name": shard_name,
            "engine_used": verified.engine_used,
            "recognized_ipa": verified.recognized_ipa,
            "sample_rate": verified.sample_rate,
            "audio_format": verified.audio_format,
            "duration_sec": verified.duration_sec,
            "security_metrics": verified.security_metrics.model_dump(),
        }

    async def process_batch(
        self,
        items: Sequence[UtteranceItem],
        *,
        engine: Optional[EngineChoice] = None,
        audio_format: Optional[AudioFormat] = None,
    ) -> dict[str, Any]:
        """Process a batch of utterances with bounded concurrency, WAL resume, and circuit breaker."""
        prepared_items = [self._prepare_item(item) for item in items]
        await self.db.upsert_utterances(prepared_items)

        ordered_outcomes: list[Optional[dict[str, Any]]] = [None] * len(prepared_items)
        pending_work: list[tuple[int, UtteranceItem]] = []
        skipped = 0

        for idx, (orig_item, prep_item) in enumerate(zip(items, prepared_items)):
            existing = await self.db.get_utterance(prep_item.id)
            if existing is not None and existing.get("status") == "APPROVED_PACKAGED":
                skipped += 1
                ordered_outcomes[idx] = {
                    "id": prep_item.id,
                    "status": "APPROVED_PACKAGED",
                    "shard_name": existing.get("shard_name"),
                    "engine_used": existing.get("engine_used") or "",
                    "skipped": True,
                }
            else:
                pending_work.append((idx, orig_item))

        sem = asyncio.Semaphore(self.max_concurrency)
        halt_event = asyncio.Event()

        async def _worker(slot_idx: int, item: UtteranceItem) -> None:
            async with sem:
                if halt_event.is_set() or self.circuit_breaker.is_open:
                    return
                try:
                    outcome = await self.process_utterance(
                        item,
                        engine=engine,
                        audio_format=audio_format,
                        upsert=False,
                    )
                except CircuitBreakerOpenError:
                    halt_event.set()
                    raise
                ordered_outcomes[slot_idx] = outcome

        tasks = [
            asyncio.create_task(_worker(slot_idx, item))
            for slot_idx, item in pending_work
        ]

        try:
            if tasks:
                try:
                    await asyncio.gather(*tasks)
                except CircuitBreakerOpenError:
                    halt_event.set()
                    for t in tasks:
                        if not t.done():
                            t.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    raise
        finally:
            self.packager.flush()

        results = [outcome for outcome in ordered_outcomes if outcome is not None]
        approved = sum(
            1 for r in results if not r.get("skipped") and r.get("status") == "APPROVED_PACKAGED"
        )
        bunker_rejected = sum(1 for r in results if r.get("status") == "BUNKER_REJECTED")
        quarantined = sum(1 for r in results if r.get("status") == "QUARANTINED")
        shards = sorted(
            {
                str(r["shard_name"])
                for r in results
                if not r.get("skipped") and r.get("shard_name")
            }
        )

        return {
            "total": len(prepared_items),
            "approved": approved,
            "gemini_rejected": 0,
            "bunker_rejected": bunker_rejected,
            "quarantined": quarantined,
            "skipped": skipped,
            "shards": shards,
            "results": results,
        }


VoicePipelineOrchestrator = PingPongVoiceOrchestrator

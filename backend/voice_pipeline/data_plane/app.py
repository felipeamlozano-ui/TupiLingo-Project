"""FastAPI Data Plane & 5-Gate Acoustic Bunker service for Node 2 RTX 5060 (no dashboard/aiosqlite)."""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
import json
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from voice_pipeline.config import settings
from voice_pipeline.control_plane.g2p.fst_compiler import TupiG2PCompiler
from voice_pipeline.data_plane.audio_packager import LosslessAudioPackager
from voice_pipeline.data_plane.bunker.bunker_runner import SecurityBunkerRunner
from voice_pipeline.data_plane.cache_manager import RTXCacheManager
from voice_pipeline.data_plane.colab_trainer import ColabTupiVITSTrainer
from voice_pipeline.data_plane.stage1_synthesizer import Stage1RawSynthesizer
from voice_pipeline.data_plane.stage2_enhancer import Stage2AcousticEnhancer
from voice_pipeline.data_plane.vram_pool import RTX5060ModelPool
from voice_pipeline.phonetic_engine import (
    TupiGroundTruthRegistry,
    TupiPhoneticCompiler,
)
from voice_pipeline.phonetic_engine.acoustic_synthesis import apply_formant_nasal_sculpting
from voice_pipeline.phonetic_engine.fidelity_score import compute_phonetic_fidelity_score
from voice_pipeline.phonetic_engine.phonetic_verifier import AcousticPhoneticAnalyzer
from voice_pipeline.schemas import (
    DiscardCacheRequest,
    DiscardCacheResponse,
    SynthesizeAndVerifyRequest,
    SynthesizeAndVerifyResponse,
    TTSSpeakRequest,
    TTSSpeakResponse,
    TrainTupiModelRequest,
    TrainTupiModelResponse,
)

_NEURAL_MODES = frozenset({"REMOTE_GPU", "NEURAL_LOCAL", "REAL"})


def _load_speakers_catalog() -> tuple[list[dict[str, Any]], str]:
    """Load studio reference speakers catalog from `settings.reference_speakers_dir`."""
    candidates = [
        Path("/content/tupilingo/voice_pipeline/reference_speakers"),
        Path(settings.reference_speakers_dir),
        Path(r"C:\TupiLingoNode2\reference_speakers"),
    ]
    for spk_dir in candidates:
        manifest_path = spk_dir / "speakers_manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        entries = payload.get("speakers", payload) if isinstance(payload, dict) else payload
        speakers: list[dict[str, Any]] = []
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict) and entry.get("speaker_id"):
                    wav_name = str(entry.get("file") or f"{entry['speaker_id']}.wav")
                    speakers.append({**entry, "wav_exists": (spk_dir / wav_name).is_file()})
        elif isinstance(entries, dict):
            for spk_id, entry in entries.items():
                if isinstance(entry, dict):
                    wav_name = str(entry.get("file") or f"{spk_id}.wav")
                    speakers.append(
                        {"speaker_id": spk_id, **entry, "wav_exists": (spk_dir / wav_name).is_file()}
                    )
        return speakers, str(spk_dir)
    return [], str(settings.reference_speakers_dir)


def create_data_plane_app(
    cache_dir: Optional[Path] = None,
    mode: Optional[str] = None,
    auth_token: Optional[str] = None,
) -> FastAPI:
    """Create a standalone GPU Data Plane & 5-Gate Acoustic Bunker FastAPI application."""
    effective_mode = mode or settings.execution_mode

    cache_manager = RTXCacheManager(cache_dir=cache_dir)
    model_pool = RTX5060ModelPool()
    model_pool.ensure_initialized(mode=effective_mode)
    stage1_synthesizer = Stage1RawSynthesizer(mode=effective_mode)
    stage2_enhancer = Stage2AcousticEnhancer(mode=effective_mode)
    bunker_runner = SecurityBunkerRunner(mode=effective_mode)
    audio_packager = LosslessAudioPackager()
    speak_packager = LosslessAudioPackager(sample_rate=24000, target_lufs=-18.0)
    trainer = ColabTupiVITSTrainer()
    g2p_compiler = TupiG2PCompiler()
    ground_truth_registry = TupiGroundTruthRegistry()
    phonetic_compiler = TupiPhoneticCompiler()
    phonetic_analyzer = AcousticPhoneticAnalyzer(mode=effective_mode)

    def _compile_phonetic_metadata(
        raw_text: str,
        variant: str,
    ) -> tuple[Optional[Any], dict[str, Any]]:
        clean_text = (raw_text or "").strip()
        if not clean_text:
            return None, {
                "phonetic_ir": None,
                "needs_human_review": False,
            }
        try:
            variante_conv = (
                "TUPI_REVITALIZADO"
                if variant == "TUPI_REVITALIZADO"
                else "TUPI_ANTIGO_CLASSICO"
            )
            record = ground_truth_registry.analyze_word(
                clean_text,
                variante_convencao=variante_conv,
            )
            ir = phonetic_compiler.compile(record)
            ir_summary = {
                "record_id": ir.record_id,
                "ipa_canonica": ir.ipa_canonica,
                "guarani_bridge_sequence": ir.guarani_bridge_sequence,
                "espeak_ipa_sequence": ir.espeak_ipa_sequence,
                "num_segments": len(ir.segments),
                "diacritics_preserved": ir.diacritics_preserved,
                "ambiguous_segments": list(ir.ambiguous_segments),
            }
            return ir, {
                "phonetic_ir": ir_summary,
                "needs_human_review": bool(record.needs_human_review),
            }
        except Exception:
            return None, {
                "phonetic_ir": None,
                "needs_human_review": False,
            }

    def _evaluate_phonetic_fidelity(
        audio_bytes: bytes,
        ir: Optional[Any],
        *,
        recognized_ipa: Optional[str] = None,
        bunker_metrics: Optional[dict[str, Any]] = None,
    ) -> Optional[dict[str, Any]]:
        if ir is None or not audio_bytes:
            return None
        try:
            measurements = phonetic_analyzer.analyze(
                audio_bytes,
                ir,
                recognized_ipa=recognized_ipa,
                bunker_metrics=bunker_metrics,
            )
            report = compute_phonetic_fidelity_score(measurements, ir)
            return {
                "global_score": report.global_score,
                "approved": report.approved,
                "critical_failures": list(report.critical_failures),
                "confidence": report.confidence,
            }
        except Exception:
            return None

    def _ensure_shared_registry() -> None:
        if effective_mode in _NEURAL_MODES:
            registry = model_pool.get_engine_registry()
            stage1_synthesizer.set_engine_registry(registry)
            bunker_runner.set_engine_registry(registry)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        application.state.model_pool.ensure_initialized(mode=effective_mode)
        if effective_mode in _NEURAL_MODES:
            await asyncio.to_thread(
                application.state.model_pool.warmup_neural_models,
                bunker_runner=application.state.bunker_runner,
            )
            _ensure_shared_registry()
        yield

    application = FastAPI(
        title="TupiLingo RTX 5060 Neural Data Plane & 5-Gate Acoustic Bunker",
        version="2.0.0",
        lifespan=lifespan,
    )
    application.state.execution_mode = effective_mode
    application.state.cache_manager = cache_manager
    application.state.model_pool = model_pool
    application.state.stage1_synthesizer = stage1_synthesizer
    application.state.stage2_enhancer = stage2_enhancer
    application.state.bunker_runner = bunker_runner
    application.state.audio_packager = audio_packager
    application.state.speak_packager = speak_packager
    application.state.trainer = trainer
    application.state.g2p_compiler = g2p_compiler
    application.state.ground_truth_registry = ground_truth_registry
    application.state.phonetic_compiler = phonetic_compiler
    application.state.phonetic_analyzer = phonetic_analyzer

    if auth_token:
        @application.middleware("http")
        async def _verify_colab_token(request: Request, call_next: Any):
            if request.headers.get("x-colab-token") != auth_token:
                return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
            return await call_next(request)

    @application.post("/synthesize_and_verify", response_model=SynthesizeAndVerifyResponse)
    async def synthesize_and_verify(
        req: SynthesizeAndVerifyRequest,
    ) -> SynthesizeAndVerifyResponse:
        """Single-pass neural TTS synthesis, studio normalization, lossless packaging & 5-Gate Bunker."""
        if effective_mode in _NEURAL_MODES:
            _ensure_shared_registry()

        try:
            async with application.state.model_pool.stage1_lock:
                st1 = await asyncio.to_thread(
                    application.state.stage1_synthesizer.synthesize_waveform,
                    req.ipa_phonemes,
                    req.speaker_id,
                    req.variant,
                    req.raw_text,
                    guarani_bridge_text=req.guarani_bridge_text,
                    kokoro_ipa_text=req.kokoro_ipa_text,
                    engine=req.engine,
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if effective_mode in _NEURAL_MODES:
            application.state.model_pool.mark_slot_loaded("stage1_engine", True)

        async with application.state.model_pool.stage2_lock:
            conditioned, _, out_sr = await asyncio.to_thread(
                application.state.stage2_enhancer.condition_waveform,
                st1.samples,
                st1.sample_rate,
            )
            packed = await application.state.audio_packager.package_async(
                conditioned,
                out_sr,
                audio_format=req.audio_format,
                normalize=False,
            )
            if effective_mode in _NEURAL_MODES:
                application.state.model_pool.mark_slot_loaded("stage2_enhancer", True)

        async with application.state.model_pool.bunker_lock:
            eval_res = await asyncio.to_thread(
                application.state.bunker_runner.evaluate_detailed,
                packed.audio_bytes,
                req.ipa_phonemes,
                req.speaker_id,
                req.variant,
                engine_used=st1.engine_used,
            )
            if effective_mode in _NEURAL_MODES:
                for slot in ("gate2_xlsr", "gate3_dnsmos", "gate4_ecapa", "gate5_silero"):
                    application.state.model_pool.mark_slot_loaded(slot, True)

        ir, phonetic_meta = await asyncio.to_thread(
            _compile_phonetic_metadata,
            req.raw_text,
            req.variant,
        )
        fidelity_summary = await asyncio.to_thread(
            _evaluate_phonetic_fidelity,
            packed.audio_bytes,
            ir,
            recognized_ipa=eval_res.recognized_ipa,
            bunker_metrics=eval_res.security_metrics.model_dump(),
        )
        diagnostics = {
            **phonetic_meta,
            "phonetic_fidelity": fidelity_summary,
        }

        if not eval_res.approved:
            resp = SynthesizeAndVerifyResponse(
                id=req.id,
                status="REJECTED",
                failed_gate=eval_res.failed_gate,  # type: ignore[arg-type]
                failure_reason=eval_res.failure_reason,
                engine_used=st1.engine_used,
                recognized_ipa=eval_res.recognized_ipa,
                sample_rate=packed.sample_rate,
                audio_format=req.audio_format,
                duration_sec=packed.duration_sec,
                audio_b64="",
                security_metrics=eval_res.security_metrics,
            )
            payload = resp.model_dump()
            payload["security_metrics"]["diagnostics"] = diagnostics
            payload.update(diagnostics)
            return JSONResponse(content=payload)

        await asyncio.to_thread(
            application.state.trainer.record_approved_sample,
            req.id,
            req.raw_text,
            req.guarani_bridge_text or "",
            req.ipa_phonemes,
            req.speaker_id,
            packed.audio_bytes,
            req.audio_format,
            packed.sample_rate,
        )

        audio_b64 = base64.b64encode(packed.audio_bytes).decode("ascii")
        resp = SynthesizeAndVerifyResponse(
            id=req.id,
            status="APPROVED_ALL_5_GATES",
            failed_gate=None,
            failure_reason=None,
            engine_used=st1.engine_used,
            recognized_ipa=eval_res.recognized_ipa,
            sample_rate=packed.sample_rate,
            audio_format=req.audio_format,
            duration_sec=packed.duration_sec,
            audio_b64=audio_b64,
            security_metrics=eval_res.security_metrics,
        )
        payload = resp.model_dump()
        payload["security_metrics"]["diagnostics"] = diagnostics
        payload.update(diagnostics)
        return JSONResponse(content=payload)

    @application.get("/speakers")
    async def speakers() -> dict[str, Any]:
        """List loaded studio reference speakers available on Node 2."""
        speaker_list, spk_dir = _load_speakers_catalog()
        return {
            "speakers": speaker_list,
            "count": len(speaker_list),
            "reference_speakers_dir": spk_dir,
        }

    @application.post("/train_tupi_model", response_model=TrainTupiModelResponse)
    async def train_tupi_model(req: TrainTupiModelRequest) -> TrainTupiModelResponse:
        """Fine-tune the MMS-VITS Tupi model on approved recorded samples."""
        if effective_mode in _NEURAL_MODES:
            _ensure_shared_registry()
            registry = application.state.model_pool.get_engine_registry()
        else:
            registry = None

        async with application.state.model_pool.stage1_lock:
            return await asyncio.to_thread(
                application.state.trainer.train,
                req,
                mode=effective_mode,
                engine_registry=registry,
            )

    @application.get("/train_status")
    async def train_status() -> dict[str, Any]:
        """Return current Colab VITS trainer status and recorded dataset count."""
        return application.state.trainer.get_status()

    @application.post("/api/tts/speak", response_model=TTSSpeakResponse)
    async def tts_speak(req: TTSSpeakRequest) -> TTSSpeakResponse:
        """Compile Tupi text via G2P and synthesize lossless audio via Stage 1 + packager."""
        ipa_expected = application.state.g2p_compiler.grapheme_to_ipa(
            req.text_tupi,
            variant=req.variant,
        )
        guarani_bridge = application.state.g2p_compiler.to_guarani_bridge(
            req.text_tupi,
            variant=req.variant,
        )

        checkpoint_loaded = False
        ckpt_path = application.state.trainer.resolve_checkpoint_path()
        if req.use_trained_checkpoint and ckpt_path.is_file():
            if effective_mode in _NEURAL_MODES:
                _ensure_shared_registry()
                registry = application.state.model_pool.get_engine_registry()
                mms_engine = getattr(registry, "_engines", {}).get("mms_grn_direct")
                if mms_engine is not None:
                    if hasattr(mms_engine, "load_checkpoint") and not getattr(
                        mms_engine, "_checkpoint_loaded", False
                    ):
                        await asyncio.to_thread(mms_engine.load_checkpoint, ckpt_path)
                    checkpoint_loaded = bool(getattr(mms_engine, "_checkpoint_loaded", True))
                else:
                    checkpoint_loaded = bool(
                        application.state.trainer.get_status().get("checkpoint_loaded", False)
                    )
            else:
                checkpoint_loaded = True

        if effective_mode in _NEURAL_MODES:
            _ensure_shared_registry()

        try:
            async with application.state.model_pool.stage1_lock:
                st1 = await asyncio.to_thread(
                    application.state.stage1_synthesizer.synthesize_waveform,
                    ipa_expected,
                    req.speaker_id,
                    req.variant,
                    req.text_tupi,
                    guarani_bridge_text=guarani_bridge,
                    engine=req.engine,
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        ir, phonetic_meta = await asyncio.to_thread(
            _compile_phonetic_metadata,
            req.text_tupi,
            req.variant,
        )
        samples_to_pack = st1.samples
        sculpted = False
        if req.engine in (None, "auto", "mms_grn_direct") and ir is not None:
            samples_to_pack = await asyncio.to_thread(
                apply_formant_nasal_sculpting,
                st1.samples,
                st1.sample_rate,
                ir,
            )
            sculpted = True

        packed = await application.state.speak_packager.package_async(
            samples_to_pack,
            st1.sample_rate,
            audio_format=req.audio_format,
            normalize=True,
        )
        fidelity_summary = await asyncio.to_thread(
            _evaluate_phonetic_fidelity,
            packed.audio_bytes,
            ir,
        )
        audio_b64 = base64.b64encode(packed.audio_bytes).decode("ascii")
        resp = TTSSpeakResponse(
            text_tupi=req.text_tupi,
            variant=req.variant,
            ipa_expected=ipa_expected,
            guarani_bridge=guarani_bridge,
            speaker_id=req.speaker_id,
            engine_used=st1.engine_used,
            checkpoint_loaded=checkpoint_loaded,
            audio_format=req.audio_format,
            sample_rate=packed.sample_rate,
            duration_sec=packed.duration_sec,
            audio_b64=audio_b64,
        )
        payload = resp.model_dump()
        payload.update(phonetic_meta)
        payload["phonetic_fidelity"] = fidelity_summary
        payload["formant_sculpting_applied"] = sculpted
        return JSONResponse(content=payload)

    @application.get("/health")
    async def health() -> dict[str, Any]:
        """Return live RTX 5060 VRAM/CUDA telemetry and resident model state."""
        telemetry = application.state.model_pool.get_telemetry()
        trainer_status = application.state.trainer.get_status()
        speaker_list, _ = _load_speakers_catalog()
        return {
            **telemetry,
            "status": "ok",
            "mode": application.state.execution_mode,
            "execution_mode": application.state.execution_mode,
            "device": telemetry.get("device") or trainer_status["device"],
            "trainer_status": trainer_status,
            "default_auto_engine": "mms_grn_direct",
            "supported_engines": ["mms_grn_direct", "kokoro_ipa", "mms_grn_seedvc"],
            "reference_speakers_count": len(speaker_list),
            "active_cache_tokens": application.state.cache_manager.active_tokens_count(),
            "vram_telemetry": telemetry,
        }

    @application.post("/discard_cache", response_model=DiscardCacheResponse)
    async def discard_cache(req: DiscardCacheRequest) -> DiscardCacheResponse:
        deleted = application.state.cache_manager.discard(req.token)
        return DiscardCacheResponse(deleted=deleted)

    return application


app = create_data_plane_app()

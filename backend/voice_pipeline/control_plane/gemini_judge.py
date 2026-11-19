"""Async Gemini 2.5 Flash pre-auditor for Stage 1 raw WAV synthesis."""

from __future__ import annotations

import asyncio
import inspect
import io
import os
import re
import struct
import wave
from typing import Awaitable, Callable, Optional, Union

import numpy as np

from voice_pipeline.config import settings
from voice_pipeline.schemas import GeminiPreAuditResult, UtteranceItem

OverrideAuditor = Callable[
    [UtteranceItem, bytes],
    Union[GeminiPreAuditResult, Awaitable[GeminiPreAuditResult]],
]

_IPA_STRIP_RE = re.compile(r"[/ˈˌ.\s]+")


def _extract_wav_audio_format(raw_wav_bytes: bytes) -> Optional[int]:
    """Read the WAVE fmt subchunk audio_format tag (1=PCM, 3=IEEE float)."""
    if len(raw_wav_bytes) < 12 or raw_wav_bytes[:4] != b"RIFF" or raw_wav_bytes[8:12] != b"WAVE":
        return None
    offset = 12
    total_len = len(raw_wav_bytes)
    while offset + 8 <= total_len:
        chunk_id = raw_wav_bytes[offset : offset + 4]
        chunk_size = struct.unpack_from("<I", raw_wav_bytes, offset + 4)[0]
        payload_start = offset + 8
        if chunk_id == b"fmt " and payload_start + 2 <= total_len:
            return struct.unpack_from("<H", raw_wav_bytes, payload_start)[0]
        # RIFF chunks are word-aligned (padded to even byte boundary)
        offset = payload_start + chunk_size + (chunk_size & 1)
    return None


def _count_expected_phonetic_units(utterance: UtteranceItem) -> int:
    """Estimate phonetic unit count from IPA when present, else from orthographic text."""
    ipa_clean = _IPA_STRIP_RE.sub("", utterance.ipa_phonemes or "")
    if ipa_clean:
        return max(1, len(ipa_clean))
    text_clean = re.sub(r"\s+", "", utterance.raw_text or "")
    return max(1, len(text_clean))


class GeminiProsodyJudge:
    """Pre-audits Stage 1 raw WAVs before Stage 2 Bunker verification."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model_name: str = "gemini-2.5-flash",
        max_concurrency: int = 4,
        max_retries: int = 3,
        base_backoff_sec: float = 0.5,
        override_auditor: Optional[OverrideAuditor] = None,
        execution_mode: Optional[str] = None,
    ) -> None:
        self.api_key: str = (
            api_key
            if api_key is not None
            else (getattr(settings, "gemini_api_key", None) or os.getenv("GEMINI_API_KEY") or "")
        )
        self.model_name = model_name
        self.max_retries = max(1, max_retries)
        self.base_backoff_sec = max(0.0, base_backoff_sec)
        self.override_auditor = override_auditor
        self.execution_mode = execution_mode
        self._semaphore = asyncio.Semaphore(max(1, max_concurrency))
        self._genai_client: Any = None

    def _effective_mode(self) -> str:
        return self.execution_mode or settings.execution_mode

    def _local_deterministic_audit(
        self,
        utterance: UtteranceItem,
        raw_wav_bytes: bytes,
    ) -> GeminiPreAuditResult:
        """Validate WAV header, non-silence, and duration compatibility deterministically."""
        if not raw_wav_bytes or len(raw_wav_bytes) < 44:
            return GeminiPreAuditResult(
                approved=False,
                phonetic_score=0.0,
                reason="Invalid WAV payload: empty or shorter than RIFF/WAVE header.",
            )

        audio_format = _extract_wav_audio_format(raw_wav_bytes)
        if audio_format is None:
            return GeminiPreAuditResult(
                approved=False,
                phonetic_score=0.0,
                reason="Invalid WAV container: missing RIFF/WAVE header or fmt chunk.",
            )

        try:
            with wave.open(io.BytesIO(raw_wav_bytes), "rb") as wf:
                nchannels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                framerate = wf.getframerate()
                nframes = wf.getnframes()
                frames = wf.readframes(nframes)
        except (wave.Error, EOFError, struct.error) as exc:
            return GeminiPreAuditResult(
                approved=False,
                phonetic_score=0.0,
                reason=f"Corrupt WAV stream: {exc}",
            )

        if nchannels not in (1, 2) or sampwidth not in (2, 4) or framerate < 8000 or nframes <= 0:
            return GeminiPreAuditResult(
                approved=False,
                phonetic_score=0.0,
                reason=(
                    f"Unsupported or empty WAV geometry: channels={nchannels}, "
                    f"sampwidth={sampwidth}, rate={framerate}, frames={nframes}."
                ),
            )

        if sampwidth == 2:
            samples = np.frombuffer(frames, dtype=np.int16).astype(np.float64) / 32768.0
        elif audio_format == 3:
            samples = np.frombuffer(frames, dtype=np.float32).astype(np.float64)
        else:
            samples = np.frombuffer(frames, dtype=np.int32).astype(np.float64) / 2147483648.0

        if samples.size == 0 or not np.all(np.isfinite(samples)):
            return GeminiPreAuditResult(
                approved=False,
                phonetic_score=0.0,
                reason="WAV contains no finite PCM samples.",
            )

        if nchannels == 2:
            usable = (samples.size // 2) * 2
            samples = samples[:usable].reshape(-1, 2).mean(axis=1)

        peak = float(np.max(np.abs(samples)))
        rms = float(np.sqrt(np.mean(samples * samples)))
        if peak < 1e-4 or rms < 1e-4:
            return GeminiPreAuditResult(
                approved=False,
                phonetic_score=0.0,
                reason=f"Audio is silent or near-zero energy (peak={peak:.6f}, rms={rms:.6f}).",
            )

        active_sec = float(np.sum(np.abs(samples) > 1e-3)) / float(framerate)
        if active_sec < 0.02:
            return GeminiPreAuditResult(
                approved=False,
                phonetic_score=0.0,
                reason=f"Insufficient active speech duration ({active_sec:.3f}s).",
            )

        duration_sec = float(nframes) / float(framerate)
        expected_units = _count_expected_phonetic_units(utterance)
        min_duration_sec = max(0.04, expected_units * 0.025)
        max_duration_sec = max(15.0, expected_units * 2.0 + 3.0)
        if duration_sec < min_duration_sec or duration_sec > max_duration_sec:
            return GeminiPreAuditResult(
                approved=False,
                phonetic_score=0.25,
                reason=(
                    f"Duration {duration_sec:.3f}s incompatible with {expected_units} "
                    f"phonetic units (expected [{min_duration_sec:.3f}s, {max_duration_sec:.3f}s])."
                ),
            )

        score = round(min(0.99, 0.88 + min(rms, 0.20) * 0.50), 4)
        return GeminiPreAuditResult(
            approved=True,
            phonetic_score=score,
            reason="LAB_SYNTH deterministic WAV pre-audit passed.",
        )

    def _get_genai_client(self) -> Any:
        if self._genai_client is None:
            from google import genai

            self._genai_client = genai.Client(api_key=self.api_key)
        return self._genai_client

    async def _call_gemini_api(
        self,
        utterance: UtteranceItem,
        raw_wav_bytes: bytes,
    ) -> GeminiPreAuditResult:
        """Audit Stage 1 audio via google-genai (gemini-2.5-flash) with semaphore & backoff."""
        from google.genai import types

        client = self._get_genai_client()
        prompt = (
            "You are a Tupi-Guarani philology audio pre-auditor.\n"
            f"Variant: {utterance.variant}\n"
            f"Orthographic text: {utterance.raw_text}\n"
            f"Expected IPA: {utterance.ipa_phonemes}\n"
            f"Prosody tag: {utterance.prosody_tag}\n"
            "Inspect the attached WAV audio for: (1) audible speech matching the utterance length "
            "(not silent/truncated/corrupt), (2) absence of gross hallucinations or clipping, "
            "and (3) plausible articulation of Tupi phonology (glottal stop, central vowel, nasals). "
            "Return JSON matching the GeminiPreAuditResult schema."
        )
        audio_part = types.Part.from_bytes(data=raw_wav_bytes, mime_type="audio/wav")
        config = types.GenerateContentConfig(
            temperature=0.0,
            response_mime_type="application/json",
            response_schema=GeminiPreAuditResult,
        )

        last_exc: Optional[Exception] = None
        for attempt in range(self.max_retries):
            try:
                async with self._semaphore:
                    response = await client.aio.models.generate_content(
                        model=self.model_name,
                        contents=[audio_part, prompt],
                        config=config,
                    )
                if not response.text:
                    raise ValueError("Empty response text from Gemini pre-auditor.")
                return GeminiPreAuditResult.model_validate_json(response.text)
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < self.max_retries:
                    await asyncio.sleep(self.base_backoff_sec * (2**attempt))

        raise RuntimeError(
            f"Gemini pre-audit failed after {self.max_retries} attempts: {last_exc}"
        ) from last_exc

    async def audit_raw_wav(
        self,
        utterance: UtteranceItem,
        raw_wav_bytes: bytes,
    ) -> GeminiPreAuditResult:
        """Audit Stage 1 raw WAV bytes via override hook, LAB_SYNTH rules, or Gemini 2.5 Flash."""
        if self.override_auditor is not None:
            result = self.override_auditor(utterance, raw_wav_bytes)
            if inspect.isawaitable(result):
                return await result
            return result

        if self._effective_mode() == "LAB_SYNTH" or not self.api_key.strip():
            return self._local_deterministic_audit(utterance, raw_wav_bytes)

        return await self._call_gemini_api(utterance, raw_wav_bytes)

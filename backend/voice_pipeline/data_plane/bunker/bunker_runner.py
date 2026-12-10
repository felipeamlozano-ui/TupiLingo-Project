"""Sequential 5-Gate Security Bunker orchestrator returning full acoustic metrics and diagnostics."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence

import numpy as np

from voice_pipeline.config import settings
from voice_pipeline.data_plane.audio_packager import DecodedAudio, decode_audio_bytes
from voice_pipeline.data_plane.bunker.gate1_dsp import Gate1DSPValidator, Gate1Result
from voice_pipeline.data_plane.bunker.gate2_per import Gate2PhoneticValidator, Gate2Result
from voice_pipeline.data_plane.bunker.gate3_mos import Gate3MOSJudge, Gate3Result
from voice_pipeline.data_plane.bunker.gate4_speaker import Gate4SpeakerVerifier, Gate4Result
from voice_pipeline.data_plane.bunker.gate5_vad_edges import Gate5Result, Gate5VADEdgeInspector
from voice_pipeline.schemas import SecurityMetrics


@dataclass(frozen=True)
class BunkerEvaluation:
    """Complete 5-Gate Bunker result including recognized IPA, LUFS, and failure diagnostics."""

    approved: bool
    failed_gate: Optional[str]
    failure_reason: Optional[str]
    recognized_ipa: str
    duration_sec: float
    sample_rate: int
    security_metrics: SecurityMetrics
    gate1: Optional[Gate1Result] = None
    gate2: Optional[Gate2Result] = None
    gate3: Optional[Gate3Result] = None
    gate4: Optional[Gate4Result] = None
    gate5: Optional[Gate5Result] = None


class SecurityBunkerRunner:
    """Runs Gates 1 -> 2 -> 3 -> 4 -> 5 sequentially without RIFF chunk cheating."""

    def __init__(
        self,
        mode: Optional[str] = None,
        *,
        gate2_recognizer_fn: Optional[Callable[[DecodedAudio, str], Sequence[str] | str]] = None,
        gate4_embedding_fn: Optional[Callable[[DecodedAudio], np.ndarray]] = None,
    ) -> None:
        self._mode_override = mode
        self.gate1 = Gate1DSPValidator()
        self.gate2 = Gate2PhoneticValidator(mode=mode, recognizer_fn=gate2_recognizer_fn)
        self.gate3 = Gate3MOSJudge(mode=mode)
        self.gate4 = Gate4SpeakerVerifier(mode=mode, embedding_fn=gate4_embedding_fn)
        self.gate5 = Gate5VADEdgeInspector(mode=mode)

    @property
    def mode(self) -> str:
        return self._mode_override or settings.execution_mode

    def warmup(self, engine_registry: Any = None) -> None:
        """Eagerly load resident Gate 2/3/4/5 models in neural mode."""
        self.gate2.warmup()
        self.gate3.warmup()
        self.gate4.warmup(engine_registry=engine_registry)
        self.gate5.warmup()

    def set_engine_registry(self, registry: Any) -> None:
        """Share resident synthesis registry with Gate 4 for engine centroid verification."""
        self.gate4.set_engine_registry(registry)

    def evaluate_detailed(
        self,
        audio_bytes: bytes,
        expected_ipa: str,
        speaker_id: str,
        variant: str,
        *,
        engine_used: Optional[str] = None,
        expected_duration_ms: Optional[float] = None,
    ) -> BunkerEvaluation:
        """Evaluate audio through all 5 gates and return full diagnostic BunkerEvaluation."""
        _ = variant
        try:
            decoded = decode_audio_bytes(audio_bytes)
        except (ValueError, RuntimeError) as exc:
            reason = f"Audio container decode failure: {exc}"
            return BunkerEvaluation(
                approved=False,
                failed_gate="GATE_1_DSP",
                failure_reason=reason,
                recognized_ipa="",
                duration_sec=0.0,
                sample_rate=0,
                security_metrics=SecurityMetrics(
                    per=0.0,
                    utmos=0.0,
                    dnsmos=0.0,
                    speaker_sim=0.0,
                    raw_ctc_per=None,
                    glottal_stop_score=None,
                    central_vowel_f2_score=None,
                    vad_edge_clean=False,
                    lufs=-120.0,
                ),
            )

        g1 = self.gate1.validate(audio_bytes, expected_ipa, decoded=decoded)
        try:
            g2 = self.gate2.validate(
                audio_bytes,
                expected_ipa,
                decoded=decoded,
                expected_duration_ms=expected_duration_ms,
            )
        except TypeError:
            g2 = self.gate2.validate(audio_bytes, expected_ipa, decoded=decoded)
        g3 = self.gate3.evaluate(audio_bytes, decoded=decoded)
        g4 = self.gate4.verify(audio_bytes, speaker_id, decoded=decoded, engine_used=engine_used)
        g5 = self.gate5.inspect(audio_bytes, decoded=decoded)

        failed_gate: Optional[str] = None
        failure_reason: Optional[str] = None
        if not g1.passed:
            failed_gate = "GATE_1_DSP"
            failure_reason = g1.reason
        elif not g2.passed:
            failed_gate = "GATE_2_PER"
            failure_reason = g2.reason
        elif not g3.passed:
            failed_gate = "GATE_3_MOS"
            failure_reason = g3.reason
        elif not g4.passed:
            failed_gate = "GATE_4_SPEAKER"
            failure_reason = g4.reason
        elif not g5.passed:
            failed_gate = "GATE_5_VAD_EDGES"
            failure_reason = g5.reason

        metrics = SecurityMetrics(
            per=round(g2.per, 6),
            utmos=round(g3.utmos, 4),
            dnsmos=round(g3.dnsmos, 4),
            speaker_sim=round(g4.speaker_sim, 4),
            raw_ctc_per=round(g2.raw_ctc_per, 6),
            glottal_stop_score=g2.glottal_stop_score,
            central_vowel_f2_score=g2.central_vowel_f2_score,
            vad_edge_clean=g5.vad_edge_clean,
            lufs=round(g1.lufs, 3),
        )
        return BunkerEvaluation(
            approved=(failed_gate is None),
            failed_gate=failed_gate,
            failure_reason=failure_reason,
            recognized_ipa=g2.recognized_ipa,
            duration_sec=round(decoded.duration_sec, 4),
            sample_rate=decoded.sample_rate,
            security_metrics=metrics,
            gate1=g1,
            gate2=g2,
            gate3=g3,
            gate4=g4,
            gate5=g5,
        )

    def evaluate(
        self,
        audio_bytes: bytes,
        expected_ipa: str,
        speaker_id: str,
        variant: str,
        *,
        engine_used: Optional[str] = None,
        expected_duration_ms: Optional[float] = None,
    ) -> tuple[bool, Optional[str], SecurityMetrics]:
        """Evaluate audio through all 5 gates and return `(approved, failed_gate, metrics)`."""
        res = self.evaluate_detailed(
            audio_bytes,
            expected_ipa,
            speaker_id,
            variant,
            engine_used=engine_used,
            expected_duration_ms=expected_duration_ms,
        )
        return res.approved, res.failed_gate, res.security_metrics

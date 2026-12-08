"""PhoneticQualityGate combining acoustic signal checks and phonetic/Navarro-reference checks."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional, Sequence, Union

import numpy as np
from pydantic import BaseModel, Field

from voice_pipeline.phonetic_engine.verification.acoustic_verifier import (
    AcousticCheckConfig,
    AcousticCheckResult,
    AcousticVerifier,
)
from voice_pipeline.phonetic_engine.verification.phonetic_verifier_v2 import (
    NavarroReferenceComparison,
    PhoneticCheckResult,
    PhoneticVerifierV2,
)


class QualityGateDecision(BaseModel):
    """Final quality gate verdict for a single audio sample."""

    status: Literal["approved", "rejected", "pending_review"]
    quality_score: float = Field(ge=0.0, le=100.0)
    confidence: float = Field(ge=0.0, le=1.0)
    acoustic_result: AcousticCheckResult
    phonetic_result: Optional[PhoneticCheckResult] = None
    reference_comparison: Optional[NavarroReferenceComparison] = None
    reasons: list[str] = Field(default_factory=list)
    critical_failures: list[str] = Field(default_factory=list)


class PhoneticQualityGate:
    """Orchestrates AcousticVerifier + PhoneticVerifierV2 with strict non-forcing gating."""

    def __init__(
        self,
        acoustic_config: Optional[AcousticCheckConfig] = None,
        navarro_words: Optional[set[str]] = None,
        min_approval_score: float = 70.0,
        min_approval_confidence: float = 0.65,
    ) -> None:
        self.acoustic_verifier = AcousticVerifier(config=acoustic_config)
        self.phonetic_verifier = PhoneticVerifierV2(navarro_words=navarro_words)
        self.min_approval_score = min_approval_score
        self.min_approval_confidence = min_approval_confidence

    def evaluate(
        self,
        audio: Union[str, Path, np.ndarray],
        sample_rate: Optional[int] = None,
        word: str = "",
        ipa: str = "",
        expected_phonemes: Optional[Sequence[str]] = None,
        recognized_phonemes: Optional[Sequence[str]] = None,
        reference_audio: Optional[Union[str, Path, np.ndarray]] = None,
        reference_sample_rate: Optional[int] = None,
        reference_recording_id: Optional[str] = None,
        in_navarro_corpus: Optional[bool] = None,
    ) -> QualityGateDecision:
        """Evaluate audio through acoustic and phonetic gates.

        Uncertain items are routed to ``pending_review``; approval is never forced.
        """
        if isinstance(audio, (str, Path)):
            acoustic_res = self.acoustic_verifier.verify_file(audio)
        else:
            if sample_rate is None:
                raise ValueError("sample_rate is required when passing numpy array")
            acoustic_res = self.acoustic_verifier.verify_array(audio, sample_rate)

        if not acoustic_res.file_integrity_ok or acoustic_res.status == "fail":
            return QualityGateDecision(
                status="rejected",
                quality_score=acoustic_res.score,
                confidence=0.95,
                acoustic_result=acoustic_res,
                phonetic_result=None,
                reference_comparison=None,
                reasons=list(acoustic_res.issues),
                critical_failures=list(acoustic_res.issues),
            )

        phonetic_res = self.phonetic_verifier.verify(
            audio=audio,
            sample_rate=sample_rate,
            word=word,
            ipa=ipa,
            expected_phonemes=expected_phonemes,
            recognized_phonemes=recognized_phonemes,
            reference_audio=reference_audio,
            reference_sample_rate=reference_sample_rate,
            reference_recording_id=reference_recording_id,
            in_navarro_corpus=in_navarro_corpus,
        )

        combined_score = round(0.40 * acoustic_res.score + 0.60 * phonetic_res.score, 2)
        critical_failures = list(acoustic_res.issues) + list(phonetic_res.critical_failures)
        reasons = list(acoustic_res.warnings) + list(phonetic_res.uncertain_cues) + list(phonetic_res.notes)

        if critical_failures or phonetic_res.status == "fail":
            status: Literal["approved", "rejected", "pending_review"] = "rejected"
        elif (
            acoustic_res.status == "warn"
            or phonetic_res.status == "warn"
            or phonetic_res.uncertain_cues
            or combined_score < self.min_approval_score
            or phonetic_res.confidence < self.min_approval_confidence
        ):
            status = "pending_review"
        else:
            status = "approved"

        return QualityGateDecision(
            status=status,
            quality_score=combined_score,
            confidence=phonetic_res.confidence,
            acoustic_result=acoustic_res,
            phonetic_result=phonetic_res,
            reference_comparison=phonetic_res.reference_comparison,
            reasons=reasons,
            critical_failures=critical_failures,
        )

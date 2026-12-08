"""Independent Blind Auditor v2 for Tupi Antigo speech verification.

Performs blind verification combining acoustic, phonological, and reference cues
without seeing prior quality gate scores or approval flags.
Uncertain items are ALWAYS routed to ``pending_review`` (never forces approval).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, Optional, Sequence, Union

import numpy as np
from pydantic import BaseModel, Field

from voice_pipeline.phonetic_engine.verification.acoustic_verifier import AcousticVerifier
from voice_pipeline.phonetic_engine.verification.phonetic_verifier_v2 import PhoneticVerifierV2
from voice_pipeline.phonetic_engine.verification.quality_gate import QualityGateDecision

_FORBIDDEN_BLIND_KEYS = frozenset(
    {"quality_score", "status", "approved", "gate_decision", "phonetic_quality_status"}
)


class BlindAuditReport(BaseModel):
    """Result of blind independent audit."""

    sample_id: Optional[str] = None
    audit_status: Literal["approved", "rejected", "pending_review"]
    confidence: float = Field(ge=0.0, le=1.0)
    acoustic_cues_ok: bool
    phonological_cues_ok: bool
    reference_cues_ok: Optional[bool] = None
    uncertainty_reasons: list[str] = Field(default_factory=list)
    critical_failures: list[str] = Field(default_factory=list)


def strip_prior_verdict(metadata: dict[str, Any]) -> dict[str, Any]:
    """Return a blind copy of sample metadata with prior gate verdicts removed."""
    return {k: v for k, v in metadata.items() if k not in _FORBIDDEN_BLIND_KEYS}


class IndependentAuditorV2:
    """Blind verifier combining acoustic, phonological, and reference cues."""

    def __init__(
        self,
        min_confidence_for_approval: float = 0.72,
        navarro_words: Optional[set[str]] = None,
    ) -> None:
        self.min_confidence_for_approval = min_confidence_for_approval
        self._acoustic = AcousticVerifier()
        self._phonetic = PhoneticVerifierV2(navarro_words=navarro_words)

    def audit_blind(
        self,
        audio: Union[str, Path, np.ndarray],
        sample_rate: Optional[int] = None,
        blind_metadata: Optional[dict[str, Any]] = None,
        expected_phonemes: Optional[Sequence[str]] = None,
        recognized_phonemes: Optional[Sequence[str]] = None,
        reference_audio: Optional[Union[str, Path, np.ndarray]] = None,
        reference_sample_rate: Optional[int] = None,
    ) -> BlindAuditReport:
        """Run blind audit. Never reads prior gate verdicts; uncertain -> pending_review."""
        meta = strip_prior_verdict(blind_metadata or {})
        sample_id = meta.get("sample_id")
        word = str(meta.get("word") or "")
        ipa = str(meta.get("ipa") or "")
        exp_phon = expected_phonemes or meta.get("phonemes")

        if isinstance(audio, (str, Path)):
            ac_res = self._acoustic.verify_file(audio)
        else:
            if sample_rate is None:
                raise ValueError("sample_rate is required for numpy array")
            ac_res = self._acoustic.verify_array(audio, sample_rate)

        if not ac_res.file_integrity_ok or ac_res.status == "fail":
            return BlindAuditReport(
                sample_id=sample_id,
                audit_status="rejected",
                confidence=0.95,
                acoustic_cues_ok=False,
                phonological_cues_ok=False,
                reference_cues_ok=None,
                uncertainty_reasons=[],
                critical_failures=list(ac_res.issues),
            )

        ph_res = self._phonetic.verify(
            audio=audio,
            sample_rate=sample_rate,
            word=word,
            ipa=ipa,
            expected_phonemes=exp_phon,
            recognized_phonemes=recognized_phonemes,
            reference_audio=reference_audio,
            reference_sample_rate=reference_sample_rate,
            reference_recording_id=meta.get("source_recording_id"),
        )

        acoustic_cues_ok = ac_res.status == "pass"
        phonological_cues_ok = ph_res.status == "pass" and not ph_res.critical_failures
        reference_cues_ok: Optional[bool] = (
            ph_res.reference_comparison.multi_metric_passed
            if ph_res.reference_comparison is not None
            else None
        )

        uncertainty_reasons: list[str] = []
        uncertainty_reasons.extend(ac_res.warnings)
        uncertainty_reasons.extend(ph_res.uncertain_cues)
        if reference_cues_ok is False:
            uncertainty_reasons.append("reference_multi_metric_mismatch")
        if ph_res.confidence < self.min_confidence_for_approval:
            uncertainty_reasons.append(
                f"low_confidence={ph_res.confidence:.2f} < {self.min_confidence_for_approval:.2f}"
            )

        critical_failures = list(ac_res.issues) + list(ph_res.critical_failures)

        if critical_failures:
            audit_status: Literal["approved", "rejected", "pending_review"] = "rejected"
        elif (
            uncertainty_reasons
            or not acoustic_cues_ok
            or not phonological_cues_ok
            or reference_cues_ok is False
        ):
            audit_status = "pending_review"
        else:
            audit_status = "approved"

        return BlindAuditReport(
            sample_id=sample_id,
            audit_status=audit_status,
            confidence=ph_res.confidence,
            acoustic_cues_ok=acoustic_cues_ok,
            phonological_cues_ok=phonological_cues_ok,
            reference_cues_ok=reference_cues_ok,
            uncertainty_reasons=uncertainty_reasons,
            critical_failures=critical_failures,
        )


def reconcile_gate_and_audit(
    gate_decision: QualityGateDecision,
    blind_audit: BlindAuditReport,
) -> Literal["approved", "rejected", "pending_review"]:
    """Reconcile QualityGateDecision and BlindAuditReport conservatively.

    Any rejection rejects; any uncertainty or disagreement routes to pending_review.
    """
    if gate_decision.status == "rejected" or blind_audit.audit_status == "rejected":
        return "rejected"
    if gate_decision.status == "approved" and blind_audit.audit_status == "approved":
        return "approved"
    return "pending_review"

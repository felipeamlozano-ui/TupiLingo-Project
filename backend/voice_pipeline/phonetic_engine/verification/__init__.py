"""Phonetic & Acoustic Verification package (Fase 6)."""

from voice_pipeline.phonetic_engine.verification.acoustic_verifier import (
    AcousticCheckConfig,
    AcousticCheckResult,
    AcousticVerifier,
    load_wav_mono_float32,
)
from voice_pipeline.phonetic_engine.verification.independent_auditor_v2 import (
    BlindAuditReport,
    IndependentAuditorV2,
    reconcile_gate_and_audit,
    strip_prior_verdict,
)
from voice_pipeline.phonetic_engine.verification.phonetic_verifier_v2 import (
    NavarroReferenceComparison,
    PhoneticCheckResult,
    PhoneticVerifierV2,
    compare_to_navarro_reference,
    compute_dtw_distance,
    compute_mfcc_frames,
    estimate_f0_autocorr,
)
from voice_pipeline.phonetic_engine.verification.quality_gate import (
    PhoneticQualityGate,
    QualityGateDecision,
)

__all__ = [
    "AcousticCheckConfig",
    "AcousticCheckResult",
    "AcousticVerifier",
    "BlindAuditReport",
    "IndependentAuditorV2",
    "NavarroReferenceComparison",
    "PhoneticCheckResult",
    "PhoneticQualityGate",
    "PhoneticVerifierV2",
    "QualityGateDecision",
    "compare_to_navarro_reference",
    "compute_dtw_distance",
    "compute_mfcc_frames",
    "estimate_f0_autocorr",
    "load_wav_mono_float32",
    "reconcile_gate_and_audit",
    "strip_prior_verdict",
]

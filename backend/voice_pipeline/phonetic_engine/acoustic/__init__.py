"""Acoustic analysis package for Tupi Antigo (Fase 4)."""

from voice_pipeline.phonetic_engine.acoustic.alignment import (
    AlignedSegment,
    AlignmentResult,
    align_phonemes_to_audio,
    approve_alignment,
    apply_manual_correction,
)
from voice_pipeline.phonetic_engine.acoustic.feature_extraction import (
    AcousticFeatureBundle,
    GlottalStopEvidence,
    PhoneticCuesResult,
    evaluate_glottal_stop_evidence,
    extract_acoustic_features,
    load_audio_mono,
)
from voice_pipeline.phonetic_engine.acoustic.formants import (
    FormantAnalysisResult,
    NasalizationResult,
    VocalicFormantFrame,
    compute_multi_cue_nasalization,
    extract_vocalic_formants,
    is_vocalic_frame,
)
from voice_pipeline.phonetic_engine.acoustic.prosody import (
    PauseInterval,
    ProsodyTemporalResult,
    analyze_prosody_and_temporal,
    extract_f0_contour,
)

__all__ = [
    "AcousticFeatureBundle",
    "AlignedSegment",
    "AlignmentResult",
    "FormantAnalysisResult",
    "GlottalStopEvidence",
    "NasalizationResult",
    "PauseInterval",
    "PhoneticCuesResult",
    "ProsodyTemporalResult",
    "VocalicFormantFrame",
    "align_phonemes_to_audio",
    "analyze_prosody_and_temporal",
    "apply_manual_correction",
    "approve_alignment",
    "compute_multi_cue_nasalization",
    "evaluate_glottal_stop_evidence",
    "extract_acoustic_features",
    "extract_f0_contour",
    "extract_vocalic_formants",
    "is_vocalic_frame",
    "load_audio_mono",
]

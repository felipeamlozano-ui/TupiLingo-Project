"""Motor Fonético e Ground Truth Filológico para Tupi Antigo (séc. XVI–XVII)."""

from voice_pipeline.phonetic_engine.linguistic_ground_truth import (
    TupiGroundTruthRegistry,
    TupiLexicalRecord,
)
from voice_pipeline.phonetic_engine.phonetic_compiler import (
    IRProsodyContour,
    IRSegment,
    PhoneticIR,
    TransformStep,
    TupiPhoneticCompiler,
)

__all__ = [
    "IRProsodyContour",
    "IRSegment",
    "PhoneticIR",
    "TransformStep",
    "TupiGroundTruthRegistry",
    "TupiLexicalRecord",
    "TupiPhoneticCompiler",
]

"""Compilador Fonético e Representação Intermediária (IR) para Tupi Antigo.

Re-exporta a implementação canônica de `voice_pipeline.phonetic_engine.phonology.phonetic_ir`
mantendo compatibilidade retroativa com todos os módulos e testes existentes.
"""

from __future__ import annotations

from voice_pipeline.phonetic_engine.phonology.phonetic_ir import (
    IRProsodyContour,
    IRSegment,
    IRSyllable,
    PhoneticIR,
    TransformStep,
    TupiPhoneticCompiler,
    _GUARANI_STRESS_MAP,
    _IPA_TO_GUARANI_TOKEN,
    _PRESERVED_DIACRITICS,
    _VOT_BY_CATEGORY,
)

__all__ = [
    "IRProsodyContour",
    "IRSegment",
    "IRSyllable",
    "PhoneticIR",
    "TransformStep",
    "TupiPhoneticCompiler",
    "_GUARANI_STRESS_MAP",
    "_IPA_TO_GUARANI_TOKEN",
    "_PRESERVED_DIACRITICS",
    "_VOT_BY_CATEGORY",
]

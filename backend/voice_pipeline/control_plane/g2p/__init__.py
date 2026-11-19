"""Subpacote G2P e inventário fonológico IPA para Tupi Clássico e Tupi Revitalizado."""

from voice_pipeline.control_plane.g2p.fst_compiler import TupiG2PCompiler
from voice_pipeline.control_plane.g2p.phoneme_inventory import (
    ALL_IPA_PHONEMES,
    CLASSICAL_TUPI_INVENTORY,
    KOKORO_IPA_VOCAB,
    MMS_GRN_VOCAB,
    MULTI_CODEPOINT_PHONEMES,
    REVITALIZED_TUPI_INVENTORY,
    TUPI_EXCLUSIVE_PHONEMES,
    PhonemeSpec,
    get_inventory,
    is_tupi_exclusive,
    normalize_broad_ipa_tokens,
    tokenize_ipa,
)

__all__ = [
    "ALL_IPA_PHONEMES",
    "CLASSICAL_TUPI_INVENTORY",
    "KOKORO_IPA_VOCAB",
    "MMS_GRN_VOCAB",
    "MULTI_CODEPOINT_PHONEMES",
    "REVITALIZED_TUPI_INVENTORY",
    "TUPI_EXCLUSIVE_PHONEMES",
    "PhonemeSpec",
    "TupiG2PCompiler",
    "get_inventory",
    "is_tupi_exclusive",
    "normalize_broad_ipa_tokens",
    "tokenize_ipa",
]

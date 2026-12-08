"""Acoustic-phonetic alignment metadata helper for segmented Navarro words."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Dict

VOWEL_CHARS = set("aeiouɨãẽĩõũɨ̃")


@dataclass
class AlignmentMetadata:
    word_id: str
    word: str
    ipa: str
    has_glottal_stop: bool
    has_nasal_vowel: bool
    has_central_vowel: bool
    estimated_syllables: int
    duration_sec: float
    duration_plausible: bool

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def estimate_syllable_count(ipa: str) -> int:
    clean = ipa.strip("/[]")
    if "." in clean:
        return len([p for p in clean.split(".") if p])
    # Fallback: count vowel nuclei
    nuclei = re.findall(r"[aeiouɨ][̯̃]?", clean)
    return max(1, len(nuclei))


def align_segment_to_word(
    word_id: str,
    word: str,
    ipa: str,
    duration_sec: float,
) -> AlignmentMetadata:
    """Compute acoustic-phonetic alignment plausibility metadata for a word realization."""
    syllables = estimate_syllable_count(ipa)
    min_expected = max(0.18, 0.14 * syllables)
    max_expected = max(1.8, 0.95 * syllables)
    return AlignmentMetadata(
        word_id=word_id,
        word=word,
        ipa=ipa,
        has_glottal_stop="ʔ" in ipa,
        has_nasal_vowel="\u0303" in ipa or any(c in ipa for c in "ãẽĩõũ"),
        has_central_vowel="ɨ" in ipa,
        estimated_syllables=syllables,
        duration_sec=round(duration_sec, 4),
        duration_plausible=min_expected <= duration_sec <= max_expected,
    )

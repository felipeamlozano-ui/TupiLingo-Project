"""Classical Tupi (Tupi Antigo clássico) phonological rules and consistency validation.

Implements:
- Unicode NFC normalization and colonial orthography standardization
- Longest-match multi-character IPA phoneme tokenization (incl. ɨ̯, ɣʷ, kʷ, ɡʷ, mb, ᵐb, ɨ̃, etc.)
- Oral vs. nasal vowels, nasal consonants, and regressive/tautosyllabic nasal coarticulation
- Glottal stop /ʔ/ as a distinct phonetic event (never a generic pause)
- Central vowel /ɨ/ and semivowels/diphthongs (/ɨ̯/, /j/, /w/)
- Syllable nucleus/structure, duration weights, phonological context, and allophones
- Strict consistency validation across orthography, IPA, phonemes, syllables, stress, and features
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from voice_pipeline.phonetic_engine.phonology.ground_truth import (
    FORBIDDEN_MIXED_STAGES,
    HISTORICAL_STAGE,
    normalize_nfc,
)

ORAL_VOWELS: frozenset[str] = frozenset({"a", "e", "i", "o", "u", "ɨ"})
NASAL_VOWELS: frozenset[str] = frozenset({"ã", "ẽ", "ĩ", "õ", "ũ", "ɨ̃"})
VOWEL_PHONEMES: frozenset[str] = ORAL_VOWELS | NASAL_VOWELS
SEMIVOWEL_PHONEMES: frozenset[str] = frozenset({"j", "j̃", "w", "w̃", "ɨ̯"})
NASAL_CONSONANTS: frozenset[str] = frozenset({"m", "n", "ɲ", "ŋ", "r̃", "j̃", "w̃"})
PRENASALIZED_STOPS: frozenset[str] = frozenset({"ᵐb", "ⁿd", "ᵑɡ", "ᵑg", "mb", "nd", "ng"})
GLOTTAL_STOP_PHONEME: str = "ʔ"

TUPI_EXCLUSIVE_PHONEMES: frozenset[str] = frozenset(
    {
        "ɨ",
        "ɨ̃",
        "ɨ̯",
        "ʔ",
        "ᵐb",
        "ⁿd",
        "ᵑɡ",
        "ᵑg",
        "mb",
        "nd",
        "ng",
        "ã",
        "ẽ",
        "ĩ",
        "õ",
        "ũ",
        "β",
        "ɣʷ",
        "r̃",
        "kʷ",
        "ɡʷ",
        "j̃",
        "w̃",
    }
)

_IPA_BOUNDARY_CHARS: frozenset[str] = frozenset(
    {"/", "[", "]", "ˈ", "ˌ", ".", " ", "\t", "\n", "\r", "-", "|", "‖"}
)

# Longest-first multi-codepoint / multi-character IPA phonemes
MULTI_CHAR_PHONEMES: tuple[str, ...] = tuple(
    sorted(
        {
            "ɨ̯",
            "t͡ʃ",
            "d͡ʒ",
            "t͜ʃ",
            "d͜ʒ",
            "ɣʷ",
            "kʷ",
            "ɡʷ",
            "gʷ",
            "ᵐb",
            "ⁿd",
            "ᵑɡ",
            "ᵑg",
            "mb",
            "nd",
            "ng",
            "ɨ̃",
            "r̃",
            "ɾ̃",
            "j̃",
            "w̃",
            "ɲ̃",
            "tʃ",
            "dʒ",
        },
        key=len,
        reverse=True,
    )
)


@dataclass(frozen=True, slots=True)
class ArticulatoryFeatureSpec:
    """Articulatory and acoustic specification for a Classical Tupi phoneme."""

    symbol: str
    phoneme_class: str
    poa: str
    moa: str
    voiced: bool
    nasal: bool
    is_tupi_exclusive: bool
    f1_hz: float
    f2_hz: float
    f3_hz: float
    duration_ms: float
    glottal_closure_ms: float = 0.0
    nasal_murmur_ms: float = 0.0
    release_ms: float = 0.0
    base_duration_weight: float = 1.0


def _af(
    symbol: str,
    phoneme_class: str,
    poa: str,
    moa: str,
    voiced: bool,
    nasal: bool,
    f1_hz: float,
    f2_hz: float,
    f3_hz: float,
    duration_ms: float,
    *,
    glottal_closure_ms: float = 0.0,
    nasal_murmur_ms: float = 0.0,
    release_ms: float = 0.0,
    base_duration_weight: float = 1.0,
) -> ArticulatoryFeatureSpec:
    return ArticulatoryFeatureSpec(
        symbol=normalize_nfc(symbol),
        phoneme_class=phoneme_class,
        poa=poa,
        moa=moa,
        voiced=voiced,
        nasal=nasal,
        is_tupi_exclusive=(normalize_nfc(symbol) in TUPI_EXCLUSIVE_PHONEMES),
        f1_hz=f1_hz,
        f2_hz=f2_hz,
        f3_hz=f3_hz,
        duration_ms=duration_ms,
        glottal_closure_ms=glottal_closure_ms,
        nasal_murmur_ms=nasal_murmur_ms,
        release_ms=release_ms,
        base_duration_weight=base_duration_weight,
    )


_SPECS_LIST: tuple[ArticulatoryFeatureSpec, ...] = (
    # Oral vowels
    _af("a", "vowel", "central", "open_vowel", True, False, 730.0, 1180.0, 2450.0, 95.0, base_duration_weight=1.0),
    _af("e", "vowel", "front", "mid_vowel", True, False, 450.0, 1950.0, 2600.0, 92.0, base_duration_weight=1.0),
    _af("i", "vowel", "front", "close_vowel", True, False, 280.0, 2250.0, 2900.0, 90.0, base_duration_weight=0.98),
    _af("o", "vowel", "back", "mid_vowel", True, False, 460.0, 880.0, 2450.0, 92.0, base_duration_weight=1.0),
    _af("u", "vowel", "back", "close_vowel", True, False, 320.0, 780.0, 2350.0, 90.0, base_duration_weight=0.98),
    _af("ɨ", "vowel", "central", "close_vowel", True, False, 310.0, 1550.0, 2400.0, 95.0, base_duration_weight=1.02),
    # Nasal vowels
    _af("ã", "nasal_vowel", "central", "nasal_open_vowel", True, True, 720.0, 1200.0, 2450.0, 100.0, base_duration_weight=1.12),
    _af("ẽ", "nasal_vowel", "front", "nasal_mid_vowel", True, True, 455.0, 1920.0, 2580.0, 98.0, base_duration_weight=1.12),
    _af("ĩ", "nasal_vowel", "front", "nasal_close_vowel", True, True, 290.0, 2200.0, 2860.0, 96.0, base_duration_weight=1.10),
    _af("õ", "nasal_vowel", "back", "nasal_mid_vowel", True, True, 465.0, 900.0, 2420.0, 98.0, base_duration_weight=1.12),
    _af("ũ", "nasal_vowel", "back", "nasal_close_vowel", True, True, 330.0, 810.0, 2320.0, 96.0, base_duration_weight=1.10),
    _af("ɨ̃", "nasal_vowel", "central", "nasal_close_vowel", True, True, 315.0, 1530.0, 2380.0, 102.0, base_duration_weight=1.14),
    # Semivowels / glides (including central semivowel ɨ̯ in apŷaba)
    _af("ɨ̯", "glide", "central", "semivowel", True, False, 310.0, 1550.0, 2400.0, 58.0, base_duration_weight=0.62),
    _af("j", "glide", "palatal", "approximant", True, False, 290.0, 2150.0, 2800.0, 72.0, base_duration_weight=0.68),
    _af("j̃", "nasal_glide", "palatal", "nasal_approximant", True, True, 295.0, 2100.0, 2760.0, 76.0, base_duration_weight=0.72),
    _af("w", "glide", "labiovelar", "approximant", True, False, 330.0, 750.0, 2250.0, 72.0, base_duration_weight=0.68),
    _af("w̃", "nasal_glide", "labiovelar", "nasal_approximant", True, True, 335.0, 780.0, 2220.0, 76.0, base_duration_weight=0.72),
    # Plosives & glottal stop /ʔ/ (distinct phonetic event, never generic pause)
    _af("p", "plosive", "bilabial", "plosive", False, False, 0.0, 850.0, 2100.0, 80.0, release_ms=22.0, base_duration_weight=0.90),
    _af("t", "plosive", "alveolar", "plosive", False, False, 0.0, 1750.0, 2550.0, 80.0, release_ms=22.0, base_duration_weight=0.90),
    _af("k", "plosive", "velar", "plosive", False, False, 0.0, 1300.0, 2200.0, 82.0, release_ms=25.0, base_duration_weight=0.92),
    _af(
        "ʔ",
        "glottal_stop",
        "glottal",
        "glottal_stop",
        False,
        False,
        0.0,
        0.0,
        0.0,
        80.0,
        glottal_closure_ms=45.0,
        release_ms=35.0,
        base_duration_weight=0.85,
    ),
    _af("kʷ", "labialized_plosive", "labiovelar", "labialized_plosive", False, False, 320.0, 920.0, 2150.0, 88.0, release_ms=25.0, base_duration_weight=0.98),
    _af("ɡ", "plosive", "velar", "plosive", True, False, 260.0, 1280.0, 2200.0, 82.0, release_ms=22.0, base_duration_weight=0.90),
    _af("g", "plosive", "velar", "plosive", True, False, 260.0, 1280.0, 2200.0, 82.0, release_ms=22.0, base_duration_weight=0.90),
    _af("ɡʷ", "labialized_plosive", "labiovelar", "labialized_plosive", True, False, 310.0, 900.0, 2150.0, 88.0, release_ms=22.0, base_duration_weight=0.96),
    _af("gʷ", "labialized_plosive", "labiovelar", "labialized_plosive", True, False, 310.0, 900.0, 2150.0, 88.0, release_ms=22.0, base_duration_weight=0.96),
    _af("ɣʷ", "fricative", "labiovelar", "labialized_fricative", True, False, 310.0, 900.0, 2150.0, 86.0, base_duration_weight=0.95),
    # Prenasalized stops (both superscript and broad Navarro notation)
    _af("ᵐb", "prenasalized_stop", "bilabial", "prenasalized_stop", True, True, 260.0, 900.0, 2100.0, 85.0, nasal_murmur_ms=35.0, release_ms=25.0, base_duration_weight=0.98),
    _af("mb", "prenasalized_stop", "bilabial", "prenasalized_stop", True, True, 260.0, 900.0, 2100.0, 85.0, nasal_murmur_ms=35.0, release_ms=25.0, base_duration_weight=0.98),
    _af("ⁿd", "prenasalized_stop", "alveolar", "prenasalized_stop", True, True, 260.0, 1650.0, 2450.0, 85.0, nasal_murmur_ms=35.0, release_ms=25.0, base_duration_weight=0.98),
    _af("nd", "prenasalized_stop", "alveolar", "prenasalized_stop", True, True, 260.0, 1650.0, 2450.0, 85.0, nasal_murmur_ms=35.0, release_ms=25.0, base_duration_weight=0.98),
    _af("ᵑɡ", "prenasalized_stop", "velar", "prenasalized_stop", True, True, 260.0, 1250.0, 2200.0, 85.0, nasal_murmur_ms=35.0, release_ms=25.0, base_duration_weight=0.98),
    _af("ᵑg", "prenasalized_stop", "velar", "prenasalized_stop", True, True, 260.0, 1250.0, 2200.0, 85.0, nasal_murmur_ms=35.0, release_ms=25.0, base_duration_weight=0.98),
    _af("ng", "prenasalized_stop", "velar", "prenasalized_stop", True, True, 260.0, 1250.0, 2200.0, 85.0, nasal_murmur_ms=35.0, release_ms=25.0, base_duration_weight=0.98),
    # Nasal consonants
    _af("m", "nasal", "bilabial", "nasal", True, True, 270.0, 950.0, 2150.0, 86.0, nasal_murmur_ms=45.0, base_duration_weight=0.95),
    _af("n", "nasal", "alveolar", "nasal", True, True, 270.0, 1600.0, 2450.0, 86.0, nasal_murmur_ms=45.0, base_duration_weight=0.95),
    _af("ɲ", "nasal", "palatal", "nasal", True, True, 280.0, 1950.0, 2650.0, 90.0, nasal_murmur_ms=48.0, base_duration_weight=0.98),
    _af("ŋ", "nasal", "velar", "nasal", True, True, 270.0, 1220.0, 2200.0, 86.0, nasal_murmur_ms=45.0, base_duration_weight=0.95),
    # Fricatives & taps
    _af("β", "fricative", "bilabial", "fricative", True, False, 340.0, 950.0, 2150.0, 86.0, base_duration_weight=0.94),
    _af("b", "plosive", "bilabial", "plosive", True, False, 250.0, 900.0, 2100.0, 82.0, release_ms=22.0, base_duration_weight=0.90),
    _af("s", "fricative", "alveolar", "fricative", False, False, 320.0, 1750.0, 2750.0, 88.0, base_duration_weight=0.96),
    _af("ʃ", "fricative", "postalveolar", "fricative", False, False, 350.0, 1950.0, 2600.0, 90.0, base_duration_weight=0.98),
    _af("h", "fricative", "glottal", "fricative", False, False, 500.0, 1500.0, 2500.0, 82.0, base_duration_weight=0.88),
    _af("ɾ", "tap", "alveolar", "tap", True, False, 420.0, 1450.0, 2350.0, 76.0, base_duration_weight=0.82),
    _af("r̃", "nasal_tap", "alveolar", "nasal_tap", True, True, 410.0, 1430.0, 2330.0, 80.0, base_duration_weight=0.86),
)

PHONEME_ARTICULATORY_SPECS: dict[str, ArticulatoryFeatureSpec] = {
    spec.symbol: spec for spec in _SPECS_LIST
}

ALLOPHONE_RULES: dict[str, list[str]] = {
    "β": [
        "[β] (fricativa bilabial intervocálica, Anchieta 1595)",
        "[b] (oclusiva após pausa)",
        "[βʷ] (antes de /o, u/)",
    ],
    "ɣʷ": [
        "[ɣʷ] (fricativa velar labializada intervocálica de /ɡʷ/)",
        "[ɡʷ] (oclusiva velar labializada em ataque inicial)",
    ],
    "ɡʷ": [
        "[ɡʷ] (oclusiva velar labializada)",
        "[ɣʷ] (fricativa velar labializada intervocálica)",
    ],
    "s": [
        "[s̪] (sibilante dental-laminal histórica)",
        "[s] (alveolar surda)",
    ],
    "ʃ": [
        "[ʃ] (fricativa pós-alveolar surda)",
        "[tʃ] (africada em variação inicial rara, Anchieta 1595)",
    ],
    "ɾ": [
        "[ɾ] (tepe alveolar oral)",
        "[r̃] (tepe nasalizado em sílaba nasal)",
    ],
    "r̃": ["[r̃] (tepe alveolar nasalizado por harmonia tautosilábica, Rodrigues 1958)"],
    "j": [
        "[j] (aproximante palatal oral)",
        "[ʝ] (fricativa palatal leve em ataque forte)",
        "[j̃] (em contexto nasal)",
    ],
    "j̃": ["[j̃] (aproximante palatal nasalizada por harmonia regressiva)"],
    "w": ["[w] (aproximante labiovelar oral)", "[w̃] (em contexto nasal)"],
    "w̃": ["[w̃] (aproximante labiovelar nasalizada por harmonia regressiva)"],
    "mb": ["[ᵐb] (oclusiva bilabial pré-nasalizada)", "[m] (assimilação plena em contexto nasal)"],
    "ᵐb": ["[ᵐb] (oclusiva bilabial pré-nasalizada)", "[m] (assimilação plena em contexto nasal)"],
    "nd": ["[ⁿd] (oclusiva alveolar pré-nasalizada)", "[n] (assimilação plena em contexto nasal)"],
    "ⁿd": ["[ⁿd] (oclusiva alveolar pré-nasalizada)", "[n] (assimilação plena em contexto nasal)"],
    "ng": ["[ᵑɡ] (oclusiva velar pré-nasalizada)", "[ŋ] (assimilação plena em contexto nasal)"],
    "ᵑɡ": ["[ᵑɡ] (oclusiva velar pré-nasalizada)", "[ŋ] (assimilação plena em contexto nasal)"],
    "ŋ": ["[ŋ] (nasal velar intervocálica coarticulada)", "[ᵑɡ] (oclusiva velar pré-nasalizada)"],
    "ʔ": ["[ʔ] (oclusão glotal surda distintiva, Rodrigues 1958 — nunca pausa genérica)"],
    "ɨ": ["[ɨ] (vogal central fechada não-arredondada, Anchieta 1595 / Navarro 2013)"],
    "ɨ̃": ["[ɨ̃] (vogal central fechada nasal)"],
    "ɨ̯": ["[ɨ̯] (semivogal central fechada não-silábica em ditongo crescente, ex. apŷaba)"],
}


def normalize_tupi_nfc(text: str) -> str:
    """Normalize Tupi orthography or IPA to Unicode NFC."""
    s = normalize_nfc(text)
    s = s.replace("y\u0303", "ỹ").replace("y\u0301", "ý").replace("y\u0302", "ŷ")
    s = s.replace("i\u0302", "î").replace("u\u0302", "û")
    return unicodedata.normalize("NFC", s)


def tokenize_tupi_ipa(ipa_str: str) -> list[str]:
    """Tokenize IPA string using longest-match multi-character phoneme rules."""
    if not ipa_str:
        return []
    normalized = unicodedata.normalize("NFC", ipa_str)
    cleaned = "".join(ch for ch in normalized if ch not in _IPA_BOUNDARY_CHARS)
    if not cleaned:
        return []

    tokens: list[str] = []
    idx = 0
    length = len(cleaned)
    while idx < length:
        matched: str | None = None
        for multi in MULTI_CHAR_PHONEMES:
            if cleaned.startswith(multi, idx):
                matched = multi
                break
        if matched is not None:
            tokens.append(matched)
            idx += len(matched)
            continue

        end = idx + 1
        while end < length and unicodedata.combining(cleaned[end]) != 0:
            end += 1
        tokens.append(cleaned[idx:end])
        idx = end

    return tokens


def split_tupi_ipa_syllables(ipa_word: str) -> list[list[str]]:
    """Split a single IPA word into phonological syllables.

    Respects explicit syllable boundaries (`.`) and primary stress (`ˈ`) when present,
    and treats semivowels (`ɨ̯`, `j`, `w`, `j̃`, `w̃`) as non-syllabic glides rather than
    independent hiatus nuclei (so `apŷaba` `/aˈpɨ̯a.βa/` yields 3 syllables, not 4).
    """
    normalized = unicodedata.normalize("NFC", (ipa_word or "").strip("/").strip())
    if not normalized:
        return []

    if "." in normalized or "ˈ" in normalized:
        raw_chunks: list[str] = []
        for dot_part in normalized.split("."):
            if not dot_part:
                continue
            if "ˈ" in dot_part:
                sub_parts = dot_part.split("ˈ")
                if sub_parts[0]:
                    raw_chunks.append(sub_parts[0])
                for sp in sub_parts[1:]:
                    if sp:
                        raw_chunks.append("ˈ" + sp)
            else:
                raw_chunks.append(dot_part)

        explicit_syls = [tokenize_tupi_ipa(chunk) for chunk in raw_chunks]
        explicit_syls = [s for s in explicit_syls if s]
        if explicit_syls:
            return explicit_syls

    tokens = tokenize_tupi_ipa(normalized)
    if not tokens:
        return []
    vowel_indices = [i for i, tok in enumerate(tokens) if tok in VOWEL_PHONEMES]
    if not vowel_indices:
        return [tokens]

    syllables: list[list[str]] = []
    cursor = 0
    for v_pos, v_idx in enumerate(vowel_indices):
        # Include preceding consonant and/or semivowel glide in onset
        onset_start = v_idx
        while onset_start > cursor and tokens[onset_start - 1] not in VOWEL_PHONEMES:
            # Keep at most 1 consonant + optional glide in onset when preceding syllable exists
            if syllables and (v_idx - onset_start) >= 1 and tokens[onset_start] not in SEMIVOWEL_PHONEMES:
                break
            onset_start -= 1

        if onset_start > cursor and syllables:
            syllables[-1].extend(tokens[cursor:onset_start])
            cursor = onset_start

        coda_end = len(tokens) if (v_pos + 1 == len(vowel_indices)) else v_idx + 1
        syllables.append(tokens[cursor:coda_end])
        cursor = coda_end

    return syllables


def syllable_cv_pattern(syl_tokens: list[str]) -> str:
    """Compute syllable CV structure string (V=vowel, G=glide/semivowel, ʔ=glottal, C=consonant)."""
    pattern: list[str] = []
    for tok in syl_tokens:
        if tok in VOWEL_PHONEMES:
            pattern.append("V")
        elif tok in SEMIVOWEL_PHONEMES:
            pattern.append("G")
        elif tok == GLOTTAL_STOP_PHONEME:
            pattern.append("ʔ")
        else:
            pattern.append("C")
    return "".join(pattern)


def infer_phonological_context(
    tokens: list[str],
    index: int,
    syllable_tokens: list[str],
    is_stressed: bool,
) -> str:
    """Infer phonological context tag for a segment."""
    tok = tokens[index]
    if tok == GLOTTAL_STOP_PHONEME:
        return "word_initial_glottal" if index == 0 else "intervocalic_glottal"
    if tok in SEMIVOWEL_PHONEMES:
        return "diphthong_glide"
    if tok in NASAL_VOWELS:
        has_nasal_cons = any(t in NASAL_CONSONANTS or t in PRENASALIZED_STOPS for t in syllable_tokens)
        return "nasal_coarticulated_nucleus" if has_nasal_cons else "nasal_nucleus"
    if tok in VOWEL_PHONEMES:
        if index > 0 and tokens[index - 1] == GLOTTAL_STOP_PHONEME:
            return "post_glottal_nucleus"
        return "stressed_nucleus" if is_stressed else "oral_nucleus"
    if index == 0:
        return "word_initial_onset"
    if index == len(tokens) - 1:
        return "word_final_coda"
    if 0 < index < len(tokens) - 1 and tokens[index - 1] in VOWEL_PHONEMES and tokens[index + 1] in VOWEL_PHONEMES:
        return "intervocalic_onset"
    return "syllable_onset"


def compute_segment_duration_weight(
    token: str,
    is_stressed: bool,
    context: str,
) -> float:
    """Compute relative duration weight for a segment based on phonological role and stress."""
    spec = PHONEME_ARTICULATORY_SPECS.get(token)
    base = spec.base_duration_weight if spec else 1.0
    stress_factor = 1.18 if (is_stressed and token in VOWEL_PHONEMES) else (1.08 if is_stressed else 0.96)
    if context == "diphthong_glide":
        return round(base * 0.92, 3)
    return round(base * stress_factor, 3)


def validate_phonological_consistency(
    *,
    grafia: str,
    ipa: str,
    phonemes: list[str],
    syllables_ipa: list[list[str]],
    stressed_syllable_index: int,
    historical_stage: str = HISTORICAL_STAGE,
) -> tuple[bool, list[str]]:
    """Validate strict consistency across orthography, IPA, phonemes, syllables, stress, and features."""
    errors: list[str] = []

    norm_grafia = normalize_tupi_nfc(grafia)
    norm_ipa = unicodedata.normalize("NFC", ipa or "")
    if grafia.strip() != norm_grafia:
        errors.append("orthography_not_nfc")
    if (ipa or "") != norm_ipa:
        errors.append("ipa_not_nfc")

    low_stage = (historical_stage or "").lower()
    if any(forbidden in low_stage for forbidden in FORBIDDEN_MIXED_STAGES):
        errors.append(f"invalid_historical_stage:{historical_stage}")

    if not phonemes:
        errors.append("empty_phoneme_sequence")

    for tok in phonemes:
        if tok not in PHONEME_ARTICULATORY_SPECS:
            errors.append(f"missing_articulatory_features:{tok}")

    expected_tokens = tokenize_tupi_ipa(norm_ipa)
    if expected_tokens != phonemes:
        errors.append("phoneme_sequence_ipa_mismatch")

    flattened_syl_tokens = [tok for syl in syllables_ipa for tok in syl]
    if flattened_syl_tokens != phonemes:
        errors.append("syllable_tokens_phoneme_mismatch")

    if not syllables_ipa:
        errors.append("empty_syllables")
    else:
        for idx, syl in enumerate(syllables_ipa):
            if not any(tok in VOWEL_PHONEMES for tok in syl):
                errors.append(f"syllable_missing_vowel_nucleus:{idx}")
        if not (0 <= stressed_syllable_index < len(syllables_ipa)):
            errors.append("stress_index_out_of_range")

    # Stress alignment with ˈ marker when single-word IPA has ˈ
    ipa_words = [w for w in norm_ipa.strip("/").split() if w]
    if len(ipa_words) == 1 and "ˈ" in ipa_words[0] and syllables_ipa:
        pre_stress = ipa_words[0].split("ˈ")[0]
        pre_syls = split_tupi_ipa_syllables(pre_stress) if pre_stress else []
        if len(pre_syls) != stressed_syllable_index:
            errors.append(
                f"stress_position_mismatch:expected_{len(pre_syls)}_got_{stressed_syllable_index}"
            )

    # Glottal stop consistency
    if "'" in norm_grafia and GLOTTAL_STOP_PHONEME not in phonemes:
        errors.append("missing_glottal_stop_for_apostrophe")
    if GLOTTAL_STOP_PHONEME in phonemes and "'" not in norm_grafia:
        errors.append("unexpected_glottal_stop_without_apostrophe")

    # Semivowel diphthong check (apŷaba -> ɨ̯ must share syllable with following vowel, not hiatus)
    for syl in syllables_ipa:
        if "ɨ̯" in syl and not any(v in VOWEL_PHONEMES for v in syl):
            errors.append("semivowel_split_as_hiatus")

    return (len(errors) == 0, errors)

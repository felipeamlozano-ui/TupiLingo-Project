"""Canonical 22-word Navarro corpus and philological ground truth for Classical Tupi.

Strict philological scope:
- Historical stage: "Tupi Antigo clássico" (16th-17th century Tupinambá).
- Primary reference: Eduardo de Almeida Navarro (2013), Dicionário de Tupi Antigo /
  22 reference recordings by Prof. Eduardo de Almeida Navarro.
- Never mixes Tupi Antigo clássico with Nheengatu, Paraguayan Guaraní, or Brazilian Portuguese.
"""

from __future__ import annotations

import unicodedata
from pydantic import BaseModel, Field

HISTORICAL_STAGE: str = "Tupi Antigo clássico"
LINGUISTIC_VARIANT: str = "TUPI_ANTIGO_CLASSICO"
NAVARRO_REFERENCE_PROVENANCE: str = (
    "Eduardo de Almeida Navarro (2013), Dicionário de Tupi Antigo; "
    "Gravações de Referência (22 verbetes)"
)

FORBIDDEN_MIXED_STAGES: tuple[str, ...] = (
    "nheengatu",
    "guarani",
    "guaraní",
    "portugues",
    "português",
    "pt-br",
    "pt_br",
)


def normalize_nfc(text: str) -> str:
    """Normalize text to Unicode NFC and standardize apostrophes."""
    normalized = unicodedata.normalize("NFC", (text or "").strip())
    return normalized.replace("’", "'").replace("\u02bc", "'")


def normalize_lookup_key(text: str) -> str:
    """Return lowercase NFC key for deterministic corpus lookup."""
    return normalize_nfc(text).lower()


class NavarroCorpusEntry(BaseModel):
    """Canonical ground-truth entry for one of the 22 Navarro reference recordings."""

    index: int = Field(ge=1, le=22)
    word_id: str
    timestamp: str
    grafia: str
    ipa: str
    meaning_pt: str
    syllables_ipa: list[str]
    stressed_syllable_index: int = Field(ge=0)
    stress_pattern: str
    historical_stage: str = HISTORICAL_STAGE
    linguistic_variant: str = LINGUISTIC_VARIANT
    reference_provenance: str = NAVARRO_REFERENCE_PROVENANCE
    priority_manual_review: bool = False
    phonological_features: list[str] = Field(default_factory=list)


def _entry(
    index: int,
    timestamp: str,
    grafia: str,
    ipa: str,
    meaning_pt: str,
    syllables_ipa: list[str],
    stressed_syllable_index: int,
    stress_pattern: str,
    *,
    priority_manual_review: bool = False,
    phonological_features: list[str] | None = None,
) -> NavarroCorpusEntry:
    return NavarroCorpusEntry(
        index=index,
        word_id=f"NAV-{index:02d}",
        timestamp=timestamp,
        grafia=normalize_nfc(grafia),
        ipa=normalize_nfc(ipa),
        meaning_pt=meaning_pt,
        syllables_ipa=[normalize_nfc(s) for s in syllables_ipa],
        stressed_syllable_index=stressed_syllable_index,
        stress_pattern=stress_pattern,
        priority_manual_review=priority_manual_review,
        phonological_features=phonological_features or [],
    )


NAVARRO_22_CORPUS: tuple[NavarroCorpusEntry, ...] = (
    _entry(
        1,
        "13.39.04",
        "'y",
        "/ʔɨ/",
        "água, rio",
        ["ʔɨ"],
        0,
        "monossilabo_tonico",
        phonological_features=["glottal_stop_initial", "central_vowel"],
    ),
    _entry(
        2,
        "13.39.30",
        "sy",
        "/sɨ/",
        "mãe",
        ["sɨ"],
        0,
        "monossilabo_tonico",
        phonological_features=["central_vowel", "dental_laminal_s"],
    ),
    _entry(
        3,
        "13.39.48",
        "yby",
        "/ɨˈβɨ/",
        "terra, chão",
        ["ɨ", "ˈβɨ"],
        1,
        "oxitona",
        phonological_features=["central_vowel", "bilabial_fricative"],
    ),
    _entry(
        4,
        "13.40.15",
        "pirá",
        "/piˈɾa/",
        "peixe",
        ["pi", "ˈɾa"],
        1,
        "oxitona",
        phonological_features=["oxitone_stress_contrast", "alveolar_tap"],
    ),
    _entry(
        5,
        "13.40.37",
        "pyra",
        "/ˈpɨ.ɾa/",
        "cru",
        ["ˈpɨ", "ɾa"],
        0,
        "paroxitona",
        phonological_features=["paroxitone_stress_contrast", "central_vowel", "alveolar_tap"],
    ),
    _entry(
        6,
        "13.41.14",
        "e'yma",
        "/eˈʔɨ̃.ma/",
        "sem, ausência",
        ["e", "ˈʔɨ̃", "ma"],
        1,
        "paroxitona",
        priority_manual_review=True,
        phonological_features=["glottal_stop_medial", "nasal_central_vowel", "nasal_coarticulation"],
    ),
    _entry(
        7,
        "13.41.29",
        "tatá",
        "/taˈta/",
        "fogo",
        ["ta", "ˈta"],
        1,
        "oxitona",
        phonological_features=["oral_vowel_contrast"],
    ),
    _entry(
        8,
        "13.43.04",
        "tatã",
        "/taˈtã/",
        "duro, firme",
        ["ta", "ˈtã"],
        1,
        "oxitona",
        priority_manual_review=True,
        phonological_features=["nasal_vowel_contrast"],
    ),
    _entry(
        9,
        "13.43.17",
        "kunhã",
        "/kuˈɲã/",
        "mulher",
        ["ku", "ˈɲã"],
        1,
        "oxitona",
        phonological_features=["palatal_nasal", "nasal_vowel"],
    ),
    _entry(
        10,
        "13.43.33",
        "mokõî",
        "/moˈkõj/",
        "dois",
        ["mo", "ˈkõj"],
        1,
        "oxitona",
        phonological_features=["nasal_vowel", "semivowel_glide_coda"],
    ),
    _entry(
        11,
        "13.43.47",
        "nhũ",
        "/ɲũ/",
        "campo aberto",
        ["ɲũ"],
        0,
        "monossilabo_tonico",
        phonological_features=["palatal_nasal", "nasal_vowel"],
    ),
    _entry(
        12,
        "13.44.03",
        "ka'a",
        "/kaˈʔa/",
        "mato, floresta",
        ["ka", "ˈʔa"],
        1,
        "oxitona",
        phonological_features=["glottal_stop_medial"],
    ),
    _entry(
        13,
        "13.44.13",
        "mba'e",
        "/mbaˈʔe/",
        "coisa",
        ["mba", "ˈʔe"],
        1,
        "oxitona",
        phonological_features=["prenasalized_bilabial_stop", "glottal_stop_medial"],
    ),
    _entry(
        14,
        "13.44.29",
        "nhe'enga",
        "/ɲeˈʔẽ.ŋa/",
        "falar, língua, palavra",
        ["ɲe", "ˈʔẽ", "ŋa"],
        1,
        "paroxitona",
        phonological_features=[
            "palatal_nasal",
            "glottal_stop_medial",
            "nasal_vowel",
            "velar_nasal_coarticulation",
        ],
    ),
    _entry(
        15,
        "13.44.52",
        "abá",
        "/aˈβa/",
        "homem, pessoa, índio",
        ["a", "ˈβa"],
        1,
        "oxitona",
        phonological_features=["oxitone_stress_contrast", "bilabial_fricative"],
    ),
    _entry(
        16,
        "13.45.14",
        "taba",
        "/ˈta.βa/",
        "aldeia",
        ["ˈta", "βa"],
        0,
        "paroxitona",
        phonological_features=["paroxitone_stress_contrast", "bilabial_fricative"],
    ),
    _entry(
        17,
        "13.45.28",
        "mboîa",
        "/mboˈja/",
        "cobra",
        ["mbo", "ˈja"],
        1,
        "oxitona",
        phonological_features=["prenasalized_bilabial_stop", "palatal_glide"],
    ),
    _entry(
        18,
        "13.45.43",
        "îakaré",
        "/ja.kaˈɾe/",
        "jacaré",
        ["ja", "ka", "ˈɾe"],
        2,
        "oxitona",
        phonological_features=["palatal_glide", "oxitone_stress"],
    ),
    _entry(
        19,
        "13.45.58",
        "îagûara",
        "/jaˈɣʷa.ɾa/",
        "onça, cão",
        ["ja", "ˈɣʷa", "ɾa"],
        1,
        "paroxitona",
        phonological_features=["palatal_glide", "labialized_velar_fricative", "paroxitone_stress"],
    ),
    _entry(
        20,
        "13.46.15",
        "kuarasy",
        "/kʷa.ɾaˈsɨ/",
        "sol",
        ["kʷa", "ɾa", "ˈsɨ"],
        2,
        "oxitona",
        phonological_features=["labialized_velar_plosive", "central_vowel"],
    ),
    _entry(
        21,
        "13.46.31",
        "apŷaba",
        "/aˈpɨ̯a.βa/",
        "homem, varão",
        ["a", "ˈpɨ̯a", "βa"],
        1,
        "paroxitona",
        phonological_features=["central_semivowel_diphthong", "bilabial_fricative", "paroxitone_stress"],
    ),
    _entry(
        22,
        "13.46.52",
        "paranã",
        "/pa.ɾaˈnã/",
        "mar",
        ["pa", "ɾa", "ˈnã"],
        2,
        "oxitona",
        phonological_features=["alveolar_tap", "nasal_vowel"],
    ),
)

_BY_KEY: dict[str, NavarroCorpusEntry] = {
    normalize_lookup_key(entry.grafia): entry for entry in NAVARRO_22_CORPUS
}
_BY_INDEX: dict[int, NavarroCorpusEntry] = {
    entry.index: entry for entry in NAVARRO_22_CORPUS
}

LEXICAL_STRESS_CONTRAST_PAIRS: tuple[tuple[str, str], ...] = (
    ("pirá", "pyra"),
    ("abá", "taba"),
    ("îakaré", "mboîa"),
    ("tatá", "tatã"),
)


def get_navarro_entry(grafia: str) -> NavarroCorpusEntry | None:
    """Return canonical Navarro 22-word entry by orthography (NFC, case-insensitive)."""
    return _BY_KEY.get(normalize_lookup_key(grafia))


def get_navarro_entry_by_index(index: int) -> NavarroCorpusEntry | None:
    """Return canonical Navarro 22-word entry by 1-based recording index (1..22)."""
    return _BY_INDEX.get(index)


def list_navarro_corpus() -> list[NavarroCorpusEntry]:
    """Return all 22 canonical Navarro corpus entries in chronological order."""
    return list(NAVARRO_22_CORPUS)

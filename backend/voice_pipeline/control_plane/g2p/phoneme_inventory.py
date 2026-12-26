"""Inventário fonológico IPA completo e tokenizador longest-match para Tupi Clássico e Revitalizado.

Base filológica:
- Tupi Clássico (Tupinambá séc. XVI–XVII): Anchieta (1595), Rodrigues (1958), Navarro (2013).
- Tupi Revitalizado: ortografia moderna padronizada com oclusiva bilabial /b/ no lugar de /β/.
"""

from dataclasses import dataclass
import unicodedata

from voice_pipeline.schemas import TupiVariant

TUPI_EXCLUSIVE_PHONEMES: frozenset[str] = frozenset(
    {
        "ɨ",
        "ɨ̃",
        "ʔ",
        "ᵐb",
        "ⁿd",
        "ᵑɡ",
        "ᵑg",
        "ã",
        "ẽ",
        "ĩ",
        "õ",
        "ũ",
        "β",
        "r̃",
        "kʷ",
        "ɡʷ",
        "j̃",
        "w̃",
    }
)

# Delimitadores e marcadores prosódicos/silábicos removidos na tokenização IPA.
_IPA_BOUNDARY_CHARS: frozenset[str] = frozenset(
    {
        "/",
        "[",
        "]",
        "ˈ",
        "ˌ",
        ".",
        " ",
        "\t",
        "\n",
        "\r",
        "-",
        "|",
        "‖",
        ",",
        ";",
        "?",
        "!",
        "(",
        ")",
        '"',
    }
)

# Fonemas multi-codepoint ordenados de forma decrescente por tamanho para match guloso.
MULTI_CODEPOINT_PHONEMES: tuple[str, ...] = tuple(
    sorted(
        {
            "t͡ʃ",
            "d͡ʒ",
            "t͜ʃ",
            "d͜ʒ",
            "ᵐb",
            "ⁿd",
            "ᵑɡ",
            "ᵑg",
            "ᵐp",
            "ⁿt",
            "ᵑk",
            "kʷ",
            "ɡʷ",
            "gʷ",
            "pʷ",
            "ɨ̃",
            "r̃",
            "ɾ̃",
            "j̃",
            "w̃",
            "ɲ̃",
            "β̃",
            "tʃ",
            "dʒ",
            "ts",
            "dz",
        },
        key=len,
        reverse=True,
    )
)


@dataclass(frozen=True, slots=True)
class PhonemeSpec:
    """Especificação articulatória e acústica de um fonema Tupi no espaço IPA."""

    symbol: str
    category: str
    articulation: str
    voiced: bool
    nasal: bool
    is_tupi_exclusive: bool
    variants: tuple[TupiVariant, ...]
    f1_hz: float
    f2_hz: float
    f3_hz: float
    duration_ms: float
    glottal_closure_ms: float = 0.0
    nasal_murmur_ms: float = 0.0
    release_ms: float = 0.0
    timbre_note: str = ""


def _spec(
    symbol: str,
    category: str,
    articulation: str,
    voiced: bool,
    nasal: bool,
    variants: tuple[TupiVariant, ...],
    f1_hz: float,
    f2_hz: float,
    f3_hz: float,
    duration_ms: float,
    glottal_closure_ms: float = 0.0,
    nasal_murmur_ms: float = 0.0,
    release_ms: float = 0.0,
    timbre_note: str = "",
) -> PhonemeSpec:
    return PhonemeSpec(
        symbol=symbol,
        category=category,
        articulation=articulation,
        voiced=voiced,
        nasal=nasal,
        is_tupi_exclusive=(symbol in TUPI_EXCLUSIVE_PHONEMES),
        variants=variants,
        f1_hz=f1_hz,
        f2_hz=f2_hz,
        f3_hz=f3_hz,
        duration_ms=duration_ms,
        glottal_closure_ms=glottal_closure_ms,
        nasal_murmur_ms=nasal_murmur_ms,
        release_ms=release_ms,
        timbre_note=timbre_note,
    )


_BOTH_VARIANTS: tuple[TupiVariant, ...] = ("TUPI_CLASSICO", "TUPI_REVITALIZADO")
_CLASSICO_ONLY: tuple[TupiVariant, ...] = ("TUPI_CLASSICO",)
_REVITALIZADO_ONLY: tuple[TupiVariant, ...] = ("TUPI_REVITALIZADO",)

_PHONEME_SPECS: tuple[PhonemeSpec, ...] = (
    # Vogais orais
    _spec("a", "vowel", "open central unrounded", True, False, _BOTH_VARIANTS, 730.0, 1180.0, 2450.0, 95.0),
    _spec("e", "vowel", "mid front unrounded", True, False, _BOTH_VARIANTS, 450.0, 1950.0, 2600.0, 92.0),
    _spec("i", "vowel", "close front unrounded", True, False, _BOTH_VARIANTS, 280.0, 2250.0, 2900.0, 90.0),
    _spec("o", "vowel", "mid back rounded", True, False, _BOTH_VARIANTS, 460.0, 880.0, 2450.0, 92.0),
    _spec("u", "vowel", "close back rounded", True, False, _BOTH_VARIANTS, 320.0, 780.0, 2350.0, 90.0),
    _spec(
        "ɨ",
        "vowel",
        "close central unrounded",
        True,
        False,
        _BOTH_VARIANTS,
        310.0,
        1550.0,
        2400.0,
        95.0,
        timbre_note="vogal_central_fechada_tupi_y",
    ),
    # Vogais nasais
    _spec("ã", "nasal_vowel", "nasal open central unrounded", True, True, _BOTH_VARIANTS, 720.0, 1200.0, 2450.0, 100.0),
    _spec("ẽ", "nasal_vowel", "nasal mid front unrounded", True, True, _BOTH_VARIANTS, 455.0, 1920.0, 2580.0, 98.0),
    _spec("ĩ", "nasal_vowel", "nasal close front unrounded", True, True, _BOTH_VARIANTS, 290.0, 2200.0, 2860.0, 96.0),
    _spec("õ", "nasal_vowel", "nasal mid back rounded", True, True, _BOTH_VARIANTS, 465.0, 900.0, 2420.0, 98.0),
    _spec("ũ", "nasal_vowel", "nasal close back rounded", True, True, _BOTH_VARIANTS, 330.0, 810.0, 2320.0, 96.0),
    _spec(
        "ɨ̃",
        "nasal_vowel",
        "nasal close central unrounded",
        True,
        True,
        _BOTH_VARIANTS,
        315.0,
        1530.0,
        2380.0,
        102.0,
        timbre_note="vogal_central_nasal_tupi",
    ),
    # Semivogais orais e nasalizadas (harmonia nasal)
    _spec("j", "glide", "voiced palatal approximant", True, False, _BOTH_VARIANTS, 290.0, 2150.0, 2800.0, 80.0),
    _spec("w", "glide", "voiced labiovelar approximant", True, False, _BOTH_VARIANTS, 330.0, 750.0, 2250.0, 80.0),
    _spec("j̃", "nasal_glide", "nasalized palatal approximant", True, True, _BOTH_VARIANTS, 295.0, 2100.0, 2760.0, 84.0),
    _spec("w̃", "nasal_glide", "nasalized labiovelar approximant", True, True, _BOTH_VARIANTS, 335.0, 780.0, 2220.0, 84.0),
    # Oclusivas orais e glotal
    _spec("p", "plosive", "voiceless bilabial plosive", False, False, _BOTH_VARIANTS, 0.0, 850.0, 2100.0, 80.0, release_ms=22.0),
    _spec("t", "plosive", "voiceless alveolar plosive", False, False, _BOTH_VARIANTS, 0.0, 1750.0, 2550.0, 80.0, release_ms=22.0),
    _spec("k", "plosive", "voiceless velar plosive", False, False, _BOTH_VARIANTS, 0.0, 1300.0, 2200.0, 82.0, release_ms=25.0),
    _spec(
        "ʔ",
        "glottal_stop",
        "voiceless glottal plosive",
        False,
        False,
        _BOTH_VARIANTS,
        0.0,
        0.0,
        0.0,
        80.0,
        glottal_closure_ms=45.0,
        release_ms=35.0,
        timbre_note="oclusao_glotica_silenciosa_45ms_com_release",
    ),
    _spec("kʷ", "labialized_plosive", "voiceless labialized velar plosive", False, False, _BOTH_VARIANTS, 320.0, 920.0, 2150.0, 88.0, release_ms=25.0),
    _spec("ɡ", "plosive", "voiced velar plosive", True, False, _BOTH_VARIANTS, 260.0, 1280.0, 2200.0, 82.0, release_ms=22.0),
    _spec("g", "plosive", "voiced velar plosive ascii", True, False, _BOTH_VARIANTS, 260.0, 1280.0, 2200.0, 82.0, release_ms=22.0),
    _spec("ɡʷ", "labialized_plosive", "voiced labialized velar plosive", True, False, _BOTH_VARIANTS, 310.0, 900.0, 2150.0, 88.0, release_ms=22.0),
    _spec("gʷ", "labialized_plosive", "voiced labialized velar plosive ascii", True, False, _BOTH_VARIANTS, 310.0, 900.0, 2150.0, 88.0, release_ms=22.0),
    # Oclusivas pré-nasalizadas
    _spec(
        "ᵐb",
        "prenasalized_stop",
        "prenasalized voiced bilabial stop",
        True,
        True,
        _BOTH_VARIANTS,
        260.0,
        900.0,
        2100.0,
        85.0,
        nasal_murmur_ms=35.0,
        release_ms=25.0,
        timbre_note="murmurio_nasal_35ms_burst_bilabial",
    ),
    _spec(
        "ⁿd",
        "prenasalized_stop",
        "prenasalized voiced alveolar stop",
        True,
        True,
        _BOTH_VARIANTS,
        260.0,
        1650.0,
        2450.0,
        85.0,
        nasal_murmur_ms=35.0,
        release_ms=25.0,
        timbre_note="murmurio_nasal_35ms_burst_alveolar",
    ),
    _spec(
        "ᵑɡ",
        "prenasalized_stop",
        "prenasalized voiced velar stop",
        True,
        True,
        _BOTH_VARIANTS,
        260.0,
        1250.0,
        2200.0,
        85.0,
        nasal_murmur_ms=35.0,
        release_ms=25.0,
        timbre_note="murmurio_nasal_35ms_burst_velar",
    ),
    _spec(
        "ᵑg",
        "prenasalized_stop",
        "prenasalized voiced velar stop ascii",
        True,
        True,
        _BOTH_VARIANTS,
        260.0,
        1250.0,
        2200.0,
        85.0,
        nasal_murmur_ms=35.0,
        release_ms=25.0,
        timbre_note="murmurio_nasal_35ms_burst_velar",
    ),
    # Nasais plenas
    _spec("m", "nasal", "voiced bilabial nasal", True, True, _BOTH_VARIANTS, 270.0, 950.0, 2150.0, 86.0),
    _spec("n", "nasal", "voiced alveolar nasal", True, True, _BOTH_VARIANTS, 270.0, 1600.0, 2450.0, 86.0),
    _spec("ɲ", "nasal", "voiced palatal nasal", True, True, _BOTH_VARIANTS, 280.0, 1950.0, 2650.0, 90.0),
    _spec("ŋ", "nasal", "voiced velar nasal", True, True, _BOTH_VARIANTS, 270.0, 1220.0, 2200.0, 86.0),
    # Fricativas e variantes diacrônicas
    _spec(
        "β",
        "fricative",
        "voiced bilabial fricative",
        True,
        False,
        _CLASSICO_ONLY,
        340.0,
        950.0,
        2150.0,
        86.0,
        timbre_note="fricativa_bilabial_tupinamba_anchieta_1595",
    ),
    _spec(
        "b",
        "plosive",
        "voiced bilabial plosive",
        True,
        False,
        _REVITALIZADO_ONLY,
        250.0,
        900.0,
        2100.0,
        82.0,
        release_ms=22.0,
        timbre_note="oclusiva_bilabial_tupi_revitalizado",
    ),
    _spec(
        "s",
        "fricative",
        "voiceless alveolar/dental sibilant",
        False,
        False,
        _BOTH_VARIANTS,
        320.0,
        1750.0,
        2750.0,
        88.0,
        timbre_note="sibilante_dental_laminal_historica_tupi_classico",
    ),
    _spec("ʃ", "fricative", "voiceless postalveolar fricative", False, False, _BOTH_VARIANTS, 350.0, 1950.0, 2600.0, 90.0),
    _spec("h", "fricative", "voiceless glottal fricative", False, False, _BOTH_VARIANTS, 500.0, 1500.0, 2500.0, 82.0),
    # Róticos
    _spec("ɾ", "tap", "voiced alveolar tap", True, False, _BOTH_VARIANTS, 420.0, 1450.0, 2350.0, 76.0),
    _spec(
        "r̃",
        "nasal_tap",
        "nasalized alveolar tap",
        True,
        True,
        _BOTH_VARIANTS,
        410.0,
        1430.0,
        2330.0,
        80.0,
        timbre_note="tepe_nasalizado_por_harmonia_tautosilabica",
    ),
    # Consoantes secundárias / empréstimos em enunciados modernos ou mistos
    _spec("d", "plosive", "voiced alveolar plosive", True, False, _REVITALIZADO_ONLY, 250.0, 1700.0, 2500.0, 80.0, release_ms=20.0),
    _spec("f", "fricative", "voiceless labiodental fricative", False, False, _REVITALIZADO_ONLY, 340.0, 1100.0, 2250.0, 85.0),
    _spec("l", "lateral", "voiced alveolar lateral approximant", True, False, _REVITALIZADO_ONLY, 360.0, 1350.0, 2500.0, 82.0),
    _spec("v", "fricative", "voiced labiodental fricative", True, False, _REVITALIZADO_ONLY, 340.0, 1150.0, 2250.0, 84.0),
    _spec("z", "fricative", "voiced alveolar sibilant", True, False, _REVITALIZADO_ONLY, 320.0, 1700.0, 2700.0, 85.0),
    _spec("ʒ", "fricative", "voiced postalveolar fricative", True, False, _REVITALIZADO_ONLY, 340.0, 1920.0, 2550.0, 86.0),
    _spec("tʃ", "affricate", "voiceless postalveolar affricate", False, False, _REVITALIZADO_ONLY, 350.0, 1950.0, 2600.0, 90.0),
    _spec("dʒ", "affricate", "voiced postalveolar affricate", True, False, _REVITALIZADO_ONLY, 340.0, 1920.0, 2550.0, 90.0),
)

CLASSICAL_TUPI_INVENTORY: dict[str, PhonemeSpec] = {
    spec.symbol: spec for spec in _PHONEME_SPECS if "TUPI_CLASSICO" in spec.variants
}

REVITALIZED_TUPI_INVENTORY: dict[str, PhonemeSpec] = {
    spec.symbol: spec for spec in _PHONEME_SPECS if "TUPI_REVITALIZADO" in spec.variants
}

ALL_PHONEME_SPECS: dict[str, PhonemeSpec] = {spec.symbol: spec for spec in _PHONEME_SPECS}
ALL_IPA_PHONEMES: frozenset[str] = frozenset(ALL_PHONEME_SPECS.keys()) | TUPI_EXCLUSIVE_PHONEMES


def get_inventory(variant: TupiVariant) -> dict[str, PhonemeSpec]:
    """Retorna o inventário fonológico IPA completo para a variante informada."""
    if variant == "TUPI_CLASSICO":
        return CLASSICAL_TUPI_INVENTORY
    if variant == "TUPI_REVITALIZADO":
        return REVITALIZED_TUPI_INVENTORY
    raise ValueError(f"Variante Tupi desconhecida: {variant}")


def is_tupi_exclusive(symbol: str) -> bool:
    """Indica se um fonema IPA pertence ao conjunto exclusivo Tupi (peso 3.0x)."""
    normalized = unicodedata.normalize("NFC", symbol)
    return normalized in TUPI_EXCLUSIVE_PHONEMES


def tokenize_ipa(ipa_str: str, *, keep_word_spaces: bool = False) -> list[str]:
    """Remove delimitadores IPA e segmenta gulosamente (longest-match) os fonemas.

    Args:
        ipa_str: Transcrição IPA de entrada (com ou sem `/.../`, acentos e pontuação).
        keep_word_spaces: Quando `False` (padrão), remove espaços para manter compatibilidade
            com métricas de PER (`gate2_per.py`, `phonetic_verifier.py`). Quando `True`,
            preserva `" "` como token único separador de palavras (colapsando espaços
            múltiplos e aplicando `strip()`).
    """
    if not ipa_str:
        return []

    normalized = unicodedata.normalize("NFC", ipa_str)
    if keep_word_spaces:
        # Remove pontuação/delimitadores IPA preservando espaços entre palavras.
        boundary_no_space = _IPA_BOUNDARY_CHARS - {" ", "\t", "\n", "\r"}
        cleaned = "".join(" " if ch in ("\t", "\n", "\r") else ch for ch in normalized if ch not in boundary_no_space)
        cleaned = " ".join(cleaned.split())
    else:
        cleaned = "".join(ch for ch in normalized if ch not in _IPA_BOUNDARY_CHARS)
    if not cleaned:
        return []

    tokens: list[str] = []
    idx = 0
    length = len(cleaned)
    while idx < length:
        if keep_word_spaces and cleaned[idx] == " ":
            tokens.append(" ")
            idx += 1
            continue

        matched: str | None = None
        for multi in MULTI_CODEPOINT_PHONEMES:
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


# Vocabulários exatos verificados no Hugging Face para zero <unk> nos motores v2.
MMS_GRN_VOCAB: frozenset[str] = frozenset(
    {
        " ",
        "'",
        "-",
        "0",
        "1",
        "2",
        "3",
        "4",
        "5",
        "6",
        "7",
        "8",
        "9",
        "_",
        "a",
        "b",
        "c",
        "d",
        "e",
        "f",
        "g",
        "h",
        "i",
        "j",
        "k",
        "l",
        "m",
        "n",
        "o",
        "p",
        "q",
        "r",
        "s",
        "t",
        "u",
        "v",
        "x",
        "y",
        "z",
        "á",
        "ã",
        "é",
        "í",
        "ñ",
        "ó",
        "õ",
        "ú",
        "ý",
        "ĩ",
        "ũ",
        "ẽ",
        "ỹ",
        "—",
    }
)

KOKORO_IPA_VOCAB: frozenset[str] = frozenset(
    {
        " ",
        "!",
        '"',
        "(",
        ")",
        ",",
        ".",
        ":",
        ";",
        "?",
        "A",
        "I",
        "O",
        "Q",
        "S",
        "T",
        "W",
        "Y",
        "a",
        "b",
        "c",
        "d",
        "e",
        "f",
        "h",
        "i",
        "j",
        "k",
        "l",
        "m",
        "n",
        "o",
        "p",
        "q",
        "r",
        "s",
        "t",
        "u",
        "v",
        "w",
        "x",
        "y",
        "z",
        "æ",
        "ç",
        "ð",
        "ø",
        "ŋ",
        "œ",
        "ɐ",
        "ɑ",
        "ɒ",
        "ɔ",
        "ɕ",
        "ɖ",
        "ə",
        "ɚ",
        "ɛ",
        "ɜ",
        "ɟ",
        "ɡ",
        "ɣ",
        "ɤ",
        "ɥ",
        "ɨ",
        "ɪ",
        "ɯ",
        "ɰ",
        "ɲ",
        "ɳ",
        "ɴ",
        "ɸ",
        "ɹ",
        "ɻ",
        "ɽ",
        "ɾ",
        "ʁ",
        "ʂ",
        "ʃ",
        "ʈ",
        "ʊ",
        "ʋ",
        "ʌ",
        "ʎ",
        "ʒ",
        "ʔ",
        "ʝ",
        "ʣ",
        "ʤ",
        "ʥ",
        "ʦ",
        "ʧ",
        "ʨ",
        "ʰ",
        "ʲ",
        "ˈ",
        "ˌ",
        "ː",
        "\u0303",
        "β",
        "θ",
        "χ",
        "ᵊ",
        "ᵝ",
        "ᵻ",
        "—",
        "“",
        "”",
        "…",
        "→",
        "↓",
        "↗",
        "↘",
        "ꭧ",
    }
)

_SUPRASEGMENTAL_STRIP_CHARS: frozenset[str] = frozenset(
    {
        "/",
        "[",
        "]",
        "ˈ",
        "ˌ",
        "ː",
        ":",
        ".",
        "-",
        " ",
        "\t",
        "\n",
        "\r",
        "ʰ",
        "ʲ",
        "ˤ",
        "\u032a",  # combining bridge below (dental t̪/s̪/d̪)
        "\u031e",  # combining down tack below (e̞/o̞)
        "\u0361",  # tie bar top
        "\u035c",  # tie bar bottom
        '"',
        "0",
        "1",
        "2",
        "3",
        "4",
        "5",
        "6",
        "7",
        "8",
        "9",
    }
)

_BROAD_TOKEN_EXPANSIONS: dict[str, tuple[str, ...]] = {
    "ᵐb": ("m", "b"),
    "ⁿd": ("n", "d"),
    "ᵑɡ": ("ŋ", "ɡ"),
    "ᵑg": ("ŋ", "ɡ"),
    "ᵐp": ("m", "p"),
    "ⁿt": ("n", "t"),
    "ᵑk": ("ŋ", "k"),
    "kʷ": ("k", "w"),
    "ɡʷ": ("ɡ", "w"),
    "gʷ": ("ɡ", "w"),
    "pʷ": ("p", "w"),
    "r̃": ("ɾ",),
    "ɾ̃": ("ɾ",),
    "j̃": ("j",),
    "w̃": ("w",),
    "ɲ̃": ("ɲ",),
    "β̃": ("β",),
    "tʃ": ("tʃ",),
    "ʧ": ("tʃ",),
    "tS": ("tʃ",),
    "dʒ": ("dʒ",),
    "ʤ": ("dʒ",),
    "dZ": ("dʒ",),
    "g": ("ɡ",),
    # Ditongos/sequências emitidas como token único pelo wav2vec2-xlsr-53-espeak-cv-ft
    "ai": ("a", "i"),
    "au": ("a", "u"),
    "aɨ": ("a", "ɨ"),
    "ui": ("u", "i"),
    "uɨ": ("u", "ɨ"),
    "ɨu": ("ɨ", "u"),
    "ie": ("i", "e"),
    "oe": ("o", "e"),
    "ja": ("j", "a"),
    "ju": ("j", "u"),
    "aɪ": ("a", "ɪ"),
    "aʊ": ("a", "ʊ"),
    "eɪ": ("e", "ɪ"),
    "eʊ": ("e", "ʊ"),
    "oɪ": ("o", "ɪ"),
    "oʊ": ("o", "ʊ"),
    "əɨ": ("ə", "ɨ"),
    "ɔɨ": ("ɔ", "ɨ"),
    "ɑɨ": ("ɑ", "ɨ"),
}


def normalize_broad_ipa_tokens(tokens: list[str], *, nfc: bool = True) -> list[str]:
    """Normaliza representações IPA amplas entre G2P Tupi e `wav2vec2-xlsr-53-espeak-cv-ft`.

    Mantém intactas distinções fonológicas críticas do Tupi (`/ɨ/` vs `/i/`, `/ʔ/`,
    `/β/` vs `/b/` e vogais nasais vs orais) enquanto alinha pré-nasalizadas (`ᵐb -> m, b`),
    labiovelares (`kʷ -> k, w`), harmônicos (`r̃ -> ɾ`), africadas (`t͡ʃ -> tʃ`),
    ASCII `g -> ɡ`, suprassegmentais/comprimento (`ˈ`, `ː`) e forma Unicode NFC/NFD.
    """
    if not tokens:
        return []

    form = "NFC" if nfc else "NFD"
    out: list[str] = []
    for raw_tok in tokens:
        if not raw_tok:
            continue
        cleaned = "".join(ch for ch in raw_tok if ch not in _SUPRASEGMENTAL_STRIP_CHARS)
        if not cleaned:
            continue
        cleaned_nfc = unicodedata.normalize("NFC", cleaned).replace("g", "ɡ")
        mapped = _BROAD_TOKEN_EXPANSIONS.get(cleaned_nfc)
        if mapped is not None:
            for item in mapped:
                out.append(unicodedata.normalize(form, item))
        else:
            out.append(unicodedata.normalize(form, cleaned_nfc))
    return out

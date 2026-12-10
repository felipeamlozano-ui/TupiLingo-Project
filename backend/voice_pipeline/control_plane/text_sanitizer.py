"""Normalizador ortográfico pré-G2P/pré-VITS e quarentena fonotática para Tupi Antigo."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Optional, Sequence

from voice_pipeline.schemas import TupiVariant

_PUNCT_STRIP_RE = re.compile(r'^[\s,.;:?!()"\[\]{}«»—–\-]+|[\s,.;:?!()"\[\]{}«»—–\-]+$')
_INTRA_WORD_HYPHEN_RE = re.compile(r"(?<=[^\W\d_]|')[-‐‑](?=[^\W\d_]|')")
_OCR_AGU_VOWEL_RE = re.compile(
    r"([aA][gG])([úÚ])(?=[aeiouyáéíóúýâêôãẽĩõũỹŷîûAEIOUYÁÉÍÓÚÝÂÊÔÃẼĨÕŨỸŶÎÛ])"
)
_NAVARRO_YWY_RE = re.compile(r"([yY])([wW])([yY])")
_NAVARRO_GUASU_RE = re.compile(r"([gG])([uU])([aA][sS][uúUÚ])")
_NAVARRO_KUARASY_RE = re.compile(r"([kK])([uU])([aA][rR][aA][sS][yýYÝ])")
_NAVARRO_YANDE_RE = re.compile(r"\b([yY])([aA][nN][dD])([eéEÉ])\b")
_NAVARRO_C_BACK_RE = re.compile(r"([cC])(?=[aAoOuUáÁóÓúÚâÂôÔãÃõÕũŨûÛ])")

_VOWEL_CHARS: frozenset[str] = frozenset(
    "aeiouyáéíóúýâêôãẽĩõũỹŷîûAEIOUYÁÉÍÓÚÝÂÊÔÃẼĨÕŨỸŶÎÛ"
)
_VALID_TUPI_CHARS: frozenset[str] = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "áéíóúýâêôãẽĩõũỹŷîûÁÉÍÓÚÝÂÊÔÃẼĨÕŨỸŶÎÛçÇñÑ'"
)
_CLASSICAL_DISALLOWED_LETTERS: frozenset[str] = frozenset({"w", "f", "l", "v", "z"})
_REVITALIZED_DISALLOWED_LETTERS: frozenset[str] = frozenset({"f", "l", "v", "z"})
_NON_TUPI_WORDS: frozenset[str] = frozenset(
    {
        "wane",
        "the",
        "and",
        "for",
        "with",
        "from",
        "this",
        "that",
        "page",
        "chapter",
        "http",
        "https",
        "www",
    }
)
_FORBIDDEN_CONSONANT_CLUSTERS: frozenset[str] = frozenset(
    {
        "gd",
        "bd",
        "bg",
        "db",
        "dg",
        "gb",
        "gz",
        "bz",
        "dz",
        "dt",
        "td",
        "bp",
        "pb",
        "gk",
        "kg",
        "fv",
        "vf",
        "zx",
        "xz",
        "sz",
        "zs",
        "ck",
        "kc",
        "dl",
        "tl",
        "kl",
        "gl",
        "bl",
        "pl",
        "fl",
        "vl",
        "dr",
        "tr",
        "kr",
        "gr",
        "br",
        "pr",
        "fr",
        "vr",
    }
)
_DIGRAPH_PLACEHOLDERS: tuple[tuple[str, str], ...] = (
    ("ngû", "G"),
    ("ngu", "G"),
    ("nh", "N"),
    ("ch", "S"),
    ("mb", "B"),
    ("nd", "D"),
    ("ng", "G"),
    ("qû", "K"),
    ("kû", "K"),
    ("gû", "W"),
    ("qu", "K"),
    ("gu", "W"),
    ("kw", "K"),
    ("gw", "W"),
    ("ss", "s"),
    ("rr", "r"),
)
_PHONEME_VOWEL_MASK_CHARS: frozenset[str] = frozenset(
    "aeiouyáéíóúýâêôãẽĩõũỹŷîû'"
)


@dataclass(slots=True, frozen=True)
class SanitizationResult:
    """Resultado estruturado da sanitização pré-G2P/pré-VITS e checagem fonotática."""

    original_text: str
    sanitized_text: str
    variant: TupiVariant
    applied_rules: tuple[str, ...]
    quarantined: bool
    quarantine_reasons: tuple[str, ...]
    flagged_tokens: tuple[str, ...]


def _pre_normalize_unicode(text: str) -> str:
    import unicodedata

    normalized = unicodedata.normalize("NFC", text or "")
    normalized = normalized.replace("’", "'").replace("\u02bc", "'")
    return (
        normalized.replace("y\u0303", "ỹ")
        .replace("y\u0301", "ý")
        .replace("y\u0302", "ŷ")
        .replace("i\u0302", "î")
        .replace("u\u0302", "û")
    )


def _mask_digraphs_for_phonotactics(token_lower: str) -> str:
    """Substitui dígrafos válidos do Tupi por marcadores consonantais únicos para checagem de encontros."""
    masked = token_lower
    for src, dst in _DIGRAPH_PLACEHOLDERS:
        masked = masked.replace(src, dst)
    return masked


def _check_token_phonotactics(token: str, variant: TupiVariant) -> list[str]:
    """Valida um token limpo contra a fonotática do Tupi Antigo; retorna motivos de quarentena."""
    reasons: list[str] = []
    lower = token.lower()

    if token == "'" or token.endswith("'"):
        reasons.append("trailing_glottal_apostrophe")
    elif token.startswith("'") or "''" in token:
        reasons.append("invalid_glottal_apostrophe")

    if any(ch.isdigit() for ch in token):
        reasons.append("non_tupi_digits")

    if any(ch not in _VALID_TUPI_CHARS for ch in token):
        reasons.append("non_tupi_characters")

    if lower in _NON_TUPI_WORDS:
        reasons.append("non_tupi_lexical_word")

    disallowed = (
        _CLASSICAL_DISALLOWED_LETTERS
        if variant == "TUPI_CLASSICO"
        else _REVITALIZED_DISALLOWED_LETTERS
    )
    if any(ch in disallowed for ch in lower) or (variant == "TUPI_REVITALIZADO" and lower.startswith("w")):
        reasons.append("non_tupi_grapheme")

    if re.search(r"q(?![uû])", lower):
        reasons.append("non_tupi_q_without_u")

    if not any(ch in _VOWEL_CHARS for ch in token):
        reasons.append("no_vowel_nucleus")

    masked = _mask_digraphs_for_phonotactics(lower)
    consonant_run = ""
    for ch in masked:
        if ch in _PHONEME_VOWEL_MASK_CHARS:
            consonant_run = ""
            continue
        consonant_run += ch
        if len(consonant_run) >= 3:
            reasons.append(f"invalid_consonant_cluster:{consonant_run}")
            break
        if len(consonant_run) == 2 and consonant_run in _FORBIDDEN_CONSONANT_CLUSTERS:
            reasons.append(f"invalid_consonant_cluster:{consonant_run}")
            break

    return reasons


class TupiTextSanitizer:
    """Normalizador ortográfico Tupi Antigo (Navarro) e filtro de quarentena pré-síntese."""

    def sanitize_text(
        self,
        text: str,
        variant: TupiVariant = "TUPI_CLASSICO",
    ) -> SanitizationResult:
        """Aplica correção OCR, unificação Navarro, remoção de hífen morfológico e quarentena."""
        original = text or ""
        applied_rules: list[str] = []

        current = _pre_normalize_unicode(original).strip()

        # 1. Correção de OCR: agú + vogal -> agû (preserva /ɡʷ/ sem deslocar tônica)
        after_ocr = _OCR_AGU_VOWEL_RE.sub(
            lambda m: m.group(1) + ("Û" if m.group(2).isupper() else "û"),
            current,
        )
        if after_ocr != current:
            applied_rules.append("ocr_agu_to_agu_circumflex")
            current = after_ocr

        # 2. Unificação ortográfica Tupi Antigo Navarro
        after_ywy = _NAVARRO_YWY_RE.sub(
            lambda m: m.group(1) + ("B" if m.group(2).isupper() else "b") + m.group(3),
            current,
        )
        if after_ywy != current:
            applied_rules.append("navarro_ywy_to_yby")
            current = after_ywy

        after_guasu = _NAVARRO_GUASU_RE.sub(
            lambda m: m.group(1) + ("Û" if m.group(2).isupper() else "û") + m.group(3),
            current,
        )
        if after_guasu != current:
            applied_rules.append("navarro_guasu_to_gwasu")
            current = after_guasu

        after_kuarasy = _NAVARRO_KUARASY_RE.sub(
            lambda m: m.group(1) + ("Û" if m.group(2).isupper() else "û") + m.group(3),
            current,
        )
        if after_kuarasy != current:
            applied_rules.append("navarro_kuarasy_to_kwasu")
            current = after_kuarasy

        after_yande = _NAVARRO_YANDE_RE.sub(
            lambda m: ("Î" if m.group(1).isupper() else "î")
            + m.group(2)
            + ("É" if m.group(3).isupper() else "é"),
            current,
        )
        if after_yande != current:
            applied_rules.append("navarro_yande_to_iande")
            current = after_yande

        after_c = _NAVARRO_C_BACK_RE.sub(
            lambda m: "K" if m.group(1).isupper() else "k",
            current,
        )
        if after_c != current:
            applied_rules.append("navarro_c_back_to_k")
            current = after_c

        # 3. Remoção de hífens morfológicos intra-palavra preservando apóstrofo glotal '
        after_hyphen = _INTRA_WORD_HYPHEN_RE.sub("", current)
        if after_hyphen != current:
            applied_rules.append("strip_morphological_hyphens")
            current = after_hyphen

        current = re.sub(r"\s+", " ", current).strip()

        # 4. Quarentena fonotática pré-síntese
        quarantine_reasons: list[str] = []
        flagged_tokens: list[str] = []

        if not current:
            quarantine_reasons.append("empty_text")
        else:
            for raw_tok in re.split(r"\s+", current):
                cleaned = _PUNCT_STRIP_RE.sub("", raw_tok)
                if not cleaned:
                    continue
                tok_reasons = _check_token_phonotactics(cleaned, variant)
                if tok_reasons:
                    flagged_tokens.append(cleaned)
                    for reason in tok_reasons:
                        if reason not in quarantine_reasons:
                            quarantine_reasons.append(reason)

        return SanitizationResult(
            original_text=original,
            sanitized_text=current,
            variant=variant,
            applied_rules=tuple(applied_rules),
            quarantined=bool(quarantine_reasons),
            quarantine_reasons=tuple(quarantine_reasons),
            flagged_tokens=tuple(flagged_tokens),
        )


_DEFAULT_SANITIZER = TupiTextSanitizer()


def sanitize_tupi_text(
    text: str,
    variant: TupiVariant = "TUPI_CLASSICO",
) -> SanitizationResult:
    """Função utilitária padrão para sanitização e checagem fonotática pré-G2P/pré-VITS."""
    return _DEFAULT_SANITIZER.sanitize_text(text, variant=variant)


def record_quarantine_entry(
    quarantine_path: Path | str,
    *,
    utterance_id: str,
    original_text: str,
    sanitized_text: str,
    variant: TupiVariant,
    reasons: Sequence[str],
    flagged_tokens: Sequence[str] = (),
    metadata: Optional[dict[str, Any]] = None,
) -> Path:
    """Registra uma utterance descartada pela quarentena fonotática em `corpus_quarantine.jsonl`."""
    target = Path(quarantine_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    entry: dict[str, Any] = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "utterance_id": utterance_id,
        "variant": variant,
        "original_text": original_text,
        "sanitized_text": sanitized_text,
        "reasons": list(reasons),
        "flagged_tokens": list(flagged_tokens),
        "metadata": dict(metadata) if metadata else {},
    }
    with target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return target

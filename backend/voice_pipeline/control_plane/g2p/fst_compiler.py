"""Compilador G2P determinístico baseado em FST/cascata de regras para Tupi Clássico e Revitalizado."""

from dataclasses import dataclass
import re
import unicodedata
from typing import Any

from voice_pipeline.control_plane.g2p.phoneme_inventory import (
    ALL_PHONEME_SPECS,
    KOKORO_IPA_VOCAB,
    MMS_GRN_VOCAB,
    TUPI_EXCLUSIVE_PHONEMES,
    PhonemeSpec,
    get_inventory,
    tokenize_ipa,
)
from voice_pipeline.control_plane.text_sanitizer import sanitize_tupi_text
from voice_pipeline.schemas import TupiVariant

_ORAL_VOWELS: frozenset[str] = frozenset({"a", "e", "i", "o", "u", "ɨ"})
_NASAL_VOWELS: frozenset[str] = frozenset({"ã", "ẽ", "ĩ", "õ", "ũ", "ɨ̃"})
_ALL_VOWEL_PHONEMES: frozenset[str] = _ORAL_VOWELS | _NASAL_VOWELS

_NASAL_HARMONY_MAP: dict[str, str] = {
    "j": "j̃",
    "w": "w̃",
    "ɾ": "r̃",
}

_GRAPHEME_VOWEL_CHARS: frozenset[str] = frozenset(
    {
        "a",
        "e",
        "i",
        "o",
        "u",
        "á",
        "é",
        "í",
        "ó",
        "ú",
        "â",
        "ê",
        "ô",
        "ã",
        "ẽ",
        "ĩ",
        "õ",
        "ũ",
    }
)

_STRESS_MARKS: dict[str, str] = {
    "á": "a",
    "é": "e",
    "í": "i",
    "ó": "o",
    "ú": "u",
    "ý": "ɨ",
    "â": "a",
    "ê": "e",
    "ô": "o",
}

_TILDE_VOWELS: dict[str, str] = {
    "ã": "ã",
    "ẽ": "ẽ",
    "ĩ": "ĩ",
    "õ": "õ",
    "ũ": "ũ",
    "ỹ": "ɨ̃",
    "ŷ": "ɨ̃",
}

_PLAIN_VOWELS: dict[str, str] = {
    "a": "a",
    "e": "e",
    "i": "i",
    "o": "o",
    "u": "u",
}

_FRONT_VOWELS_ORTH: frozenset[str] = frozenset({"e", "i", "é", "í", "ê", "ẽ", "ĩ"})
_PUNCT_STRIP_RE = re.compile(r'^[\s,.;:?!()"\[\]{}«»—–\-]+|[\s,.;:?!()"\[\]{}«»—–\-]+$')
_IPA_ONLY_CHARS: frozenset[str] = frozenset(
    {"ɨ", "ʔ", "ɾ", "β", "ɲ", "ŋ", "ɡ", "ʃ", "ˈ", "ˌ", "ᵐ", "ⁿ", "ᵑ", "ʷ"}
)
_KOKORO_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("ᵐb", "mb"),
    ("ⁿd", "nd"),
    ("ᵑɡ", "ŋɡ"),
    ("ᵑg", "ŋɡ"),
    ("ᵐp", "mp"),
    ("ⁿt", "nt"),
    ("ᵑk", "ŋk"),
    ("kʷ", "kw"),
    ("ɡʷ", "ɡw"),
    ("gʷ", "ɡw"),
    ("pʷ", "pw"),
    ("r̃", "ɾ"),
    ("ɾ̃", "ɾ"),
    ("j̃", "j"),
    ("w̃", "w"),
    ("ɲ̃", "ɲ"),
    ("t͡ʃ", "tʃ"),
    ("t͜ʃ", "tʃ"),
    ("d͡ʒ", "dʒ"),
    ("d͜ʒ", "dʒ"),
)
_GUARANI_STRESS_FALLBACK: dict[str, str] = {
    "â": "á",
    "ê": "é",
    "ô": "ó",
    "à": "a",
    "ü": "u",
}


@dataclass(slots=True)
class _PhoneUnit:
    symbol: str
    stressed: bool = False


class TupiG2PCompiler:
    """Conversor grafema->fonema (FST determinístico) e ponte fonética para TTS."""

    def __init__(self) -> None:
        self._phonetic_compiler: Any = None

    def _get_phonetic_compiler(self) -> Any:
        if self._phonetic_compiler is None:
            from voice_pipeline.phonetic_engine.phonology.phonetic_ir import TupiPhoneticCompiler

            self._phonetic_compiler = TupiPhoneticCompiler()
        return self._phonetic_compiler

    def _consult_phonetic_ir(self, word: str) -> Any:
        """Consulta `TupiPhoneticCompiler` (`PhoneticIR`) para alinhar acento lexical, /ɨ/, /ʔ/ e /ɨ̯/."""
        from voice_pipeline.phonetic_engine.linguistic_ground_truth import TupiLexicalRecord
        from voice_pipeline.phonetic_engine.phonology.ground_truth import get_navarro_entry

        entry = get_navarro_entry(word)
        if entry is None:
            return None
        record = TupiLexicalRecord(
            id=entry.word_id,
            grafia_original=entry.grafia,
            significado=entry.meaning_pt,
            segmentacao_silabica=list(entry.syllables_ipa),
            fonemas=[],
            transcricao_ipa=entry.ipa,
            alofones_documentados=[],
            nasalizacao={},
            qualidade_vocalica=[],
            caracteristicas_consonantais=[],
            estrutura_silabica=[],
            acentuacao_prosodia={"padrao": entry.stress_pattern},
            variante_convencao=entry.linguistic_variant,
            fonte_bibliografica=entry.reference_provenance,
            nivel_confianca=0.98,
        )
        return self._get_phonetic_compiler().compile(record)

    def grapheme_to_ipa(self, text: str, variant: TupiVariant = "TUPI_CLASSICO") -> str:
        """Converte texto ortográfico Tupi em transcrição fonológica IPA delimitada por `/.../`."""
        if variant not in ("TUPI_CLASSICO", "TUPI_REVITALIZADO"):
            raise ValueError(f"Variante Tupi inválida: {variant}")

        normalized = sanitize_tupi_text(text or "", variant=variant).sanitized_text
        if not normalized:
            return ""

        raw_words = re.split(r"\s+", normalized)
        ipa_words: list[str] = []
        for raw_word in raw_words:
            cleaned = _PUNCT_STRIP_RE.sub("", raw_word).replace("’", "'").replace("\u02bc", "'")
            if not cleaned:
                continue
            transcribed = self._transcribe_word(cleaned, variant)
            if transcribed:
                ipa_words.append(transcribed)

        if not ipa_words:
            return ""
        return f"/{' '.join(ipa_words)}/"

    def _transcribe_word(self, word: str, variant: TupiVariant) -> str:
        # Trata hífen morfológico interno preservando palavra fonológica única contínua.
        w = unicodedata.normalize("NFC", word.lower()).replace("-", "")
        # Pre-normaliza formas combinantes raras (ex.: y + \u0303 -> ỹ, y + \u0301 -> ý).
        w = w.replace("y\u0303", "ỹ").replace("y\u0301", "ý").replace("y\u0302", "ŷ")
        w = w.replace("i\u0302", "î").replace("u\u0302", "û")

        units = self._grapheme_fst(w, variant)
        if not units:
            return ""

        syllables = self._syllabify(units)
        if not syllables:
            return "".join(u.symbol for u in units)

        self._apply_nasal_harmony(syllables)
        stressed_idx = self._resolve_stress_syllable(syllables)
        if variant == "TUPI_CLASSICO" and not any(u.stressed for syl in syllables for u in syl):
            ir = self._consult_phonetic_ir(w)
            if ir is not None and ir.syllables:
                ir_stressed = next((i for i, s in enumerate(ir.syllables) if s.is_stressed), None)
                if ir_stressed is not None and 0 <= ir_stressed < len(syllables):
                    stressed_idx = ir_stressed

        parts: list[str] = []
        for idx, syl in enumerate(syllables):
            syl_str = "".join(u.symbol for u in syl)
            if idx == stressed_idx:
                parts.append(f"ˈ{syl_str}")
            else:
                parts.append(syl_str)
        return "".join(parts)

    def _grapheme_fst(self, word: str, variant: TupiVariant) -> list[_PhoneUnit]:
        units: list[_PhoneUnit] = []
        n = len(word)
        i = 0

        while i < n:
            ch = word[i]

            # Ignora caracteres não alfabéticos e não glotais no interior da palavra.
            if not (ch.isalpha() or ch == "'"):
                i += 1
                continue

            # Oclusiva glotal (apóstrofo entre ou antes de vogais/consoantes).
            if ch == "'":
                units.append(_PhoneUnit("ʔ"))
                i += 1
                continue

            # Labiovelares e dígrafos em ordem de prioridade longest-match.
            if word.startswith("ngu", i) and i + 3 < n and (word[i + 3] in _GRAPHEME_VOWEL_CHARS or word[i + 3] == "y"):
                units.append(_PhoneUnit("ᵑɡ"))
                units.append(_PhoneUnit("w"))
                i += 3
                continue

            if word.startswith("ngû", i):
                units.append(_PhoneUnit("ᵑɡ"))
                units.append(_PhoneUnit("w"))
                i += 3
                continue

            if word.startswith(("qû", "kû", "kw"), i) and i + 2 < n and (
                word[i + 2] in _GRAPHEME_VOWEL_CHARS or word[i + 2] in ("y", "ŷ", "ỹ")
            ):
                units.append(_PhoneUnit("kʷ"))
                i += 2
                continue

            if word.startswith("qu", i) and i + 2 < n:
                nxt = word[i + 2]
                if nxt in _FRONT_VOWELS_ORTH:
                    units.append(_PhoneUnit("k"))
                    i += 2
                    continue
                if nxt in _GRAPHEME_VOWEL_CHARS or nxt in ("y", "ŷ", "ỹ"):
                    units.append(_PhoneUnit("kʷ"))
                    i += 2
                    continue

            if word.startswith("ku", i) and i + 2 < n:
                nxt = word[i + 2]
                if nxt in _GRAPHEME_VOWEL_CHARS or nxt in ("y", "ŷ", "ỹ"):
                    units.append(_PhoneUnit("kʷ"))
                    i += 2
                    continue

            if word.startswith(("gû", "gw"), i) and i + 2 < n and (
                word[i + 2] in _GRAPHEME_VOWEL_CHARS or word[i + 2] in ("y", "ŷ", "ỹ")
            ):
                units.append(_PhoneUnit("ɡʷ"))
                i += 2
                continue

            if word.startswith("gu", i) and i + 2 < n:
                nxt = word[i + 2]
                if nxt in ("a", "á", "â", "ã", "o", "ó", "ô", "õ", "y", "ý", "ŷ", "ỹ"):
                    units.append(_PhoneUnit("ɡʷ"))
                    i += 2
                    continue
                if nxt in _FRONT_VOWELS_ORTH:
                    units.append(_PhoneUnit("ɡ"))
                    i += 2
                    continue

            # Pré-nasalizadas: mb, nd, ng
            if word.startswith("mb", i):
                units.append(_PhoneUnit("ᵐb"))
                i += 2
                continue
            if word.startswith("nd", i):
                units.append(_PhoneUnit("ⁿd"))
                i += 2
                continue
            if word.startswith("ng", i):
                units.append(_PhoneUnit("ᵑɡ"))
                i += 2
                continue

            # Dígrafos palatais / fricativos
            if word.startswith("nh", i):
                units.append(_PhoneUnit("ɲ"))
                i += 2
                continue
            if word.startswith("ch", i):
                units.append(_PhoneUnit("ʃ"))
                i += 2
                continue

            # Geminadas ortográficas ocasionais (ex.: rr, ss)
            if word.startswith("ss", i):
                units.append(_PhoneUnit("s"))
                i += 2
                continue
            if word.startswith("rr", i):
                units.append(_PhoneUnit("ɾ"))
                i += 2
                continue

            # Regras para 'y', 'ŷ', 'ỹ', 'ý'
            if ch == "ŷ":
                next_ch = word[i + 1] if i + 1 < n else ""
                if next_ch in _GRAPHEME_VOWEL_CHARS:
                    # 'ŷ' pré-vocálico (ex.: apŷaba) -> semivogal central /ɨ̯/ na sílaba tônica
                    units.append(_PhoneUnit("ɨ̯", stressed=True))
                else:
                    units.append(_PhoneUnit("ɨ̃", stressed=True))
                i += 1
                continue
            if ch == "ỹ":
                units.append(_PhoneUnit("ɨ̃", stressed=False))
                i += 1
                continue
            if ch == "ý":
                units.append(_PhoneUnit("ɨ", stressed=True))
                i += 1
                continue
            if ch == "y":
                prev_ch = word[i - 1] if i > 0 else ""
                next_ch = word[i + 1] if i + 1 < n else ""
                # 'y' antes de vogal oral/nasal atua como glide /j/ (ex.: Yawaraté, Yasy, Tamuya)
                if next_ch in _GRAPHEME_VOWEL_CHARS:
                    units.append(_PhoneUnit("j"))
                # 'y' pós-vocálico em coda/ditongo atua como glide /j/ (ex.: Marã'ey), salvo após gu/qu
                elif prev_ch in _GRAPHEME_VOWEL_CHARS and not (
                    i >= 2 and word[i - 2 : i] in ("gu", "qu")
                ):
                    units.append(_PhoneUnit("j"))
                else:
                    units.append(_PhoneUnit("ɨ"))
                i += 1
                continue

            # Semivogais explícitas
            if ch in ("î", "j"):
                units.append(_PhoneUnit("j"))
                i += 1
                continue
            if ch in ("û", "w"):
                units.append(_PhoneUnit("w"))
                i += 1
                continue

            # Vogais com marca aguda/circunflexa
            if ch in _STRESS_MARKS:
                units.append(_PhoneUnit(_STRESS_MARKS[ch], stressed=True))
                i += 1
                continue

            # Vogais nasais com til
            if ch in _TILDE_VOWELS:
                units.append(_PhoneUnit(_TILDE_VOWELS[ch]))
                i += 1
                continue

            # Vogais simples
            if ch in _PLAIN_VOWELS:
                units.append(_PhoneUnit(_PLAIN_VOWELS[ch]))
                i += 1
                continue

            # Consoantes simples
            if ch == "b":
                units.append(_PhoneUnit("β" if variant == "TUPI_CLASSICO" else "b"))
            elif ch == "ñ":
                units.append(_PhoneUnit("ɲ"))
            elif ch == "x":
                units.append(_PhoneUnit("ʃ"))
            elif ch == "ç":
                units.append(_PhoneUnit("s"))
            elif ch == "c":
                next_ch = word[i + 1] if i + 1 < n else ""
                units.append(_PhoneUnit("s" if next_ch in _FRONT_VOWELS_ORTH else "k"))
            elif ch == "g":
                units.append(_PhoneUnit("ɡ"))
            elif ch == "r":
                units.append(_PhoneUnit("ɾ"))
            elif ch in ("p", "t", "k", "m", "n", "s", "h", "d", "f", "l", "v", "z"):
                units.append(_PhoneUnit(ch))
            else:
                units.append(_PhoneUnit(ch))

            i += 1

        return units

    def _syllabify(self, units: list[_PhoneUnit]) -> list[list[_PhoneUnit]]:
        vowel_indices = [idx for idx, u in enumerate(units) if u.symbol in _ALL_VOWEL_PHONEMES]
        if not vowel_indices:
            return [units] if units else []

        syllables: list[list[_PhoneUnit]] = []
        cursor = 0
        for v_pos, v_idx in enumerate(vowel_indices):
            onset_start = v_idx - 1 if (v_idx > cursor and units[v_idx - 1].symbol not in _ALL_VOWEL_PHONEMES) else v_idx
            if (
                onset_start > cursor
                and units[onset_start].symbol == "ɨ̯"
                and units[onset_start - 1].symbol not in _ALL_VOWEL_PHONEMES
            ):
                onset_start -= 1

            if onset_start > cursor and syllables:
                # Consoantes intermediárias não alocadas no ataque ficam na coda da sílaba anterior.
                syllables[-1].extend(units[cursor:onset_start])
                cursor = onset_start

            coda_end = v_idx + 1
            if v_pos + 1 == len(vowel_indices):
                coda_end = len(units)

            syllables.append(units[cursor:coda_end])
            cursor = coda_end

        return syllables

    def _apply_nasal_harmony(self, syllables: list[list[_PhoneUnit]]) -> None:
        """Propaga nasalidade regressiva/tautosilábica em glides e tepe adjacentes a vogal nasal."""
        for syl in syllables:
            has_nasal_vowel = any(u.symbol in _NASAL_VOWELS for u in syl)
            if not has_nasal_vowel:
                continue
            for u in syl:
                if u.symbol in _NASAL_HARMONY_MAP:
                    u.symbol = _NASAL_HARMONY_MAP[u.symbol]

    def _resolve_stress_syllable(self, syllables: list[list[_PhoneUnit]]) -> int:
        """Retorna o índice da sílaba tônica (oxítona por padrão, salvo marca aguda/circunflexa)."""
        for idx, syl in enumerate(syllables):
            if any(u.stressed for u in syl):
                return idx
        return len(syllables) - 1

    def synthesize_phonetic_bridge(
        self, ipa: str, variant: TupiVariant = "TUPI_CLASSICO"
    ) -> dict[str, Any]:
        """Gera matriz articulatória e formântica por fonema para orientar síntese Stage 1."""
        inventory = get_inventory(variant)
        tokens = tokenize_ipa(ipa)

        phoneme_entries: list[dict[str, Any]] = []
        total_duration_ms = 0.0
        exclusive_count = 0

        for tok in tokens:
            spec: PhonemeSpec | None = inventory.get(tok) or ALL_PHONEME_SPECS.get(tok)
            if spec is None:
                # Fallback acústico seguro para qualquer símbolo atípico
                spec = PhonemeSpec(
                    symbol=tok,
                    category="unknown",
                    articulation="unspecified",
                    voiced=True,
                    nasal=False,
                    is_tupi_exclusive=(tok in TUPI_EXCLUSIVE_PHONEMES),
                    variants=(variant,),
                    f1_hz=450.0,
                    f2_hz=1450.0,
                    f3_hz=2400.0,
                    duration_ms=85.0,
                )

            if tok in TUPI_EXCLUSIVE_PHONEMES:
                exclusive_count += 1

            total_duration_ms += spec.duration_ms
            timbre_note = spec.timbre_note
            if tok == "s" and variant == "TUPI_CLASSICO" and not timbre_note:
                timbre_note = "sibilante_dental_laminal_historica_tupi_classico"

            phoneme_entries.append(
                {
                    "symbol": tok,
                    "is_tupi_exclusive": tok in TUPI_EXCLUSIVE_PHONEMES,
                    "category": spec.category,
                    "articulation": spec.articulation,
                    "voiced": spec.voiced,
                    "nasal": spec.nasal,
                    "f1_hz": spec.f1_hz,
                    "f2_hz": spec.f2_hz,
                    "f3_hz": spec.f3_hz,
                    "duration_ms": spec.duration_ms,
                    "glottal_closure_ms": spec.glottal_closure_ms,
                    "nasal_murmur_ms": spec.nasal_murmur_ms,
                    "release_ms": spec.release_ms,
                    "timbre_note": timbre_note,
                }
            )

        active_sec = total_duration_ms / 1000.0 if total_duration_ms > 0 else 0.0
        phonemes_per_sec = round(len(tokens) / active_sec, 3) if active_sec > 0 else 0.0

        return {
            "variant": variant,
            "ipa": ipa,
            "tokens": tokens,
            "phoneme_count": len(tokens),
            "tupi_exclusive_count": exclusive_count,
            "total_duration_ms": round(total_duration_ms, 2),
            "phonemes": phoneme_entries,
            "acoustic_profile": {
                "dental_sibilant_timbre": (variant == "TUPI_CLASSICO" and "s" in tokens),
                "bilabial_fricative_allophony": (variant == "TUPI_CLASSICO" and "β" in tokens),
                "expected_phonemes_per_sec": phonemes_per_sec,
            },
        }

    def to_guarani_bridge(self, text: str, variant: TupiVariant = "TUPI_CLASSICO") -> str:
        """Converte ortografia ou IPA Tupi para ponte ortográfica 100% válida em `mms-tts-grn`."""
        if variant not in ("TUPI_CLASSICO", "TUPI_REVITALIZADO"):
            raise ValueError(f"Variante Tupi inválida: {variant}")

        raw = unicodedata.normalize("NFC", text or "").strip()
        if not raw:
            return ""

        is_ipa = (
            (raw.startswith("/") and raw.endswith("/"))
            or (raw.startswith("[") and raw.endswith("]"))
            or any(ch in _IPA_ONLY_CHARS for ch in raw)
        )
        if is_ipa:
            converted = self._ipa_to_guarani_bridge(raw, variant)
        else:
            sanitized_raw = sanitize_tupi_text(raw, variant=variant).sanitized_text
            converted = self._orthography_to_guarani_bridge(sanitized_raw, variant)

        filtered = "".join(ch for ch in converted if ch in MMS_GRN_VOCAB)
        return re.sub(r"\s+", " ", filtered).strip()

    def _ipa_to_guarani_bridge(self, ipa: str, variant: TupiVariant) -> str:
        s = unicodedata.normalize("NFC", ipa).lower()
        for ch in ("/", "[", "]", ".", "ˈ", "ˌ", "-", "ː", "\u0361", "\u035c", "\u032f"):
            s = s.replace(ch, "")
        for src, dst in (
            ("ᵐb", "mb"),
            ("ⁿd", "nd"),
            ("ᵑɡ", "ng"),
            ("ᵑg", "ng"),
            ("ᵐp", "mp"),
            ("ⁿt", "nt"),
            ("ᵑk", "nk"),
            ("kʷ", "ku"),
            ("ɡʷ", "gu"),
            ("gʷ", "gu"),
            ("pʷ", "pu"),
            ("ɨ̃", "ỹ"),
            ("r̃", "r"),
            ("ɾ̃", "r"),
            ("j̃", "i"),
            ("w̃", "u"),
            ("ɲ̃", "ñ"),
            ("β̃", "v" if variant == "TUPI_CLASSICO" else "b"),
            ("tʃ", "ch"),
            ("ʧ", "ch"),
            ("dʒ", "j"),
            ("ʤ", "j"),
            ("ʔ", "'"),
            ("ɨ", "y"),
            ("ɲ", "ñ"),
            ("ŋ", "ng"),
            ("ʃ", "ch"),
            ("ɾ", "r"),
            ("ɡ", "g"),
            ("j", "i"),
            ("w", "u"),
            ("β", "v" if variant == "TUPI_CLASSICO" else "b"),
        ):
            s = s.replace(src, dst)
        return s

    def _orthography_to_guarani_bridge(self, text: str, variant: TupiVariant) -> str:
        s = unicodedata.normalize("NFC", text.lower())
        s = s.replace("’", "'").replace("\u02bc", "'")
        s = (
            s.replace("y\u0303", "ỹ")
            .replace("y\u0301", "ý")
            .replace("y\u0302", "ŷ")
            .replace("i\u0302", "î")
            .replace("u\u0302", "û")
        )
        s = re.sub(r"[,.;:?!()\[\]{}\"«»–]+", " ", s)
        words = [w for w in re.split(r"\s+", s) if w]
        out_words: list[str] = []

        for raw_word in words:
            w = raw_word.replace("-", "")
            if not w:
                continue
            buf: list[str] = []
            n = len(w)
            i = 0
            while i < n:
                ch = w[i]
                if ch == "'":
                    buf.append("'")
                    i += 1
                    continue
                if w.startswith("nh", i):
                    buf.append("ñ")
                    i += 2
                    continue
                if w.startswith("ch", i):
                    buf.append("ch")
                    i += 2
                    continue
                if w.startswith("ngu", i) and i + 3 < n and (w[i + 3] in _GRAPHEME_VOWEL_CHARS or w[i + 3] == "y"):
                    buf.append("ngu")
                    i += 3
                    continue
                if w.startswith("ngû", i):
                    buf.append("ngu")
                    i += 3
                    continue
                if w.startswith(("qû", "kû", "kw"), i) and i + 2 < n and (
                    w[i + 2] in _GRAPHEME_VOWEL_CHARS or w[i + 2] in ("y", "ŷ", "ỹ")
                ):
                    buf.append("ku")
                    i += 2
                    continue
                if w.startswith("qu", i) and i + 2 < n:
                    nxt = w[i + 2]
                    if nxt in _FRONT_VOWELS_ORTH:
                        buf.append("k")
                        i += 2
                        continue
                    if nxt in _GRAPHEME_VOWEL_CHARS or nxt in ("y", "ŷ", "ỹ"):
                        buf.append("ku")
                        i += 2
                        continue
                if w.startswith("ku", i) and i + 2 < n and (
                    w[i + 2] in _GRAPHEME_VOWEL_CHARS or w[i + 2] in ("y", "ŷ", "ỹ")
                ):
                    buf.append("ku")
                    i += 2
                    continue
                if w.startswith(("gû", "gw"), i) and i + 2 < n and (
                    w[i + 2] in _GRAPHEME_VOWEL_CHARS or w[i + 2] in ("y", "ŷ", "ỹ")
                ):
                    buf.append("gu")
                    i += 2
                    continue
                if w.startswith("gu", i) and i + 2 < n:
                    nxt = w[i + 2]
                    if nxt in ("a", "á", "â", "ã", "o", "ó", "ô", "õ", "y", "ý", "ŷ", "ỹ"):
                        buf.append("gu")
                        i += 2
                        continue
                    if nxt in _FRONT_VOWELS_ORTH:
                        buf.append("g")
                        i += 2
                        continue
                if w.startswith("mb", i):
                    buf.append("mb")
                    i += 2
                    continue
                if w.startswith("nd", i):
                    buf.append("nd")
                    i += 2
                    continue
                if w.startswith("ng", i):
                    buf.append("ng")
                    i += 2
                    continue
                if w.startswith("ss", i):
                    buf.append("s")
                    i += 2
                    continue
                if w.startswith("rr", i):
                    buf.append("r")
                    i += 2
                    continue
                if ch in ("ŷ", "ỹ"):
                    buf.append("ỹ")
                    i += 1
                    continue
                if ch == "ý":
                    buf.append("ý")
                    i += 1
                    continue
                if ch == "y":
                    prev_ch = w[i - 1] if i > 0 else ""
                    next_ch = w[i + 1] if i + 1 < n else ""
                    if next_ch in _GRAPHEME_VOWEL_CHARS:
                        buf.append("j")
                    elif prev_ch in _GRAPHEME_VOWEL_CHARS and not (
                        i >= 2 and w[i - 2 : i] in ("gu", "qu")
                    ):
                        buf.append("i")
                    else:
                        buf.append("y")
                    i += 1
                    continue
                if ch in ("î", "j"):
                    buf.append("j")
                    i += 1
                    continue
                if ch in ("û", "w"):
                    buf.append("u")
                    i += 1
                    continue
                if ch == "x":
                    buf.append("ch")
                    i += 1
                    continue
                if ch == "b":
                    buf.append("v" if variant == "TUPI_CLASSICO" else "b")
                    i += 1
                    continue
                if ch == "ç":
                    buf.append("s")
                    i += 1
                    continue
                if ch == "c":
                    next_ch = w[i + 1] if i + 1 < n else ""
                    buf.append("s" if next_ch in _FRONT_VOWELS_ORTH else "k")
                    i += 1
                    continue
                mapped_ch = _GUARANI_STRESS_FALLBACK.get(ch, ch)
                if mapped_ch in MMS_GRN_VOCAB:
                    buf.append(mapped_ch)
                i += 1

            word_out = "".join(buf)
            if word_out:
                word_out = re.sub(r"(ku|gu)([aá])", r"\1-\2", word_out)
                word_out = re.sub(r"([aeiouy])\1", r"\1-\1", word_out)
                out_words.append(word_out)

        return " ".join(out_words)

    def to_kokoro_ipa(self, ipa: str, variant: TupiVariant = "TUPI_CLASSICO") -> str:
        """Normaliza IPA Tupi para sequência NFD 100% contida no vocab de 114 tokens do Kokoro-82M."""
        if variant not in ("TUPI_CLASSICO", "TUPI_REVITALIZADO"):
            raise ValueError(f"Variante Tupi inválida: {variant}")

        text = unicodedata.normalize("NFC", ipa or "").strip()
        if not text:
            return ""

        for delim in ("/", "[", "]", ".", "-"):
            text = text.replace(delim, "")

        for src, dst in _KOKORO_REPLACEMENTS:
            text = text.replace(src, dst)

        if variant == "TUPI_REVITALIZADO":
            text = text.replace("β̃", "b").replace("β", "b")
        else:
            text = text.replace("β̃", "β")

        text = text.replace("g", "ɡ")
        text = unicodedata.normalize("NFD", text)
        text = re.sub(r"[ˈˌ]+(?=\s|$)", "", text)
        text = "".join(ch for ch in text if ch in KOKORO_IPA_VOCAB)
        return re.sub(r"\s+", " ", text).strip()

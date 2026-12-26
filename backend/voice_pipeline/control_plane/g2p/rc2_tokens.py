"""Contrato único de vocabulário (`tokens.txt`), projeção OOV e codificação TTS da RC2.

Convenção padronizada ponta a ponta (Python treino/export ↔ Dart/sherpa-onnx):
- Vocabulário fechado de 37 símbolos idêntico a `06_Releases/RC1_clean/tokens.txt` (IDs `0..36`).
- Espaço entre palavras preservado como `" "` (ID `3`) via `tokenize_ipa(..., keep_word_spaces=True)`.
- Padding/framing: **`bos_eos_nopad`** (`[1] + ids + [2]`, sem `PAD=0` intercalado).
  Justificativa: validado empiricamente em CPU no checkpoint `tupi_rc1_clean_last_ep499.onnx`
  (`Mani'oka`: `0.95–1.00 s` vs fonte `0.90 s` e `eval_manifest.csv` `0.91–1.03 s`; já com `0`
  intercalado subiu para `1.49–1.60 s`). No `sherpa-onnx`, corresponde a `add_blank=false`
  (passando IDs diretos com `BOS=1` e `EOS=2`).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from voice_pipeline.control_plane.g2p.phoneme_inventory import tokenize_ipa

ENCODING_MODE = "bos_eos_nopad"
BOS_TOKEN = "^"
EOS_TOKEN = "$"
PAD_TOKEN = "_"
SPACE_TOKEN = " "

BOS_ID = 1
EOS_ID = 2
PAD_ID = 0
SPACE_ID = 3

# Espelho exato de 06_Releases/RC1_clean/tokens.txt (37 símbolos, IDs 0..36).
RC2_TOKENS: tuple[str, ...] = (
    "_",
    "^",
    "$",
    " ",
    "a",
    "d",
    "e",
    "f",
    "i",
    "j",
    "k",
    "l",
    "m",
    "n",
    "o",
    "p",
    "r̃",
    "s",
    "t",
    "u",
    "v",
    "w",
    "ã",
    "ĩ",
    "ũ",
    "ɡ",
    "ɡʷ",
    "ɨ",
    "ɲ",
    "ɾ",
    "ʃ",
    "ʔ",
    "β",
    "ᵐb",
    "ᵑɡ",
    "ẽ",
    "ⁿd",
)

RC2_TOKEN_TO_ID: dict[str, int] = {sym: idx for idx, sym in enumerate(RC2_TOKENS)}
RC2_VOCAB_SET: frozenset[str] = frozenset(RC2_TOKENS)

# Fonemas genuínos do Tupi (exclui especiais _, ^, $, " " e slots não-Tupi d, f, l, v).
NON_TUPI_SLOTS: frozenset[str] = frozenset({"d", "f", "l", "v"})
TUPI_GENUINE_PHONEMES: frozenset[str] = frozenset(
    sym for sym in RC2_TOKENS if sym not in {PAD_TOKEN, BOS_TOKEN, EOS_TOKEN, SPACE_TOKEN} | NON_TUPI_SLOTS
)

# Fonemas raros priorizados na campanha de active learning da RC2.
RARE_TUPI_PHONEMES: frozenset[str] = frozenset(
    {"ʃ", "w", "ɡʷ", "r̃", "ᵐb", "ᵑɡ", "ⁿd", "ẽ", "ĩ", "ũ", "s", "ɨ"}
)

# Projeção determinística de alofones/grafemas fora de tokens.txt -> tokens fechados.
# Espelhada 1:1 em frontend/tupi_lingo/lib/features/phonology/domain/services/ipa_converter.dart.
OOV_PROJECTION_MAP: dict[str, tuple[str, ...]] = {
    "ɨ̃": ("ɨ",),
    "ɨ̯": ("ɨ",),
    "õ": ("o",),
    "j̃": ("j",),
    "w̃": ("w",),
    "kʷ": ("k", "w"),
    "gʷ": ("ɡʷ",),
    "ɡ": ("ɡ",),
    "g": ("ɡ",),
    "ᵑg": ("ᵑɡ",),
    "ɾ̃": ("r̃",),
    "ɲ̃": ("ɲ",),
    "β̃": ("β",),
    "ʒ": ("j",),
    "z": ("s",),
    "h": (),
    "b": ("β",),
    "r": ("ɾ",),
    "tʃ": ("t", "ʃ"),
    "t͡ʃ": ("t", "ʃ"),
    "t͜ʃ": ("t", "ʃ"),
    "dʒ": ("d", "j"),
    "d͡ʒ": ("d", "j"),
    "d͜ʒ": ("d", "j"),
    "ᵐp": ("m", "p"),
    "ⁿt": ("n", "t"),
    "ᵑk": ("n", "k"),
    "pʷ": ("p", "w"),
}

_GRAPHEME_VOWEL_CHARS: frozenset[str] = frozenset(
    {"a", "e", "i", "o", "u", "á", "é", "í", "ó", "ú", "â", "ê", "ô", "ã", "ẽ", "ĩ", "õ", "ũ"}
)
_FRONT_VOWELS_ORTH: frozenset[str] = frozenset({"e", "i", "é", "í", "ê", "ẽ", "ĩ"})
_STRESS_MAP: dict[str, str] = {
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
_TILDE_MAP: dict[str, str] = {
    "ã": "ã",
    "ẽ": "ẽ",
    "ĩ": "ĩ",
    "õ": "o",  # tokens.txt não possui õ
    "ũ": "ũ",
    "ỹ": "ɨ",  # tokens.txt não possui ɨ̃
    "ŷ": "ɨ",
}
_PUNCT_STRIP_RE = re.compile(r'^[.,!?;:…"\'()\[\]{}«»—–\-/\\]+|[.,!?;:…"\'()\[\]{}«»—–\-/\\]+$')


def project_ipa_tokens_to_vocab(tokens: Iterable[str]) -> list[str]:
    """Projeta uma lista de tokens IPA para o vocabulário fechado de 37 símbolos (`tokens.txt`)."""
    out: list[str] = []
    for raw in tokens:
        t = unicodedata.normalize("NFC", raw)
        if t in RC2_VOCAB_SET:
            # Evita espaços consecutivos ou nas pontas
            if t == SPACE_TOKEN and (not out or out[-1] == SPACE_TOKEN):
                continue
            out.append(t)
        elif t in OOV_PROJECTION_MAP:
            for mapped in OOV_PROJECTION_MAP[t]:
                if mapped in RC2_VOCAB_SET:
                    out.append(mapped)
        # Qualquer outro símbolo não-Tupi (ex.: pontuação residual) é descartado.
    while out and out[-1] == SPACE_TOKEN:
        out.pop()
    return out


def tupi_word_to_tts_tokens(word: str) -> list[str]:
    """Converte uma única palavra ortográfica Tupi (Clássico) em tokens do `tokens.txt`."""
    w = unicodedata.normalize("NFC", word.lower()).replace("’", "'").replace("\u02bc", "'")
    w = w.replace("`", "'").replace("´", "'").replace("-", "")
    w = w.replace("y\u0303", "ỹ").replace("y\u0301", "ý").replace("y\u0302", "ŷ")
    w = w.replace("i\u0302", "î").replace("u\u0302", "û")
    w = _PUNCT_STRIP_RE.sub("", w)
    if not w:
        return []

    raw_units: list[str] = []
    n = len(w)
    i = 0
    while i < n:
        ch = w[i]
        if not (ch.isalpha() or ch == "'"):
            i += 1
            continue
        if ch == "'":
            raw_units.append("ʔ")
            i += 1
            continue

        # Labiovelares e dígrafos em ordem longest-match (espelhando fst_compiler.py + Dart).
        if w.startswith("ngu", i) and i + 3 < n and (w[i + 3] in _GRAPHEME_VOWEL_CHARS or w[i + 3] in ("y", "ŷ", "ỹ")):
            raw_units.extend(["ᵑɡ", "w"])
            i += 3
            continue
        if w.startswith("ngû", i):
            raw_units.extend(["ᵑɡ", "w"])
            i += 3
            continue
        if w.startswith(("qû", "kû", "kw"), i) and i + 2 < n and (w[i + 2] in _GRAPHEME_VOWEL_CHARS or w[i + 2] in ("y", "ŷ", "ỹ")):
            raw_units.extend(["k", "w"])
            i += 2
            continue
        if w.startswith("qu", i) and i + 2 < n:
            nxt = w[i + 2]
            if nxt in _FRONT_VOWELS_ORTH:
                raw_units.append("k")
                i += 2
                continue
            if nxt in _GRAPHEME_VOWEL_CHARS or nxt in ("y", "ŷ", "ỹ"):
                raw_units.extend(["k", "w"])
                i += 2
                continue
        if w.startswith("ku", i) and i + 2 < n:
            nxt = w[i + 2]
            if nxt in _GRAPHEME_VOWEL_CHARS or nxt in ("y", "ŷ", "ỹ"):
                raw_units.extend(["k", "w"])
                i += 2
                continue
        if w.startswith(("gû", "gw"), i) and i + 2 < n and (w[i + 2] in _GRAPHEME_VOWEL_CHARS or w[i + 2] in ("y", "ŷ", "ỹ")):
            raw_units.append("ɡʷ")
            i += 2
            continue
        if w.startswith("gu", i) and i + 2 < n:
            nxt = w[i + 2]
            if nxt in ("a", "á", "â", "ã", "o", "ó", "ô", "õ", "y", "ý", "ŷ", "ỹ"):
                raw_units.append("ɡʷ")
                i += 2
                continue
            if nxt in _FRONT_VOWELS_ORTH:
                raw_units.append("ɡ")
                i += 2
                continue
        if w.startswith("mb", i):
            raw_units.append("ᵐb")
            i += 2
            continue
        if w.startswith("nd", i):
            raw_units.append("ⁿd")
            i += 2
            continue
        if w.startswith("ng", i):
            raw_units.append("ᵑɡ")
            i += 2
            continue
        if w.startswith("nh", i):
            raw_units.append("ɲ")
            i += 2
            continue
        if w.startswith("ch", i):
            raw_units.append("ʃ")
            i += 2
            continue
        if w.startswith("ss", i):
            raw_units.append("s")
            i += 2
            continue
        if w.startswith("rr", i):
            raw_units.append("ɾ")
            i += 2
            continue

        if ch in ("ŷ", "ỹ", "ý"):
            raw_units.append("ɨ")
            i += 1
            continue
        if ch == "y":
            prev_ch = w[i - 1] if i > 0 else ""
            next_ch = w[i + 1] if i + 1 < n else ""
            if next_ch in _GRAPHEME_VOWEL_CHARS or prev_ch in _GRAPHEME_VOWEL_CHARS and not (i >= 2 and w[i - 2 : i] in ("gu", "qu")):
                raw_units.append("j")
            else:
                raw_units.append("ɨ")
            i += 1
            continue
        if ch in ("î", "j"):
            raw_units.append("j")
            i += 1
            continue
        if ch in ("û", "w"):
            raw_units.append("w")
            i += 1
            continue
        if ch in _STRESS_MAP:
            raw_units.append(_STRESS_MAP[ch])
            i += 1
            continue
        if ch in _TILDE_MAP:
            raw_units.append(_TILDE_MAP[ch])
            i += 1
            continue
        if ch == "b":
            raw_units.append("β")
        elif ch == "ñ":
            raw_units.append("ɲ")
        elif ch == "x":
            raw_units.append("ʃ")
        elif ch == "ç":
            raw_units.append("s")
        elif ch == "c":
            next_ch = w[i + 1] if i + 1 < n else ""
            raw_units.append("s" if next_ch in _FRONT_VOWELS_ORTH else "k")
        elif ch == "g":
            raw_units.append("ɡ")
        elif ch == "r":
            raw_units.append("ɾ")
        elif ch == "z":
            raw_units.append("s")
        elif ch == "h":
            pass  # h isolado não existe no tokens.txt (já tratado em nh/ch)
        else:
            raw_units.append(ch)
        i += 1

    # Harmonia nasal em ɾ no onset ou após vogal nasal -> r̃ (ex.: Marã'ey, Moatyrã).
    nasal_vowels = {"ã", "ẽ", "ĩ", "ũ"}
    for idx in range(len(raw_units)):
        if raw_units[idx] == "ɾ":
            prev_n = idx > 0 and raw_units[idx - 1] in nasal_vowels
            next_n = idx + 1 < len(raw_units) and raw_units[idx + 1] in nasal_vowels
            if prev_n or next_n:
                raw_units[idx] = "r̃"

    return project_ipa_tokens_to_vocab(raw_units)


def tupi_text_to_tts_tokens(text: str) -> list[str]:
    """Converte uma frase ortográfica Tupi em tokens de `tokens.txt` com `" "` entre palavras."""
    if not text or not text.strip():
        return []
    normalized = unicodedata.normalize("NFC", text).strip()
    words = [w for w in re.split(r"\s+", normalized) if w]
    word_token_lists = [tupi_word_to_tts_tokens(w) for w in words]
    word_token_lists = [wt for wt in word_token_lists if wt]
    out: list[str] = []
    for idx, wt in enumerate(word_token_lists):
        if idx > 0:
            out.append(SPACE_TOKEN)
        out.extend(wt)
    return out


def ipa_to_tts_tokens(ipa_str: str) -> list[str]:
    """Tokeniza IPA preservando `" "` e projeta no vocabulário fechado de 37 símbolos."""
    toks = tokenize_ipa(ipa_str, keep_word_spaces=True)
    return project_ipa_tokens_to_vocab(toks)


def tokens_to_ids(tokens: Iterable[str], *, add_bos_eos: bool = True) -> list[int]:
    """Codifica tokens para IDs seguindo o contrato único **`bos_eos_nopad`** (`[1] + ids + [2]`)."""
    ids: list[int] = []
    for tok in tokens:
        if tok not in RC2_TOKEN_TO_ID:
            raise KeyError(f"Token OOV fora de tokens.txt: {tok!r}")
        ids.append(RC2_TOKEN_TO_ID[tok])
    if add_bos_eos:
        return [BOS_ID, *ids, EOS_ID]
    return ids


def ids_to_tokens(ids: Iterable[int], *, strip_bos_eos: bool = True) -> list[str]:
    """Decodifica IDs de volta para símbolos (inverso exato de `tokens_to_ids`)."""
    out: list[str] = []
    for idx in ids:
        if idx < 0 or idx >= len(RC2_TOKENS):
            raise IndexError(f"ID fora do intervalo 0..{len(RC2_TOKENS) - 1}: {idx}")
        if strip_bos_eos and idx in (BOS_ID, EOS_ID):
            continue
        out.append(RC2_TOKENS[idx])
    return out

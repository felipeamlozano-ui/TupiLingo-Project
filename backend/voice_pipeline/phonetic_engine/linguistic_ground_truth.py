"""Ground Truth Filológico para Tupi Antigo (Tupinambá, séc. XVI–XVII).

Base bibliográfica estrita:
- Eduardo de Almeida Navarro (2013), *Dicionário de Tupi Antigo*.
- José de Anchieta (1595), *Arte de Gramática da Língua Mais Usada na Costa do Brasil*.
- Antônio Lemos Barbosa (1956), *Curso de Tupi Antigo*.
- Aryon Dall'Igna Rodrigues (1958), *Phonologie der Tupinambá-Sprache*.

Não mistura Tupi Antigo com Nheengatu, Guaraní Paraguaio ou Português Brasileiro.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import unicodedata
from typing import Any

from pydantic import BaseModel, Field

from voice_pipeline.control_plane.g2p.fst_compiler import TupiG2PCompiler
from voice_pipeline.control_plane.g2p.phoneme_inventory import (
    ALL_PHONEME_SPECS,
    CLASSICAL_TUPI_INVENTORY,
    TUPI_EXCLUSIVE_PHONEMES,
    PhonemeSpec,
    tokenize_ipa,
)

_VOWEL_PHONEMES: frozenset[str] = frozenset(
    {"a", "e", "i", "o", "u", "ɨ", "ã", "ẽ", "ĩ", "õ", "ũ", "ɨ̃"}
)
_NASAL_VOWELS: frozenset[str] = frozenset({"ã", "ẽ", "ĩ", "õ", "ũ", "ɨ̃"})
_PRENASALIZED_STOPS: frozenset[str] = frozenset({"ᵐb", "ⁿd", "ᵑɡ", "ᵑg"})

_DEFAULT_NAVARRO_PATH = (
    Path(__file__).resolve().parents[2] / "pedagogico" / "filologia" / "candidatos_navarro.json"
)

_VOWEL_ARTICULATION_META: dict[str, dict[str, Any]] = {
    "a": {"altura": "aberta", "anterioridade": "central", "arredondamento": False},
    "e": {"altura": "media", "anterioridade": "anterior", "arredondamento": False},
    "i": {"altura": "fechada", "anterioridade": "anterior", "arredondamento": False},
    "o": {"altura": "media", "anterioridade": "posterior", "arredondamento": True},
    "u": {"altura": "fechada", "anterioridade": "posterior", "arredondamento": True},
    "ɨ": {"altura": "fechada", "anterioridade": "central", "arredondamento": False},
    "ã": {"altura": "aberta", "anterioridade": "central", "arredondamento": False},
    "ẽ": {"altura": "media", "anterioridade": "anterior", "arredondamento": False},
    "ĩ": {"altura": "fechada", "anterioridade": "anterior", "arredondamento": False},
    "õ": {"altura": "media", "anterioridade": "posterior", "arredondamento": True},
    "ũ": {"altura": "fechada", "anterioridade": "posterior", "arredondamento": True},
    "ɨ̃": {"altura": "fechada", "anterioridade": "central", "arredondamento": False},
}

_ALLOPHONE_RULES: dict[str, list[str]] = {
    "β": ["[β] (fricativa bilabial intervocálica, Anchieta 1595)", "[b] (oclusiva após pausa)", "[βʷ] (antes de /o, u/)"],
    "s": ["[s̪] (sibilante dental-laminal histórica)", "[s] (alveolar surda)"],
    "ʃ": ["[ʃ] (fricativa pós-alveolar surda)", "[tʃ] (africada em variação inicial rara, Anchieta 1595)"],
    "ɾ": ["[ɾ] (tepe alveolar oral)", "[r̃] (tepe nasalizado em sílaba nasal)"],
    "r̃": ["[r̃] (tepe alveolar nasalizado por harmonia tautosilábica, Rodrigues 1958)"],
    "j": ["[j] (aproximante palatal oral)", "[ʝ] (fricativa palatal leve em ataque forte)", "[j̃] (em contexto nasal)"],
    "j̃": ["[j̃] (aproximante palatal nasalizada por harmonia regressiva)"],
    "w": ["[w] (aproximante labiovelar oral)", "[w̃] (em contexto nasal)"],
    "w̃": ["[w̃] (aproximante labiovelar nasalizada por harmonia regressiva)"],
    "ᵐb": ["[ᵐb] (oclusiva bilabial pré-nasalizada)", "[m] (assimilação plena em contexto nasal)"],
    "ⁿd": ["[ⁿd] (oclusiva alveolar pré-nasalizada)", "[n] (assimilação plena em contexto nasal)"],
    "ᵑɡ": ["[ᵑɡ] (oclusiva velar pré-nasalizada)", "[ŋ] (assimilação plena em contexto nasal)"],
    "ʔ": ["[ʔ] (oclusão glotal surda intervocálica/hiato, Rodrigues 1958)"],
    "ɨ": ["[ɨ] (vogal central fechada não-arredondada, Anchieta 1595 / Navarro 2013)"],
    "ɨ̃": ["[ɨ̃] (vogal central fechada nasal)"],
}


class TupiLexicalRecord(BaseModel):
    """Registro lexical e fonológico completo de Tupi Antigo (séc. XVI–XVII)."""

    id: str
    grafia_original: str
    significado: str
    segmentacao_silabica: list[str]
    fonemas: list[str]
    transcricao_ipa: str
    alofones_documentados: list[str]
    nasalizacao: dict[str, Any]
    qualidade_vocalica: list[dict[str, Any]]
    caracteristicas_consonantais: list[dict[str, Any]]
    estrutura_silabica: list[str]
    acentuacao_prosodia: dict[str, Any]
    variante_convencao: str = "TUPI_ANTIGO_CLASSICO"
    fonte_bibliografica: str
    nivel_confianca: float = Field(ge=0.0, le=1.0)
    interpretacoes_alternativas: list[dict[str, str]] = Field(default_factory=list)
    needs_human_review: bool = False


def _normalize_id_slug(text: str) -> str:
    nfd = unicodedata.normalize("NFD", text.lower())
    ascii_only = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_only).strip("_")
    return slug or "lex"


def _normalize_lookup_key(text: str) -> str:
    return unicodedata.normalize("NFC", (text or "").strip().lower())


def _split_ipa_syllables(ipa_word: str) -> list[list[str]]:
    """Segmenta uma palavra IPA em sílabas fonológicas respeitando ataques e hiatos."""
    tokens = tokenize_ipa(ipa_word)
    if not tokens:
        return []
    vowel_indices = [i for i, tok in enumerate(tokens) if tok in _VOWEL_PHONEMES]
    if not vowel_indices:
        return [tokens]

    syllables: list[list[str]] = []
    cursor = 0
    for v_pos, v_idx in enumerate(vowel_indices):
        onset_start = v_idx - 1 if (v_idx > cursor and tokens[v_idx - 1] not in _VOWEL_PHONEMES) else v_idx
        if onset_start > cursor and syllables:
            syllables[-1].extend(tokens[cursor:onset_start])
            cursor = onset_start
        coda_end = len(tokens) if (v_pos + 1 == len(vowel_indices)) else v_idx + 1
        syllables.append(tokens[cursor:coda_end])
        cursor = coda_end
    return syllables


def _syllable_cv_pattern(syl_tokens: list[str]) -> str:
    pattern: list[str] = []
    for tok in syl_tokens:
        if tok in _VOWEL_PHONEMES:
            pattern.append("V")
        elif tok == "ʔ":
            pattern.append("ʔ")
        else:
            pattern.append("C")
    return "".join(pattern)


def _split_orthographic_syllables(grafia: str, ipa_syllables: list[list[str]]) -> list[str]:
    """Alinha a grafia original ao número de sílabas fonológicas de forma determinística."""
    words = [w for w in re.split(r"\s+", unicodedata.normalize("NFC", grafia.strip())) if w]
    if not words:
        return []
    if len(words) > 1:
        # Para locuções (ex.: "xé sy"), segmenta palavra por palavra.
        compiler = TupiG2PCompiler()
        out: list[str] = []
        for w in words:
            w_ipa = compiler.grapheme_to_ipa(w, "TUPI_CLASSICO")
            out.extend(_split_orthographic_syllables(w, _split_ipa_syllables(w_ipa)))
        return out

    w = words[0]
    if "'" in w:
        parts: list[str] = []
        raw_parts = w.split("'")
        for idx, p in enumerate(raw_parts):
            prefix = "'" if idx > 0 else ""
            if p:
                sub_ipa = _split_ipa_syllables(TupiG2PCompiler().grapheme_to_ipa(p, "TUPI_CLASSICO"))
                sub_syls = _split_orthographic_syllables(p, sub_ipa) if len(sub_ipa) > 1 else [p]
                if sub_syls:
                    sub_syls[0] = prefix + sub_syls[0]
                parts.extend(sub_syls)
            elif prefix:
                parts.append(prefix)
        return parts

    target_count = max(1, len(ipa_syllables))
    if target_count == 1:
        return [w]

    # Segmentação ortográfica baseada em núcleos vocálicos Tupi
    vowels = set("aeiouyáéíóúýâêôãẽĩõũỹ")
    digraph_onsets = ("nh", "mb", "nd", "ng", "qu", "gu", "ku")
    syls: list[str] = []
    n = len(w)
    i = 0
    current: list[str] = []

    def _is_syllabic_vowel(idx: int) -> bool:
        ch_low = w[idx].lower()
        if ch_low == "y" and idx + 1 < n and w[idx + 1].lower() in vowels:
            return False  # y prevocálico atua como semivogal/ataque /j/
        return ch_low in vowels

    def _has_syllabic_vowel(buf: list[str]) -> bool:
        return any(
            (c.lower() in vowels and not (c.lower() == "y" and idx_c + 1 < len(buf) and buf[idx_c + 1].lower() in vowels))
            for idx_c, c in enumerate(buf)
        )

    while i < n:
        ch = w[i]
        # Verifica dígrafo consonantal como ataque
        if i + 1 < n and w[i : i + 2].lower() in digraph_onsets and current and _has_syllabic_vowel(current):
            syls.append("".join(current))
            current = [w[i : i + 2]]
            i += 2
            continue

        if _is_syllabic_vowel(i):
            # Se já temos uma vogal no núcleo atual, pode ser ditongo/kua/hiato
            if _has_syllabic_vowel(current):
                prev_low = current[-1].lower()
                # Ditongos ou sequências labiovelares (kua, gua, eie)
                if prev_low in ("u", "ú") and len(current) >= 2 and current[-2].lower() in ("k", "q", "g"):
                    current.append(ch)
                    i += 1
                    continue
                if ch.lower() in ("i", "u") and prev_low in ("a", "e", "o", "á", "é", "ó") and len(syls) + 1 >= target_count:
                    current.append(ch)
                    i += 1
                    continue
                syls.append("".join(current))
                current = [ch]
                i += 1
                continue
            current.append(ch)
            i += 1
            continue

        # Consoante simples antes de vogal inicia nova sílaba se a anterior já tem núcleo
        has_vowel_cur = any(
            (c.lower() in vowels and not (c.lower() == "y" and idx_c + 1 < len(current) and current[idx_c + 1].lower() in vowels))
            for idx_c, c in enumerate(current)
        )
        if has_vowel_cur and i + 1 < n and _is_syllabic_vowel(i + 1):
            syls.append("".join(current))
            current = [ch]
            i += 1
            continue

        current.append(ch)
        i += 1

    if current:
        if not any(c.lower() in vowels for c in current) and syls:
            syls[-1] += "".join(current)
        else:
            syls.append("".join(current))

    return syls if syls else [w]


class TupiGroundTruthRegistry:
    """Registro filológico de verdade de referência para Tupi Antigo (séc. XVI–XVII)."""

    def __init__(self, navarro_path: Path | None = None) -> None:
        self._compiler = TupiG2PCompiler()
        self._navarro_path = navarro_path or _DEFAULT_NAVARRO_PATH
        self._calibration_cache: list[TupiLexicalRecord] | None = None
        self._benchmark_cache: list[TupiLexicalRecord] | None = None

    def analyze_word(
        self,
        grafia: str,
        significado: str = "",
        fonte: str = "Navarro (2013) / Rodrigues (1958)",
        *,
        record_id: str | None = None,
        variante_convencao: str = "TUPI_ANTIGO_CLASSICO",
    ) -> TupiLexicalRecord:
        """Analisa deterministicamente uma palavra em Tupi Antigo e constrói todos os campos."""
        norm_grafia = unicodedata.normalize("NFC", (grafia or "").strip())
        if not norm_grafia:
            raise ValueError("Grafia vazia não pode ser analisada.")

        ipa_canonica = self._compiler.grapheme_to_ipa(norm_grafia, "TUPI_CLASSICO")
        fonemas = tokenize_ipa(ipa_canonica)

        words = [w for w in re.split(r"\s+", norm_grafia) if w]
        ipa_words = [w for w in ipa_canonica.strip("/").split() if w]

        ipa_syllables: list[list[str]] = []
        stressed_syllable_index = 0
        syl_offset = 0
        for w_ipa in ipa_words:
            w_syls = _split_ipa_syllables(w_ipa)
            # Detecta sílaba tônica pela marca ˈ na palavra IPA
            parts_by_stress = w_ipa.split("ˈ")
            if len(parts_by_stress) > 1:
                pre_tokens = tokenize_ipa(parts_by_stress[0])
                pre_vowels = sum(1 for t in pre_tokens if t in _VOWEL_PHONEMES)
                stressed_syllable_index = syl_offset + min(pre_vowels, max(0, len(w_syls) - 1))
            else:
                stressed_syllable_index = syl_offset + max(0, len(w_syls) - 1)
            ipa_syllables.extend(w_syls)
            syl_offset += len(w_syls)

        segmentacao_silabica = _split_orthographic_syllables(norm_grafia, ipa_syllables)
        estrutura_silabica = [_syllable_cv_pattern(s) for s in ipa_syllables]

        # Alofones documentados e análise segmentar
        alofones_set: list[str] = []
        qualidade_vocalica: list[dict[str, Any]] = []
        caracteristicas_consonantais: list[dict[str, Any]] = []

        for tok in fonemas:
            for alo in _ALLOPHONE_RULES.get(tok, ()):
                if alo not in alofones_set:
                    alofones_set.append(alo)

            spec: PhonemeSpec | None = CLASSICAL_TUPI_INVENTORY.get(tok) or ALL_PHONEME_SPECS.get(tok)
            if tok in _VOWEL_PHONEMES:
                meta = _VOWEL_ARTICULATION_META.get(
                    tok, {"altura": "media", "anterioridade": "central", "arredondamento": False}
                )
                qualidade_vocalica.append(
                    {
                        "fonema": tok,
                        "altura": meta["altura"],
                        "anterioridade": meta["anterioridade"],
                        "arredondamento": meta["arredondamento"],
                        "nasal": tok in _NASAL_VOWELS,
                        "f1_hz": spec.f1_hz if spec else 450.0,
                        "f2_hz": spec.f2_hz if spec else 1450.0,
                        "f3_hz": spec.f3_hz if spec else 2400.0,
                        "duracao_ms": spec.duration_ms if spec else 92.0,
                        "exclusivo_tupi": tok in TUPI_EXCLUSIVE_PHONEMES,
                    }
                )
            else:
                art_parts = (spec.articulation if spec else "unspecified consonant").split()
                poa = art_parts[1] if len(art_parts) >= 2 else "unspecified"
                moa = spec.category if spec else "consonant"
                caracteristicas_consonantais.append(
                    {
                        "fonema": tok,
                        "modo_articulacao": moa,
                        "ponto_articulacao": poa,
                        "vozeado": spec.voiced if spec else False,
                        "nasal": spec.nasal if spec else False,
                        "exclusivo_tupi": tok in TUPI_EXCLUSIVE_PHONEMES,
                        "alofones": _ALLOPHONE_RULES.get(tok, [f"[{tok}]"]),
                        "duracao_ms": spec.duration_ms if spec else 82.0,
                    }
                )

        # Nasalização e harmonia nasal (Rodrigues 1958)
        vogais_nasais = [f for f in fonemas if f in _NASAL_VOWELS]
        consoantes_nasais = [f for f in fonemas if f in {"m", "n", "ɲ", "ŋ", "j̃", "w̃", "r̃"}]
        consoantes_prenasalizadas = [f for f in fonemas if f in _PRENASALIZED_STOPS]
        harmonia_ativa = any(f in {"j̃", "w̃", "r̃"} for f in fonemas) or (
            bool(vogais_nasais) and bool(consoantes_nasais or consoantes_prenasalizadas)
        )
        nasalizacao: dict[str, Any] = {
            "tem_nasalidade": bool(vogais_nasais or consoantes_nasais or consoantes_prenasalizadas),
            "vogais_nasais": vogais_nasais,
            "consoantes_nasais": consoantes_nasais,
            "consoantes_prenasalizadas": consoantes_prenasalizadas,
            "harmonia_nasal_ativa": harmonia_ativa,
            "escopo_harmonia": "regressiva_tautosilabica" if harmonia_ativa else "nenhum",
        }

        # Prosódia e acentuação
        total_silabas = max(1, len(ipa_syllables))
        has_explicit_accent = any(ch in norm_grafia.lower() for ch in ("á", "é", "í", "ó", "ú", "ý", "â", "ê", "ô"))
        if len(words) > 1:
            padrao = "locucao"
        elif total_silabas == 1:
            padrao = "monossilabo_tonico"
        elif stressed_syllable_index == total_silabas - 1:
            padrao = "oxitona"
        else:
            padrao = "paroxitona"

        acentuacao_prosodia: dict[str, Any] = {
            "padrao": padrao,
            "indice_silaba_tonica": stressed_syllable_index,
            "total_silabas": total_silabas,
            "acento_grafico": has_explicit_accent,
            "contorno_f0": "ascendente_final" if padrao in ("oxitona", "monossilabo_tonico") else "pico_penultimo_queda_final",
        }

        # Interpretações alternativas e revisão humana quando há ambiguidade filológica real
        interpretacoes: list[dict[str, str]] = []
        needs_review = False
        low_grafia = norm_grafia.lower()

        if "β" in fonemas:
            interpretacoes.append(
                {
                    "fenomeno": "realizacao_bilabial_b",
                    "primaria": "[β] (fricativa bilabial sonora, Tupinambá clássico)",
                    "alternativa": "[b] (oclusiva bilabial em posição inicial absoluta ou pós-pausa)",
                    "referencia": "Anchieta (1595); Rodrigues (1958, §2.2); Barbosa (1956)",
                }
            )
            if low_grafia.startswith("b"):
                needs_review = True

        if "ç" in low_grafia:
            interpretacoes.append(
                {
                    "fenomeno": "sibilante_historica_cedilha",
                    "primaria": "[s̪] (sibilante dental-laminal surda)",
                    "alternativa": "[s] (fricativa alveolar surda)",
                    "referencia": "Anchieta (1595, cap. I); Rodrigues (1958)",
                }
            )

        if "x" in low_grafia:
            interpretacoes.append(
                {
                    "fenomeno": "fricativa_palatal_x",
                    "primaria": "[ʃ] (fricativa pós-alveolar surda)",
                    "alternativa": "[tʃ] (realização africada documentada em registros quinhentistas)",
                    "referencia": "Anchieta (1595); Navarro (2013)",
                }
            )

        if re.search(r"y[aeiouáéíóú]", low_grafia):
            interpretacoes.append(
                {
                    "fenomeno": "estatuto_y_prevocalico",
                    "primaria": "/j/ (semivogal palatal em ataque silábico, ex. yasy -> /jaˈsɨ/)",
                    "alternativa": "/ɨ/ + /V/ em hiato se grafia histórica não usar î",
                    "referencia": "Navarro (2013, Introdução); Barbosa (1956)",
                }
            )
            needs_review = True

        if re.search(r"(aa|ee|ii|oo|uu)", low_grafia) and "'" not in low_grafia:
            interpretacoes.append(
                {
                    "fenomeno": "hiato_vogal_dupla_sem_apostrofo",
                    "primaria": "hiato silábico V.V sem oclusiva glotal explícita",
                    "alternativa": "presença de [ʔ] glotal não grafado na fonte colonial (VʔV)",
                    "referencia": "Rodrigues (1958); Navarro (2013)",
                }
            )
            needs_review = True

        confianca = 0.94 if not needs_review else 0.84
        if not interpretacoes:
            confianca = 0.97

        return TupiLexicalRecord(
            id=record_id or f"GT-{_normalize_id_slug(norm_grafia)}",
            grafia_original=norm_grafia,
            significado=significado or "verbete Tupi Antigo",
            segmentacao_silabica=segmentacao_silabica,
            fonemas=fonemas,
            transcricao_ipa=ipa_canonica,
            alofones_documentados=alofones_set,
            nasalizacao=nasalizacao,
            qualidade_vocalica=qualidade_vocalica,
            caracteristicas_consonantais=caracteristicas_consonantais,
            estrutura_silabica=estrutura_silabica,
            acentuacao_prosodia=acentuacao_prosodia,
            variante_convencao=variante_convencao,
            fonte_bibliografica=fonte,
            nivel_confianca=confianca,
            interpretacoes_alternativas=interpretacoes,
            needs_human_review=needs_review,
        )

    def get_calibration_set(self) -> list[TupiLexicalRecord]:
        """Retorna conjunto de calibração (~20 itens), estritamente disjunto do benchmark."""
        if self._calibration_cache is not None:
            return list(self._calibration_cache)

        calibration_entries: list[tuple[str, str, str]] = [
            ("abati", "milho", "Navarro (2013); Anchieta (1595)"),
            ("yby", "terra, chão, solo", "Navarro (2013); Rodrigues (1958)"),
            ("oka", "casa, moradia", "Navarro (2013); Barbosa (1956)"),
            ("abá", "homem, pessoa, índio", "Navarro (2013)"),
            ("mba'e", "coisa, algo", "Navarro (2013); Rodrigues (1958)"),
            ("ndé", "tu, você (pronome)", "Anchieta (1595); Navarro (2013)"),
            ("ygara", "canoa", "Navarro (2013)"),
            ("nhandé", "nós (inclusivo)", "Anchieta (1595); Navarro (2013)"),
            ("poty", "flor", "Navarro (2013)"),
            ("pirá", "peixe", "Navarro (2013)"),
            ("itá", "pedra, rocha", "Navarro (2013)"),
            ("paraná", "rio grande, mar", "Navarro (2013); Barbosa (1956)"),
            ("ybytu", "vento, ar", "Navarro (2013)"),
            ("kunhã", "mulher", "Navarro (2013); Rodrigues (1958)"),
            ("tata", "fogo", "Navarro (2013)"),
            ("sy", "mãe", "Navarro (2013)"),
            ("tuba", "pai (forma absoluta)", "Anchieta (1595); Navarro (2013)"),
            ("akanga", "cabeça", "Navarro (2013); Rodrigues (1958)"),
            ("pindó", "palmeira", "Navarro (2013)"),
            ("a'e", "ele, ela, aquele", "Anchieta (1595); Navarro (2013)"),
        ]

        records = [
            self.analyze_word(grafia, sig, fonte, record_id=f"CAL-{idx:02d}-{_normalize_id_slug(grafia)}")
            for idx, (grafia, sig, fonte) in enumerate(calibration_entries, start=1)
        ]
        self._calibration_cache = records
        return list(records)

    def get_benchmark_set(self, n: int = 40) -> list[TupiLexicalRecord]:
        """Retorna conjunto held-out de benchmark (40+ itens), nunca sobreposto à calibração."""
        if self._benchmark_cache is None:
            calibration_keys = {
                _normalize_lookup_key(rec.grafia_original) for rec in self.get_calibration_set()
            }
            curated_heldout: list[tuple[str, str, str]] = [
                # /ɨ/, /ɨ̃/, /ʔ/, hiatos e encontros vocálicos
                ("ka'a", "mato, floresta, folha", "Navarro (2013); Rodrigues (1958)"),
                ("so'o", "carne, animal de caça", "Navarro (2013)"),
                ("koo", "roça, plantação", "Navarro (2013); Barbosa (1956)"),
                ("pe'a", "abrir, afastar", "Navarro (2013)"),
                ("o'o", "carne (variante contextual)", "Navarro (2013)"),
                ("uí", "farinha de mandioca", "Navarro (2013)"),
                ("yasy", "lua", "Navarro (2013); Anchieta (1595)"),
                ("ypy", "princípio, origem, fundo", "Navarro (2013)"),
                ("ysy", "resina, goma", "Navarro (2013)"),
                ("ỹ", "água (forma nasalizada em compostos)", "Rodrigues (1958)"),
                ("mỹia", "gente, multidão", "Navarro (2013); Rodrigues (1958)"),
                ("pyrã", "vermelho (variante nasal)", "Navarro (2013)"),
                ("ybytyra", "serra, morro, montanha", "Navarro (2013)"),
                ("syry", "escorrer, deslizar", "Navarro (2013)"),
                # Labiovelares /kʷ/, /ɡʷ/
                ("kuarasy", "sol", "Navarro (2013); Barbosa (1956)"),
                ("kuatiá", "desenho, pintura, escrita", "Navarro (2013)"),
                ("kua", "cintura, buraco", "Navarro (2013)"),
                ("guarinĩ", "guerra, guerrear", "Navarro (2013); Anchieta (1595)"),
                ("guará", "guarás (ave vermelha)", "Navarro (2013)"),
                ("guata", "caminhar, andar", "Navarro (2013)"),
                # Fricativa bilabial /β/, palatal /ʃ/, nasal /ɲ/, pré-nasalizadas
                ("eierobiá", "confiar, acreditar, ter fé", "Anchieta (1595); Navarro (2013)"),
                ("xé sy", "minha mãe", "Anchieta (1595); Navarro (2013)"),
                ("xé", "eu, meu", "Anchieta (1595); Navarro (2013)"),
                ("xarã", "espécie de ave / ruidoso", "Navarro (2013)"),
                ("pixuna", "preto, escuro", "Navarro (2013)"),
                ("beraba", "brilhante, reluzente", "Navarro (2013)"),
                ("boîa", "cobra, serpente", "Navarro (2013)"),
                ("ybá", "fruta, fruto", "Navarro (2013)"),
                ("ibirá", "pau, madeira, árvore", "Navarro (2013)"),
                ("nhe'eng", "falar, idioma, voz", "Anchieta (1595); Navarro (2013)"),
                ("nhũ", "campo aberto", "Navarro (2013)"),
                ("anhangá", "espírito errante, entidade", "Anchieta (1595); Navarro (2013)"),
                ("angaturama", "virtude, bondade, alma boa", "Anchieta (1595); Navarro (2013)"),
                ("mboy", "quantos", "Anchieta (1595); Navarro (2013)"),
                ("arandu", "sabedoria, sábio", "Navarro (2013)"),
                ("pindorama", "terra das palmeiras", "Navarro (2013)"),
                # Róticos e harmonia nasal /ɾ/, /r̃/
                ("marã", "como, que, guerra (em compostos)", "Navarro (2013); Rodrigues (1958)"),
                ("marakanã", "espécie de papagaio", "Navarro (2013)"),
                ("porã", "belo, bom (forma reduzida)", "Navarro (2013)"),
                ("kuru", "seixo, cascalho, sarna", "Navarro (2013)"),
                # Paroxítonas, oxítonas e empréstimos internos complexos
                ("tapyîa", "bárbaro, não-tupi, choça", "Navarro (2013)"),
                ("îakaré", "jacaré", "Navarro (2013)"),
                ("urubu", "urubu", "Navarro (2013)"),
                ("irũ", "companheiro, amigo", "Navarro (2013)"),
            ]

            records: list[TupiLexicalRecord] = []
            seen_keys = set(calibration_keys)

            for idx, (grafia, sig, fonte) in enumerate(curated_heldout, start=1):
                key = _normalize_lookup_key(grafia)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                records.append(
                    self.analyze_word(
                        grafia,
                        sig,
                        fonte,
                        record_id=f"BMK-{idx:02d}-{_normalize_id_slug(grafia)}",
                    )
                )

            # Complementa com candidatos validados de candidatos_navarro.json sem sobrepor calibração
            if self._navarro_path.exists():
                try:
                    raw_data = json.loads(self._navarro_path.read_text(encoding="utf-8"))
                    for cand in raw_data.get("candidates", []):
                        if cand.get("status_publicacao") != "validado":
                            continue
                        lema = unicodedata.normalize("NFC", (cand.get("lema_original") or "").strip())
                        key = _normalize_lookup_key(lema)
                        if not lema or key in seen_keys:
                            continue
                        seen_keys.add(key)
                        sig = (cand.get("significado_extraido") or "verbete Navarro").strip()
                        fonte_obj = cand.get("fonte") or {}
                        fonte_str = (
                            f"{fonte_obj.get('autor', 'Navarro')} ({fonte_obj.get('ano', 2013)})"
                        )
                        records.append(
                            self.analyze_word(
                                lema,
                                sig,
                                fonte_str,
                                record_id=cand.get("id") or f"NAV-{_normalize_id_slug(lema)}",
                            )
                        )
                except (OSError, json.JSONDecodeError):
                    pass

            self._benchmark_cache = records

        if n <= 0:
            return []
        return list(self._benchmark_cache[:n])

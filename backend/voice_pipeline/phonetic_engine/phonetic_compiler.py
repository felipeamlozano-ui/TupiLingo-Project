"""Compilador Fonético e Representação Intermediária (IR) para Tupi Antigo.

Transforma um `TupiLexicalRecord` validado em um `PhoneticIR` completo com:
- Segmentos articulatórios e acústicos (F1/F2/F3, duração, VOT, oclusão glotal, murmúrio nasal)
- Contorno prosódico explícito
- Ponte ortográfica Guarani (`mms-tts-grn`) sem perda de diacríticos nem colapso de hiatos
- Sequência IPA compatível com eSpeak/phonemizer preservando `/ɨ/` e `/ʔ/`
- Rastreabilidade completa (`trace: list[TransformStep]`)
"""

from __future__ import annotations

import re
import unicodedata

from pydantic import BaseModel, Field

from voice_pipeline.control_plane.g2p.phoneme_inventory import (
    ALL_PHONEME_SPECS,
    CLASSICAL_TUPI_INVENTORY,
    MMS_GRN_VOCAB,
    TUPI_EXCLUSIVE_PHONEMES,
    PhonemeSpec,
)
from voice_pipeline.phonetic_engine.linguistic_ground_truth import (
    TupiLexicalRecord,
    _split_ipa_syllables,
)

_VOWEL_PHONEMES: frozenset[str] = frozenset(
    {"a", "e", "i", "o", "u", "ɨ", "ã", "ẽ", "ĩ", "õ", "ũ", "ɨ̃"}
)
_PRESERVED_DIACRITICS: frozenset[str] = frozenset(
    {"ã", "ẽ", "ĩ", "õ", "ũ", "ỹ", "ý", "á", "é", "í", "ó", "ú", "'"}
)
_GUARANI_STRESS_MAP: dict[str, str] = {
    "â": "á",
    "ê": "é",
    "ô": "ó",
    "à": "a",
    "ü": "u",
}
_IPA_TO_GUARANI_TOKEN: dict[str, str] = {
    "a": "a",
    "e": "e",
    "i": "i",
    "o": "o",
    "u": "u",
    "ɨ": "y",
    "ã": "ã",
    "ẽ": "ẽ",
    "ĩ": "ĩ",
    "õ": "õ",
    "ũ": "ũ",
    "ɨ̃": "ỹ",
    "j": "j",
    "j̃": "j",
    "w": "u",
    "w̃": "ũ",
    "p": "p",
    "t": "t",
    "k": "k",
    "ʔ": "'",
    "kʷ": "ku",
    "ɡ": "g",
    "g": "g",
    "ɡʷ": "gu",
    "gʷ": "gu",
    "ᵐb": "mb",
    "ⁿd": "nd",
    "ᵑɡ": "ng",
    "ᵑg": "ng",
    "m": "m",
    "n": "n",
    "ɲ": "ñ",
    "ŋ": "ng",
    "β": "v",
    "b": "b",
    "s": "s",
    "ʃ": "ch",
    "h": "h",
    "ɾ": "r",
    "r̃": "r",
}
_VOT_BY_CATEGORY: dict[tuple[str, bool], float] = {
    ("plosive", False): 22.0,
    ("plosive", True): -45.0,
    ("labialized_plosive", False): 28.0,
    ("labialized_plosive", True): -40.0,
    ("prenasalized_stop", True): -35.0,
    ("glottal_stop", False): 0.0,
}


class TransformStep(BaseModel):
    """Passo auditável de transformação no compilador fonético."""

    step_index: int
    stage: str
    rule_name: str
    input_repr: str
    output_repr: str
    rationale: str


class IRSegment(BaseModel):
    """Segmento fonético-acústico compilado na Representação Intermediária."""

    ipa_symbol: str
    phoneme_class: str
    poa: str
    moa: str
    voiced: bool
    nasal: bool
    is_tupi_exclusive: bool
    target_f1_hz: float
    target_f2_hz: float
    target_f3_hz: float
    target_duration_ms: float
    target_vot_ms: float
    glottal_closure_ms: float
    nasal_murmur_ms: float
    syllable_index: int
    is_stressed: bool
    guarani_bridge_token: str
    espeak_ipa_token: str


class IRProsodyContour(BaseModel):
    """Contorno prosódico e de duração silábica da palavra/locução."""

    stress_pattern: str
    stressed_syllable_index: int
    syllable_count: int
    f0_contour_hz: list[float]
    duration_scale_per_syllable: list[float]
    total_duration_ms: float


class PhoneticIR(BaseModel):
    """Representação Intermediária Fonética completa pronta para síntese/auditoria."""

    record_id: str
    grafia_original: str
    ipa_canonica: str
    segments: list[IRSegment]
    prosody: IRProsodyContour
    guarani_bridge_sequence: str
    espeak_ipa_sequence: str
    trace: list[TransformStep] = Field(default_factory=list)
    diacritics_preserved: bool
    ambiguous_segments: list[str] = Field(default_factory=list)


def _extract_poa_moa(spec: PhonemeSpec | None, symbol: str) -> tuple[str, str]:
    if spec is None:
        return ("unspecified", "unknown")
    parts = spec.articulation.split()
    if spec.category in ("vowel", "nasal_vowel"):
        poa = parts[2] if len(parts) >= 3 else "central"
        moa = parts[1] if len(parts) >= 2 else "vowel"
        return (poa, moa)
    poa = parts[1] if len(parts) >= 2 else "unspecified"
    moa = spec.category
    return (poa, moa)


class TupiPhoneticCompiler:
    """Compilador de `TupiLexicalRecord` para `PhoneticIR` sem perda fonológica."""

    def compile(self, record: TupiLexicalRecord) -> PhoneticIR:
        """Compila um registro lexical de Tupi Antigo em `PhoneticIR` rastreável."""
        trace: list[TransformStep] = []
        step_idx = 0

        def add_step(stage: str, rule_name: str, inp: str, out: str, rationale: str) -> None:
            nonlocal step_idx
            step_idx += 1
            trace.append(
                TransformStep(
                    step_index=step_idx,
                    stage=stage,
                    rule_name=rule_name,
                    input_repr=inp,
                    output_repr=out,
                    rationale=rationale,
                )
            )

        norm_grafia = unicodedata.normalize("NFC", record.grafia_original.strip())
        ipa_canonica = unicodedata.normalize("NFC", record.transcricao_ipa.strip())
        add_step(
            "normalization",
            "nfc_canonization",
            record.grafia_original,
            f"{norm_grafia} -> {ipa_canonica}",
            "Normalização NFC preservando diacríticos vocálicos e apóstrofo glotal.",
        )

        # Constrói sílabas IPA alinhadas com acentuação
        ipa_words = [w for w in ipa_canonica.strip("/").split() if w]
        syllables_with_stress: list[tuple[list[str], bool]] = []
        for w_ipa in ipa_words:
            w_syls = _split_ipa_syllables(w_ipa)
            if not w_syls:
                continue
            parts_by_stress = w_ipa.split("ˈ")
            if len(parts_by_stress) > 1:
                pre_syls = _split_ipa_syllables(parts_by_stress[0])
                stressed_local = min(len(pre_syls), len(w_syls) - 1)
            else:
                stressed_local = len(w_syls) - 1
            for local_i, syl in enumerate(w_syls):
                syllables_with_stress.append((syl, local_i == stressed_local))

        if not syllables_with_stress and record.fonemas:
            syllables_with_stress = [(list(record.fonemas), True)]

        # Constrói segmentos IR
        segments: list[IRSegment] = []
        total_duration_ms = 0.0
        for syl_idx, (syl_tokens, is_stressed) in enumerate(syllables_with_stress):
            dur_scale = 1.15 if is_stressed else 0.96
            for tok in syl_tokens:
                spec = CLASSICAL_TUPI_INVENTORY.get(tok) or ALL_PHONEME_SPECS.get(tok)
                poa, moa = _extract_poa_moa(spec, tok)
                voiced = spec.voiced if spec else True
                nasal = spec.nasal if spec else False
                base_dur = spec.duration_ms if spec else 85.0
                target_dur = round(base_dur * dur_scale, 2)
                total_duration_ms += target_dur

                vot_ms = _VOT_BY_CATEGORY.get((moa, voiced), 0.0)
                grn_tok = _IPA_TO_GUARANI_TOKEN.get(tok, tok if tok in MMS_GRN_VOCAB else "")
                espeak_tok = tok

                segments.append(
                    IRSegment(
                        ipa_symbol=tok,
                        phoneme_class=spec.category if spec else "unknown",
                        poa=poa,
                        moa=moa,
                        voiced=voiced,
                        nasal=nasal,
                        is_tupi_exclusive=(tok in TUPI_EXCLUSIVE_PHONEMES),
                        target_f1_hz=spec.f1_hz if spec else 450.0,
                        target_f2_hz=spec.f2_hz if spec else 1450.0,
                        target_f3_hz=spec.f3_hz if spec else 2400.0,
                        target_duration_ms=target_dur,
                        target_vot_ms=vot_ms,
                        glottal_closure_ms=spec.glottal_closure_ms if spec else 0.0,
                        nasal_murmur_ms=spec.nasal_murmur_ms if spec else 0.0,
                        syllable_index=syl_idx,
                        is_stressed=is_stressed,
                        guarani_bridge_token=grn_tok,
                        espeak_ipa_token=espeak_tok,
                    )
                )

        add_step(
            "segment_compilation",
            "articulatory_acoustic_mapping",
            ipa_canonica,
            f"{len(segments)} segmentos IR",
            "Mapeamento de F1/F2/F3, VOT, oclusão glotal e murmúrio nasal via inventário Tupinambá.",
        )

        # Contorno prosódico
        syl_count = max(1, len(syllables_with_stress))
        stressed_idx = next(
            (i for i, (_, st) in enumerate(syllables_with_stress) if st),
            syl_count - 1,
        )
        f0_contour: list[float] = []
        dur_scales: list[float] = []
        for i, (_, is_st) in enumerate(syllables_with_stress):
            if is_st:
                f0_contour.append(162.0)
                dur_scales.append(1.15)
            elif i == syl_count - 1:
                f0_contour.append(128.0)
                dur_scales.append(0.96)
            else:
                f0_contour.append(138.0)
                dur_scales.append(0.96)

        prosody = IRProsodyContour(
            stress_pattern=str(record.acentuacao_prosodia.get("padrao", "oxitona")),
            stressed_syllable_index=stressed_idx,
            syllable_count=syl_count,
            f0_contour_hz=f0_contour,
            duration_scale_per_syllable=dur_scales,
            total_duration_ms=round(total_duration_ms, 2),
        )
        add_step(
            "syllable_prosody",
            "f0_and_duration_contour",
            f"pattern={prosody.stress_pattern}, stressed={stressed_idx}",
            f"f0={f0_contour}",
            "Contorno prosódico Tupi Antigo (oxítona padrão, pico F0 na tônica).",
        )

        # Ponte ortográfica Guarani corrigindo os 4 bugs do v3
        guarani_bridge = self._build_guarani_bridge(norm_grafia, trace, add_step)

        # Sequência IPA para eSpeak/phonemizer preservando /ɨ/ e /ʔ/
        espeak_ipa = self._build_espeak_ipa(syllables_with_stress)
        add_step(
            "espeak_ipa",
            "preserve_tupi_core_phonemes",
            ipa_canonica,
            espeak_ipa,
            "Preserva /ɨ/, /ɨ̃/ e /ʔ/ sem colapsar para /i/ ou string vazia.",
        )

        # Verificação estrita de preservação de diacríticos e traços exclusivos
        has_glottal_source = ("'" in norm_grafia) or ("ʔ" in ipa_canonica)
        has_central_y_source = ("ɨ" in ipa_canonica) or ("ɨ̃" in ipa_canonica)
        glottal_ok = (not has_glottal_source) or ("'" in guarani_bridge and "ʔ" in espeak_ipa)
        central_y_ok = (not has_central_y_source) or (
            any(ch in guarani_bridge for ch in ("y", "ý", "ỹ"))
            and ("ɨ" in espeak_ipa or "ɨ̃" in espeak_ipa)
        )
        source_diacritics = {ch for ch in norm_grafia.lower() if ch in _PRESERVED_DIACRITICS}
        mapped_expected = {_GUARANI_STRESS_MAP.get(d, d) for d in source_diacritics}
        diacritics_ok = glottal_ok and central_y_ok and all(
            d in guarani_bridge for d in mapped_expected
        )

        ambiguous: list[str] = []
        for alt in record.interpretacoes_alternativas:
            fen = alt.get("fenomeno")
            if fen and fen not in ambiguous:
                ambiguous.append(fen)

        return PhoneticIR(
            record_id=record.id,
            grafia_original=record.grafia_original,
            ipa_canonica=ipa_canonica,
            segments=segments,
            prosody=prosody,
            guarani_bridge_sequence=guarani_bridge,
            espeak_ipa_sequence=espeak_ipa,
            trace=trace,
            diacritics_preserved=diacritics_ok,
            ambiguous_segments=ambiguous,
        )

    def _build_guarani_bridge(
        self,
        grafia: str,
        trace: list[TransformStep],
        add_step: Any,
    ) -> str:
        """Constrói ponte `mms-tts-grn` corrigindo os 4 bugs históricos da v3."""
        s = unicodedata.normalize("NFC", grafia.lower()).replace("’", "'").replace("\u02bc", "'")
        raw_words = [w for w in re.split(r"\s+", s) if w]
        out_words: list[str] = []

        vowel_chars = set("aeiouyáéíóúýâêôãẽĩõũỹ")

        for w in raw_words:
            # 1) Normalização de sinais gráficos coloniais e variantes
            cur = w
            for src, dst in _GUARANI_STRESS_MAP.items():
                cur = cur.replace(src, dst)
            cur = cur.replace("nh", "ñ").replace("ç", "s").replace("î", "j")

            # Bug fix 1: x -> ch (/ʃ/)
            if "x" in cur:
                nxt = cur.replace("x", "ch")
                add_step("guarani_bridge", "fix_x_to_ch", cur, nxt, "Bugfix v3: x (/ʃ/) -> ch no vocabulário Guarani.")
                cur = nxt

            # Bug fix 4: kua / gua -> ku-a / gua explícito sem redução vocálica
            kua_fixed = re.sub(r"\bqu([aáeé])", r"ku-\1", cur)
            kua_fixed = re.sub(r"ku([aá])", r"ku-\1", kua_fixed)
            if kua_fixed != cur:
                add_step(
                    "guarani_bridge",
                    "fix_kua_clarity",
                    cur,
                    kua_fixed,
                    "Bugfix v3: kua -> ku-a explícito para evitar redução vocálica na difusão.",
                )
                cur = kua_fixed

            # Bilabial fricativa clássica b -> v (quando não é pré-nasalizada mb)
            buf_b: list[str] = []
            for idx, ch in enumerate(cur):
                if ch == "b" and (idx == 0 or cur[idx - 1] != "m"):
                    buf_b.append("v")
                else:
                    buf_b.append(ch)
            cur_b = "".join(buf_b)
            if cur_b != cur:
                add_step("guarani_bridge", "classical_b_to_v", cur, cur_b, "Tupinambá clássico b -> /β/ aproximado por v.")
                cur = cur_b

            # Bug fix 2: y antes de vogal -> j (/j/), y/ý/ỹ nuclear -> y/ý/ỹ (/ɨ/)
            buf_y: list[str] = []
            for idx, ch in enumerate(cur):
                if ch == "y" and idx + 1 < len(cur) and cur[idx + 1] in vowel_chars:
                    buf_y.append("j")
                else:
                    buf_y.append(ch)
            cur_y = "".join(buf_y)
            if cur_y != cur:
                add_step(
                    "guarani_bridge",
                    "fix_prevocalic_y_to_j",
                    cur,
                    cur_y,
                    "Bugfix v3: y prevocálico (/j/) -> j; y nuclear permanece y (/ɨ/).",
                )
                cur = cur_y

            # Bug fix 3: hiatos de vogais idênticas (oo, aa, ee, ii, uu) separados por '-'
            cur_hiatus = re.sub(r"([aeiouy])\1", r"\1-\1", cur)
            if cur_hiatus != cur:
                add_step(
                    "guarani_bridge",
                    "fix_geminate_vowel_hiatus",
                    cur,
                    cur_hiatus,
                    "Bugfix v3: separa hiatos aa/ee/oo com fronteira silábica '-' para evitar colapso.",
                )
                cur = cur_hiatus

            # Filtra estritamente para MMS_GRN_VOCAB (zero <unk>)
            filtered = "".join(ch for ch in cur if ch in MMS_GRN_VOCAB)
            if filtered:
                out_words.append(filtered)

        return " ".join(out_words)

    def _build_espeak_ipa(self, syllables_with_stress: list[tuple[list[str], bool]]) -> str:
        """Gera IPA contínuo preservando /ɨ/, /ɨ̃/ e /ʔ/ com marcação de tonicidade."""
        out_syls: list[str] = []
        for syl_tokens, is_stressed in syllables_with_stress:
            prefix = "ˈ" if is_stressed else ""
            out_syls.append(prefix + "".join(syl_tokens))
        return f"/{'.'.join(out_syls)}/"

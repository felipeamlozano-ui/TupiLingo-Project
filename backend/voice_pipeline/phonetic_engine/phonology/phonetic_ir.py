"""Phonetic Intermediate Representation (PhoneticIR) and compiler for Classical Tupi."""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from voice_pipeline.control_plane.g2p.phoneme_inventory import MMS_GRN_VOCAB
from voice_pipeline.phonetic_engine.phonology.ground_truth import (
    HISTORICAL_STAGE,
    LINGUISTIC_VARIANT,
    get_navarro_entry,
)
from voice_pipeline.phonetic_engine.phonology.rules import (
    ALLOPHONE_RULES,
    GLOTTAL_STOP_PHONEME,
    NASAL_CONSONANTS,
    NASAL_VOWELS,
    PHONEME_ARTICULATORY_SPECS,
    PRENASALIZED_STOPS,
    SEMIVOWEL_PHONEMES,
    TUPI_EXCLUSIVE_PHONEMES,
    VOWEL_PHONEMES,
    compute_segment_duration_weight,
    infer_phonological_context,
    normalize_tupi_nfc,
    split_tupi_ipa_syllables,
    syllable_cv_pattern,
    validate_phonological_consistency,
)

if TYPE_CHECKING:
    from voice_pipeline.phonetic_engine.linguistic_ground_truth import TupiLexicalRecord

_PRESERVED_DIACRITICS: frozenset[str] = frozenset(
    {"ã", "ẽ", "ĩ", "õ", "ũ", "ỹ", "ý", "á", "é", "í", "ó", "ú", "'"}
)
_GUARANI_STRESS_MAP: dict[str, str] = {
    "â": "á",
    "ê": "é",
    "ô": "ó",
    "à": "a",
    "ü": "u",
    "ŷ": "y",
}
_IPA_TO_GUARANI_TOKEN: dict[str, str] = {
    "a": "a",
    "e": "e",
    "i": "i",
    "o": "o",
    "u": "u",
    "ɨ": "y",
    "ɨ̯": "y",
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
    "ɣʷ": "gu",
    "ᵐb": "mb",
    "mb": "mb",
    "ⁿd": "nd",
    "nd": "nd",
    "ᵑɡ": "ng",
    "ᵑg": "ng",
    "ng": "ng",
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
    """Auditable transformation step in the phonetic compiler."""

    step_index: int
    stage: str
    rule_name: str
    input_repr: str
    output_repr: str
    rationale: str


class IRSyllable(BaseModel):
    """Structured syllable representation in PhoneticIR."""

    syllable_index: int
    orthographic_text: str = ""
    ipa_tokens: list[str]
    nucleus: str
    onset: list[str] = Field(default_factory=list)
    coda: list[str] = Field(default_factory=list)
    structure: str
    is_stressed: bool
    duration_weight: float = 1.0


class IRSegment(BaseModel):
    """Compiled phonetic-acoustic segment in PhoneticIR."""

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
    duration_weight: float = 1.0
    phonological_context: str = "syllable_segment"
    allophones: list[str] = Field(default_factory=list)
    is_glottal_stop: bool = False
    is_semivowel: bool = False
    is_nasal_vowel: bool = False
    is_nasal_consonant: bool = False


class IRProsodyContour(BaseModel):
    """Prosodic and syllable duration contour."""

    stress_pattern: str
    stressed_syllable_index: int
    syllable_count: int
    f0_contour_hz: list[float]
    duration_scale_per_syllable: list[float]
    total_duration_ms: float


class PhoneticIR(BaseModel):
    """Complete Phonetic Intermediate Representation ready for synthesis/auditing."""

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
    historical_stage: str = HISTORICAL_STAGE
    linguistic_variant: str = LINGUISTIC_VARIANT
    reference_provenance: str = ""
    syllables: list[IRSyllable] = Field(default_factory=list)
    consistency_valid: bool = True
    consistency_errors: list[str] = Field(default_factory=list)


class TupiPhoneticCompiler:
    """Compiler from `TupiLexicalRecord` to validated `PhoneticIR`."""

    def compile(self, record: TupiLexicalRecord) -> PhoneticIR:
        """Compile a Classical Tupi lexical record into a traceable, validated `PhoneticIR`."""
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

        norm_grafia = normalize_tupi_nfc(record.grafia_original)
        ipa_canonica = unicodedata.normalize("NFC", record.transcricao_ipa.strip())
        nav_entry = get_navarro_entry(norm_grafia)
        historical_stage = nav_entry.historical_stage if nav_entry else HISTORICAL_STAGE
        linguistic_variant = nav_entry.linguistic_variant if nav_entry else record.variante_convencao
        provenance = nav_entry.reference_provenance if nav_entry else record.fonte_bibliografica

        add_step(
            "normalization",
            "nfc_canonization",
            record.grafia_original,
            f"{norm_grafia} -> {ipa_canonica}",
            "Normalização NFC preservando diacríticos vocálicos, semivogais e apóstrofo glotal.",
        )

        # Build IPA syllables aligned with lexical stress
        ipa_words = [w for w in ipa_canonica.strip("/").split() if w]
        syllables_with_stress: list[tuple[list[str], bool]] = []
        for w_ipa in ipa_words:
            w_syls = split_tupi_ipa_syllables(w_ipa)
            if not w_syls:
                continue
            parts_by_stress = w_ipa.split("ˈ")
            if len(parts_by_stress) > 1:
                pre_syls = split_tupi_ipa_syllables(parts_by_stress[0]) if parts_by_stress[0] else []
                stressed_local = min(len(pre_syls), len(w_syls) - 1)
            else:
                stressed_local = len(w_syls) - 1
            for local_i, syl in enumerate(w_syls):
                syllables_with_stress.append((syl, local_i == stressed_local))

        if not syllables_with_stress and record.fonemas:
            syllables_with_stress = [(list(record.fonemas), True)]

        # Build structured IRSyllable objects and IRSegment objects
        ir_syllables: list[IRSyllable] = []
        segments: list[IRSegment] = []
        total_duration_ms = 0.0
        flat_tokens = [tok for syl, _ in syllables_with_stress for tok in syl]
        flat_cursor = 0

        for syl_idx, (syl_tokens, is_stressed) in enumerate(syllables_with_stress):
            dur_scale = 1.15 if is_stressed else 0.96
            ortho_syl = (
                record.segmentacao_silabica[syl_idx]
                if syl_idx < len(record.segmentacao_silabica)
                else ""
            )
            nucleus_idx = next(
                (i for i, t in enumerate(syl_tokens) if t in VOWEL_PHONEMES),
                -1,
            )
            nucleus = syl_tokens[nucleus_idx] if nucleus_idx >= 0 else ""
            onset = syl_tokens[:nucleus_idx] if nucleus_idx > 0 else []
            coda = syl_tokens[nucleus_idx + 1 :] if nucleus_idx >= 0 else list(syl_tokens)
            syl_weights: list[float] = []

            for tok in syl_tokens:
                spec = PHONEME_ARTICULATORY_SPECS.get(tok)
                poa = spec.poa if spec else "unspecified"
                moa = spec.moa if spec else "unknown"
                phoneme_class = spec.phoneme_class if spec else "unknown"
                voiced = spec.voiced if spec else True
                nasal = spec.nasal if spec else False
                base_dur = spec.duration_ms if spec else 85.0
                target_dur = round(base_dur * dur_scale, 2)
                total_duration_ms += target_dur

                context = infer_phonological_context(flat_tokens, flat_cursor, syl_tokens, is_stressed)
                dur_weight = compute_segment_duration_weight(tok, is_stressed, context)
                syl_weights.append(dur_weight)
                flat_cursor += 1

                vot_ms = _VOT_BY_CATEGORY.get((phoneme_class, voiced), 0.0)
                grn_tok = _IPA_TO_GUARANI_TOKEN.get(tok, tok if tok in MMS_GRN_VOCAB else "")
                espeak_tok = tok

                segments.append(
                    IRSegment(
                        ipa_symbol=tok,
                        phoneme_class=phoneme_class,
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
                        duration_weight=dur_weight,
                        phonological_context=context,
                        allophones=list(ALLOPHONE_RULES.get(tok, [f"[{tok}]"])),
                        is_glottal_stop=(tok == GLOTTAL_STOP_PHONEME),
                        is_semivowel=(tok in SEMIVOWEL_PHONEMES),
                        is_nasal_vowel=(tok in NASAL_VOWELS),
                        is_nasal_consonant=(tok in NASAL_CONSONANTS or tok in PRENASALIZED_STOPS),
                    )
                )

            ir_syllables.append(
                IRSyllable(
                    syllable_index=syl_idx,
                    orthographic_text=ortho_syl,
                    ipa_tokens=list(syl_tokens),
                    nucleus=nucleus,
                    onset=onset,
                    coda=coda,
                    structure=syllable_cv_pattern(syl_tokens),
                    is_stressed=is_stressed,
                    duration_weight=round(sum(syl_weights) / max(1, len(syl_weights)), 3),
                )
            )

        add_step(
            "segment_compilation",
            "articulatory_acoustic_mapping",
            ipa_canonica,
            f"{len(segments)} segmentos IR em {len(ir_syllables)} sílabas",
            "Mapeamento articulatório, pesos de duração, contexto fonológico e alofones.",
        )

        # Prosodic contour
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
            "Contorno prosódico Tupi Antigo (pico F0 na tônica).",
        )

        guarani_bridge = self._build_guarani_bridge(norm_grafia, trace, add_step)
        espeak_ipa = self._build_espeak_ipa(syllables_with_stress)
        add_step(
            "espeak_ipa",
            "preserve_tupi_core_phonemes",
            ipa_canonica,
            espeak_ipa,
            "Preserva /ɨ/, /ɨ̃/, /ɨ̯/ e /ʔ/ sem colapsar para /i/ ou string vazia.",
        )

        # Strict diacritic & core phoneme preservation check
        has_glottal_source = ("'" in norm_grafia) or ("ʔ" in ipa_canonica)
        has_central_y_source = any(ch in ipa_canonica for ch in ("ɨ", "ɨ̃", "ɨ̯"))
        glottal_ok = (not has_glottal_source) or ("'" in guarani_bridge and "ʔ" in espeak_ipa)
        central_y_ok = (not has_central_y_source) or (
            any(ch in guarani_bridge for ch in ("y", "ý", "ỹ"))
            and ("ɨ" in espeak_ipa or "ɨ̃" in espeak_ipa or "ɨ̯" in espeak_ipa)
        )
        source_diacritics = {ch for ch in norm_grafia.lower() if ch in _PRESERVED_DIACRITICS}
        mapped_expected = {_GUARANI_STRESS_MAP.get(d, d) for d in source_diacritics}
        diacritics_ok = glottal_ok and central_y_ok and all(
            d in guarani_bridge for d in mapped_expected
        )

        # Strict consistency validation
        consistency_ok, consistency_errors = validate_phonological_consistency(
            grafia=norm_grafia,
            ipa=ipa_canonica,
            phonemes=[seg.ipa_symbol for seg in segments],
            syllables_ipa=[syl.ipa_tokens for syl in ir_syllables],
            stressed_syllable_index=stressed_idx,
            historical_stage=historical_stage,
        )
        add_step(
            "validation",
            "strict_phonological_consistency",
            f"segments={len(segments)}, syllables={len(ir_syllables)}",
            f"valid={consistency_ok}, errors={len(consistency_errors)}",
            "Validação estrita entre grafia, IPA, fonemas, sílabas, acento e traços articulatórios.",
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
            historical_stage=historical_stage,
            linguistic_variant=linguistic_variant,
            reference_provenance=provenance,
            syllables=ir_syllables,
            consistency_valid=consistency_ok,
            consistency_errors=consistency_errors,
        )

    def _build_guarani_bridge(
        self,
        grafia: str,
        trace: list[TransformStep],
        add_step: Any,
    ) -> str:
        """Build `mms-tts-grn` bridge preserving the 4 v3 bugfixes."""
        s = unicodedata.normalize("NFC", grafia.lower()).replace("’", "'").replace("\u02bc", "'")
        raw_words = [w for w in re.split(r"\s+", s) if w]
        out_words: list[str] = []

        vowel_chars = set("aeiouyáéíóúýâêôãẽĩõũỹŷ")

        for w in raw_words:
            cur = w
            for src, dst in _GUARANI_STRESS_MAP.items():
                cur = cur.replace(src, dst)
            cur = cur.replace("nh", "ñ").replace("ç", "s").replace("î", "j")

            if "x" in cur:
                nxt = cur.replace("x", "ch")
                add_step("guarani_bridge", "fix_x_to_ch", cur, nxt, "Bugfix v3: x (/ʃ/) -> ch no vocabulário Guarani.")
                cur = nxt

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

            buf_y: list[str] = []
            for idx, ch in enumerate(cur):
                if ch == "y" and idx + 1 < len(cur) and cur[idx + 1] in vowel_chars:
                    # Keep apŷaba -> y (central semivowel) if original had ŷ, else prevocalic y -> j
                    if "ŷ" in w and idx > 0 and cur[idx - 1] == "p":
                        buf_y.append("y")
                    else:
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

            filtered = "".join(ch for ch in cur if ch in MMS_GRN_VOCAB)
            if filtered:
                out_words.append(filtered)

        return " ".join(out_words)

    def _build_espeak_ipa(self, syllables_with_stress: list[tuple[list[str], bool]]) -> str:
        """Generate continuous IPA preserving /ɨ/, /ɨ̃/, /ɨ̯/, and /ʔ/ with stress marks."""
        out_syls: list[str] = []
        for syl_tokens, is_stressed in syllables_with_stress:
            prefix = "ˈ" if is_stressed else ""
            out_syls.append(prefix + "".join(syl_tokens))
        return f"/{'.'.join(out_syls)}/"

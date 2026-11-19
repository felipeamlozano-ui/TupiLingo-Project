"""Independent Phonetic Auditor B (blind 10-step evaluation & dual-audit divergence analysis)."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from voice_pipeline.phonetic_engine.fidelity_score import (
    CRITICAL_CONTRAST_LOSS,
    CRITICAL_CROSS_VARIETY_DRIFT,
    CRITICAL_EPENTHESIS_INSERTION,
    CRITICAL_PHONEME_SUBSTITUTION,
    CRITICAL_SEGMENT_OMISSION,
    compare_dual_audits,
)

DEFAULT_RECORDS_PATH = Path(
    "backend/voice_pipeline/experiments/phonetic_perfection_80/audit_records_80.json"
)
DEFAULT_AUDIT_B_PATH = Path(
    "backend/voice_pipeline/experiments/phonetic_perfection_80/audit_b_80.json"
)
DEFAULT_DIVERGENCE_PATH = Path(
    "backend/voice_pipeline/experiments/phonetic_perfection_80/divergence_report.json"
)

_NASAL_VOWELS = frozenset({"ã", "ẽ", "ĩ", "õ", "ũ", "ɨ̃"})
_NASAL_CONSONANTS = frozenset({"m", "n", "ɲ", "ŋ", "ᵐb", "ⁿd", "ᵑɡ"})
_PLOSIVES = frozenset({"p", "t", "k", "b", "d", "ɡ", "ᵐb", "ⁿd", "ᵑɡ", "kʷ", "ɡʷ"})
_CONTRASTIVE_SEGMENTS = frozenset({"ʔ", "ɨ", "ɨ̃", "ɲ", "ŋ", "ʃ", "β", "ᵐb", "ⁿd", "ᵑɡ", "kʷ", "ɡʷ"})

_DIMENSION_WEIGHTS = {
    "identidade_fonemica": 0.20,
    "precisao_segmental": 0.15,
    "nasalizacao": 0.12,
    "qualidade_vocalica": 0.15,
    "articulacao_consonantal": 0.13,
    "temporalidade": 0.08,
    "prosodia": 0.07,
    "naturalidade": 0.10,
}


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return round(max(lo, min(hi, float(val))), 2)


def extract_blind_inputs(record: dict[str, Any]) -> dict[str, Any]:
    """Extract ONLY blind inputs for Auditor B, excluding audit_a and fidelity_report."""
    return {
        "utterance_id": record.get("utterance_id"),
        "batch_id": record.get("batch_id"),
        "architecture": record.get("architecture"),
        "audio_path": record.get("audio_path"),
        "lexicon_record": record.get("lexicon_record", {}),
        "ir_summary": record.get("ir_summary", {}),
        "measurements": record.get("measurements", {}),
    }


def evaluate_blind_utterance(blind: dict[str, Any]) -> dict[str, Any]:
    """Run Auditor B's independent 10-step phonetic-acoustic evaluation on blind inputs."""
    lex = blind["lexicon_record"]
    ir = blind["ir_summary"]
    meas = blind["measurements"]

    expected_tokens: list[str] = list(meas.get("expected_tokens") or [])
    recognized_tokens: list[str] = list(meas.get("recognized_tokens") or [])
    recognized_ipa: str = str(meas.get("recognized_ipa") or "")
    substitutions: list[dict[str, str]] = list(meas.get("substitutions") or [])
    omissions: list[str] = list(meas.get("omissions") or [])
    insertions: list[str] = list(meas.get("insertions") or [])
    artifacts: list[str] = list(meas.get("artifacts_detected") or [])

    strict_per = float(meas.get("strict_per") if meas.get("strict_per") is not None else 1.0)
    allophone_per = float(meas.get("allophone_per") if meas.get("allophone_per") is not None else strict_per)

    critical_failures: list[str] = []
    diagnostic_notes: list[str] = []

    # Step 1: Lexical match
    lex_id = lex.get("id")
    ir_id = ir.get("record_id")
    lex_grafia = lex.get("grafia_original")
    ir_grafia = ir.get("grafia_original")
    variante = lex.get("variante_convencao", "")
    lex_conf = float(lex.get("nivel_confianca") or 0.85)
    lexical_ok = (lex_id == ir_id) and (lex_grafia == ir_grafia) and (variante == "TUPI_ANTIGO_CLASSICO")
    step_1 = {
        "status": "pass" if lexical_ok else "warn",
        "lex_id": lex_id,
        "ir_id": ir_id,
        "variante_convencao": variante,
        "lex_confidence": lex_conf,
    }
    if not lexical_ok:
        diagnostic_notes.append(f"Lexical/IR mismatch or unexpected variety: {variante}")

    # Step 2: Phonological reference
    lex_phonemes = list(lex.get("fonemas") or [])
    diacritics_preserved = bool(ir.get("diacritics_preserved", True))
    ambiguous_segments = list(ir.get("ambiguous_segments") or [])
    ref_match = (expected_tokens == lex_phonemes) if lex_phonemes else True
    step_2 = {
        "status": "pass" if (ref_match and diacritics_preserved) else "warn",
        "ipa_canonica": ir.get("ipa_canonica"),
        "expected_matches_lexicon": ref_match,
        "diacritics_preserved": diacritics_preserved,
        "ambiguous_segments": ambiguous_segments,
    }

    # Step 3: Phoneme realization (identidade_fonemica & precisao_segmental)
    effective_per = 0.65 * strict_per + 0.35 * allophone_per
    identidade_fonemica = _clamp((1.0 - strict_per) * 100.0)
    precisao_segmental = _clamp((1.0 - effective_per) * 100.0)
    step_3 = {
        "status": "pass" if strict_per <= 0.2 else ("warn" if strict_per <= 0.4 else "fail"),
        "recognized_ipa": recognized_ipa,
        "strict_per": round(strict_per, 4),
        "allophone_per": round(allophone_per, 4),
        "identidade_fonemica": identidade_fonemica,
        "precisao_segmental": precisao_segmental,
    }

    # Step 4: Acoustic parameters (formants, F0, VOT, glottal stop, nasalization)
    f0_median = float(meas.get("f0_median_hz") or 0.0)
    f0_iqr = float(meas.get("f0_iqr_hz") or 0.0)
    vowel_formants = list(meas.get("vowel_formants") or [])
    central_f2_score = meas.get("central_vowel_f2_score")
    glottal_score = meas.get("glottal_stop_score")
    nasal_idx = float(meas.get("nasalization_index") if meas.get("nasalization_index") is not None else 0.5)
    vot_list = [float(v) for v in (meas.get("vot_ms_estimates") or []) if v is not None]

    # Vowel quality from formant distance_hz + central vowel /ɨ/ F2 score
    if vowel_formants:
        distances = [float(vf.get("distance_hz", 250.0)) for vf in vowel_formants]
        mean_dist = sum(distances) / len(distances)
        formant_score = _clamp(100.0 - max(0.0, mean_dist - 80.0) * 0.16)
    else:
        mean_dist = 0.0
        formant_score = 70.0

    has_central_vowel = any(tok in {"ɨ", "ɨ̃"} for tok in expected_tokens)
    if has_central_vowel and central_f2_score is not None:
        qualidade_vocalica = _clamp(0.6 * formant_score + 0.4 * (float(central_f2_score) * 100.0))
    else:
        qualidade_vocalica = formant_score

    # Nasalization evaluation
    nasal_info = lex.get("nasalizacao") or {}
    expects_nasal = bool(nasal_info.get("tem_nasalidade")) or any(
        tok in _NASAL_VOWELS or tok in _NASAL_CONSONANTS for tok in expected_tokens
    )
    if expects_nasal:
        if nasal_idx >= 0.55:
            nasalizacao = _clamp(75.0 + (nasal_idx - 0.55) * 55.0)
        else:
            nasalizacao = _clamp(nasal_idx / 0.55 * 75.0)
    else:
        # Oral utterance: moderate nasalization index is benign, high (>0.75) indicates nasal bleed
        if nasal_idx <= 0.72:
            nasalizacao = _clamp(95.0 - max(0.0, nasal_idx - 0.55) * 40.0)
        else:
            nasalizacao = _clamp(88.0 - (nasal_idx - 0.72) * 120.0)

    # Consonant articulation (glottal stop, VOT, consonant error rate)
    has_glottal = "ʔ" in expected_tokens
    has_plosive = any(tok in _PLOSIVES for tok in expected_tokens)
    cons_components: list[float] = [identidade_fonemica]
    if has_glottal and glottal_score is not None:
        cons_components.append(_clamp(float(glottal_score) * 100.0))
    if has_plosive and vot_list:
        mean_vot = sum(vot_list) / len(vot_list)
        # Plosive VOT > 8ms or valid non-collapsed burst
        vot_score = 90.0 if 8.0 <= mean_vot <= 90.0 else (65.0 if mean_vot > 0.0 else 45.0)
        cons_components.append(vot_score)
    articulacao_consonantal = _clamp(sum(cons_components) / len(cons_components))

    step_4 = {
        "status": "pass" if (qualidade_vocalica >= 70.0 and articulacao_consonantal >= 70.0) else "warn",
        "f0_median_hz": f0_median,
        "f0_iqr_hz": f0_iqr,
        "mean_formant_distance_hz": round(mean_dist, 2),
        "central_vowel_f2_score": central_f2_score,
        "glottal_stop_score": glottal_score,
        "nasalization_index": round(nasal_idx, 4),
        "expects_nasal": expects_nasal,
        "vot_ms_estimates": vot_list,
    }

    # Step 5: Substitutions, omissions, insertions
    n_exp = max(1, len(expected_tokens))
    sub_rate = len(substitutions) / n_exp
    om_rate = len(omissions) / n_exp
    ins_rate = len(insertions) / n_exp

    if substitutions and (
        sub_rate > 0.25
        or any(s.get("expected") in _CONTRASTIVE_SEGMENTS for s in substitutions)
    ):
        critical_failures.append(CRITICAL_PHONEME_SUBSTITUTION)
        diagnostic_notes.append(f"Phoneme substitution(s): {substitutions}")

    if omissions and (
        om_rate > 0.20
        or len(omissions) >= 2
        or any(o in _CONTRASTIVE_SEGMENTS for o in omissions)
    ):
        critical_failures.append(CRITICAL_SEGMENT_OMISSION)
        diagnostic_notes.append(f"Segment omission(s): {omissions}")

    if insertions and (ins_rate > 0.20 or len(insertions) >= 2):
        critical_failures.append(CRITICAL_EPENTHESIS_INSERTION)
        diagnostic_notes.append(f"Epenthesis/insertion(s): {insertions}")

    step_5 = {
        "status": "fail" if (substitutions or omissions or insertions) else "pass",
        "substitutions": substitutions,
        "omissions": omissions,
        "insertions": insertions,
    }

    # Step 6: Contrast preservation & cross-variety drift
    contrast_issues: list[str] = []
    drift_issues: list[str] = []

    if has_glottal:
        g_omitted = "ʔ" in omissions
        g_sub = any(s.get("expected") == "ʔ" for s in substitutions)
        g_weak = glottal_score is not None and float(glottal_score) < 0.42
        if g_omitted or g_sub or g_weak:
            contrast_issues.append(f"Glottal stop /ʔ/ degraded (score={glottal_score}, sub={g_sub}, om={g_omitted})")

    if has_central_vowel:
        c_omitted = any(o in {"ɨ", "ɨ̃"} for o in omissions)
        c_sub = any(s.get("expected") in {"ɨ", "ɨ̃"} for s in substitutions)
        c_weak = central_f2_score is not None and float(central_f2_score) < 0.50
        if c_omitted or c_sub or c_weak:
            contrast_issues.append(
                f"Central vowel /ɨ/ contrast degraded (f2_score={central_f2_score}, sub={c_sub}, om={c_omitted})"
            )

    if expects_nasal and nasal_idx < 0.38:
        contrast_issues.append(f"Nasal contrast lost (nasalization_index={nasal_idx:.3f})")

    # Cross-variety drift: Guarani/Portuguese realizations of Old Tupi segments
    for s in substitutions:
        exp_t = s.get("expected", "")
        rec_t = s.get("recognized", "")
        if (exp_t == "j" and rec_t in {"dʒ", "ʒ", "ɟ"}) or (exp_t == "ʃ" and rec_t in {"tʃ", "s"}):
            drift_issues.append(f"Cross-variety drift {exp_t}->{rec_t}")
        elif exp_t in {"ᵐb", "ⁿd", "ᵑɡ"} and rec_t in {"b", "d", "ɡ", "m", "n"}:
            drift_issues.append(f"Prenasalized drift {exp_t}->{rec_t}")
        elif exp_t == "ʔ" and rec_t in {"h", "k"}:
            drift_issues.append(f"Glottal replacement {exp_t}->{rec_t}")

    if contrast_issues:
        critical_failures.append(CRITICAL_CONTRAST_LOSS)
        diagnostic_notes.extend(contrast_issues)
    if drift_issues:
        critical_failures.append(CRITICAL_CROSS_VARIETY_DRIFT)
        diagnostic_notes.extend(drift_issues)

    step_6 = {
        "status": "fail" if (contrast_issues or drift_issues) else "pass",
        "contrast_issues": contrast_issues,
        "drift_issues": drift_issues,
    }

    # Step 7: Coarticulation & intelligibility (temporalidade & continuity)
    duration_sec = float(meas.get("duration_sec") or 0.0)
    active_sec = float(meas.get("active_speech_sec") or 0.0)
    spec_cont = float(meas.get("spectral_continuity") or 0.0)
    speech_ratio = (active_sec / duration_sec) if duration_sec > 0 else 0.0
    if active_sec < 0.12:
        temporalidade = 30.0
    elif 0.15 <= speech_ratio <= 0.90:
        temporalidade = _clamp(80.0 + spec_cont * 20.0)
    else:
        temporalidade = _clamp(68.0 + spec_cont * 18.0)

    # Step 8: Synthesis artifacts
    lufs = float(meas.get("lufs") if meas.get("lufs") is not None else -18.0)
    peak = float(meas.get("peak") if meas.get("peak") is not None else 0.5)
    artifact_penalties = len(artifacts) * 20.0
    if peak >= 0.99:
        artifact_penalties += 15.0
        diagnostic_notes.append(f"Peak clipping risk: {peak}")
    if lufs < -30.0 or lufs > -8.0:
        artifact_penalties += 10.0
        diagnostic_notes.append(f"LUFS out of target range: {lufs}")
    if active_sec < 0.12:
        artifact_penalties += 25.0
        diagnostic_notes.append(f"Insufficient active speech: {active_sec}s")

    step_7 = {
        "status": "pass" if spec_cont >= 0.90 and active_sec >= 0.15 else "warn",
        "spectral_continuity": round(spec_cont, 4),
        "active_speech_ratio": round(speech_ratio, 3),
        "temporalidade": temporalidade,
    }
    step_8 = {
        "status": "fail" if (artifacts or peak >= 0.99 or active_sec < 0.12) else "pass",
        "artifacts_detected": artifacts,
        "peak": peak,
        "lufs": lufs,
    }

    # Step 9: Human reference comparison (prosody + naturalness)
    utmos = float(meas.get("utmos") if meas.get("utmos") is not None else 3.0)
    dnsmos = float(meas.get("dnsmos") if meas.get("dnsmos") is not None else 3.0)
    speaker_sim = float(meas.get("speaker_sim") if meas.get("speaker_sim") is not None else 0.5)

    if 75.0 <= f0_median <= 310.0 and f0_iqr >= 2.0:
        prosodia = _clamp(78.0 + min(22.0, f0_iqr * 1.2))
    elif 75.0 <= f0_median <= 310.0:
        prosodia = 72.0
    else:
        prosodia = 45.0
        diagnostic_notes.append(f"F0 median out of natural range: {f0_median} Hz")

    mos_avg = 0.55 * utmos + 0.45 * dnsmos
    naturalidade = _clamp((mos_avg / 4.5) * 100.0 - artifact_penalties * 0.5)
    step_9 = {
        "status": "pass" if (naturalidade >= 65.0 and prosodia >= 70.0) else "warn",
        "utmos": utmos,
        "dnsmos": dnsmos,
        "speaker_sim": speaker_sim,
        "prosodia": prosodia,
        "naturalidade": naturalidade,
    }

    # Step 10: Conclusion & confidence
    dims = {
        "identidade_fonemica": identidade_fonemica,
        "precisao_segmental": precisao_segmental,
        "nasalizacao": nasalizacao,
        "qualidade_vocalica": qualidade_vocalica,
        "articulacao_consonantal": articulacao_consonantal,
        "temporalidade": temporalidade,
        "prosodia": prosodia,
        "naturalidade": naturalidade,
    }
    global_score = _clamp(sum(dims[k] * w for k, w in _DIMENSION_WEIGHTS.items()))
    # Deduplicate critical failures preserving order
    critical_failures = list(dict.fromkeys(critical_failures))

    approved = (
        len(critical_failures) == 0
        and global_score >= 75.0
        and identidade_fonemica >= 70.0
        and precisao_segmental >= 70.0
        and len(artifacts) == 0
    )

    confidence = lex_conf
    if has_central_vowel and central_f2_score is None:
        confidence -= 0.08
    if has_glottal and glottal_score is None:
        confidence -= 0.08
    if not diacritics_preserved:
        confidence -= 0.10
    confidence = round(max(0.1, min(1.0, confidence)), 3)

    step_10 = {
        "approved": approved,
        "global_score": global_score,
        "critical_failures": critical_failures,
        "confidence": confidence,
    }

    return {
        "utterance_id": blind["utterance_id"],
        "batch_id": blind["batch_id"],
        "architecture": blind["architecture"],
        **dims,
        "global_score": global_score,
        "critical_failures": critical_failures,
        "approved": approved,
        "diagnostic_notes": diagnostic_notes,
        "confidence": confidence,
        "audit_steps": {
            "step_1_lexical_match": step_1,
            "step_2_phonological_ref": step_2,
            "step_3_phoneme_realization": step_3,
            "step_4_acoustic_parameters": step_4,
            "step_5_sub_om_ins": step_5,
            "step_6_contrast_preservation": step_6,
            "step_7_coarticulation_intelligibility": step_7,
            "step_8_synthesis_artifacts": step_8,
            "step_9_human_ref_comparison": step_9,
            "step_10_conclusion_confidence": step_10,
        },
    }


def run_blind_audit(
    records_path: Path = DEFAULT_RECORDS_PATH,
    output_path: Path = DEFAULT_AUDIT_B_PATH,
) -> list[dict[str, Any]]:
    """Phase 1: Load blind inputs only, evaluate all 80 utterances, and write audit_b_80.json."""
    raw_records = json.loads(records_path.read_text(encoding="utf-8"))
    verdicts = [evaluate_blind_utterance(extract_blind_inputs(rec)) for rec in raw_records]
    output_path.write_text(
        json.dumps(verdicts, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return verdicts


def _classify_divergence_root_causes(
    record: dict[str, Any],
    audit_a: dict[str, Any],
    audit_b: dict[str, Any],
    comp: dict[str, Any],
) -> list[str]:
    """Identify concrete root causes for any divergence between Audit A and Audit B."""
    causes: list[str] = []
    meas = record.get("measurements", {})
    strict_per = float(meas.get("strict_per") or 0.0)
    allophone_per = float(meas.get("allophone_per") or 0.0)

    if comp["approval_conflict"]:
        a_app = bool(audit_a.get("approved"))
        b_app = bool(audit_b.get("approved"))
        causes.append(
            f"approval_threshold_or_gate_conflict(A={a_app}, B={b_app}, "
            f"score_A={audit_a.get('global_score')}, score_B={audit_b.get('global_score')})"
        )

    if comp["failure_divergences"]:
        fails_a = set(audit_a.get("critical_failures") or [])
        fails_b = set(audit_b.get("critical_failures") or [])
        only_a = sorted(fails_a - fails_b)
        only_b = sorted(fails_b - fails_a)
        if only_a:
            causes.append(f"critical_gate_only_in_A:{only_a}")
        if only_b:
            causes.append(f"critical_gate_only_in_B:{only_b}")

    dim_divs = comp.get("dimension_divergences", {})
    if "identidade_fonemica" in dim_divs or "precisao_segmental" in dim_divs:
        causes.append(
            f"per_weighting_difference(strict_per={strict_per:.2f}, allophone_per={allophone_per:.2f})"
        )
    if "nasalizacao" in dim_divs:
        causes.append(
            f"nasalization_scoring_model_diff(nasal_idx={meas.get('nasalization_index')})"
        )
    if "qualidade_vocalica" in dim_divs:
        causes.append(
            f"vowel_formant_vs_central_f2_weighting(central_f2={meas.get('central_vowel_f2_score')})"
        )
    if "articulacao_consonantal" in dim_divs:
        causes.append(
            f"consonant_glottal_vot_weighting(glottal={meas.get('glottal_stop_score')}, vot={meas.get('vot_ms_estimates')})"
        )
    if "temporalidade" in dim_divs or "prosodia" in dim_divs or "naturalidade" in dim_divs:
        causes.append("acoustic_naturalness_or_prosody_scaling_diff")

    if not causes and comp["score_delta"] > 10.0:
        causes.append("aggregate_dimension_weighting_delta")
    return causes


def run_dual_audit_comparison(
    records_path: Path = DEFAULT_RECORDS_PATH,
    audit_b_path: Path = DEFAULT_AUDIT_B_PATH,
    divergence_path: Path = DEFAULT_DIVERGENCE_PATH,
) -> dict[str, Any]:
    """Phase 2 (post-blind): Compare Audit A (fidelity_report) vs Audit B and diagnose divergences."""
    raw_records = json.loads(records_path.read_text(encoding="utf-8"))
    audit_b_list = json.loads(audit_b_path.read_text(encoding="utf-8"))
    b_by_id = {item["utterance_id"]: item for item in audit_b_list}

    divergences: list[dict[str, Any]] = []
    root_cause_counter: Counter[str] = Counter()
    approved_a_count = 0
    approved_b_count = 0

    for rec in raw_records:
        uid = rec["utterance_id"]
        audit_a = rec.get("fidelity_report") or rec.get("audit_a") or {}
        audit_b = b_by_id[uid]

        if audit_a.get("approved"):
            approved_a_count += 1
        if audit_b.get("approved"):
            approved_b_count += 1

        comp = compare_dual_audits(audit_a, audit_b)
        is_divergent = (
            comp["approval_conflict"]
            or comp["score_delta"] > 10.0
            or comp["needs_human_review"]
        )
        if is_divergent:
            causes = _classify_divergence_root_causes(rec, audit_a, audit_b, comp)
            for c in causes:
                root_cause_counter[c.split("(")[0].split(":")[0]] += 1
            divergences.append(
                {
                    "utterance_id": uid,
                    "batch_id": rec.get("batch_id"),
                    "architecture": rec.get("architecture"),
                    "audit_a_score": audit_a.get("global_score"),
                    "audit_b_score": audit_b.get("global_score"),
                    "score_delta": comp["score_delta"],
                    "audit_a_approved": bool(audit_a.get("approved")),
                    "audit_b_approved": bool(audit_b.get("approved")),
                    "approval_conflict": comp["approval_conflict"],
                    "failure_divergences": comp["failure_divergences"],
                    "dimension_divergences": comp["dimension_divergences"],
                    "needs_human_review": comp["needs_human_review"],
                    "summary": comp["summary"],
                    "root_causes": causes,
                }
            )

    report = {
        "total_utterances": len(raw_records),
        "audit_a_approved_count": approved_a_count,
        "audit_b_approved_count": approved_b_count,
        "divergence_count": len(divergences),
        "approval_conflict_count": sum(1 for d in divergences if d["approval_conflict"]),
        "score_delta_gt_10_count": sum(1 for d in divergences if d["score_delta"] > 10.0),
        "top_root_causes": dict(root_cause_counter.most_common()),
        "divergences": divergences,
    }
    divergence_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return report


def main() -> None:
    """Execute blind Audit B first, then dual-audit comparison."""
    verdicts = run_blind_audit()
    report = run_dual_audit_comparison()
    print(
        json.dumps(
            {
                "audit_b_total": len(verdicts),
                "audit_b_approved": report["audit_b_approved_count"],
                "audit_a_approved": report["audit_a_approved_count"],
                "divergence_count": report["divergence_count"],
                "approval_conflict_count": report["approval_conflict_count"],
                "score_delta_gt_10_count": report["score_delta_gt_10_count"],
                "top_root_causes": report["top_root_causes"],
            },
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()

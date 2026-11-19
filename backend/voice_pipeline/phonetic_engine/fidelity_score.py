"""Multi-dimensional Phonetic Fidelity Score & Dual-Audit Divergence Detector."""

from __future__ import annotations

from typing import Any

import numpy as np
from pydantic import BaseModel, Field

from voice_pipeline.phonetic_engine.phonetic_verifier import (
    AcousticMeasurements,
    _ir_get,
)

CRITICAL_PHONEME_SUBSTITUTION = "PHONEME_SUBSTITUTION"
CRITICAL_SEGMENT_OMISSION = "SEGMENT_OMISSION"
CRITICAL_EPENTHESIS_INSERTION = "EPENTHESIS_INSERTION"
CRITICAL_CONTRAST_LOSS = "CONTRAST_LOSS"
CRITICAL_CROSS_VARIETY_DRIFT = "CROSS_VARIETY_DRIFT"

_NASAL_TOKENS = frozenset({"m", "n", "ɲ", "ŋ", "ã", "ẽ", "ĩ", "õ", "ũ", "ɨ̃", "ᵐb", "ⁿd", "ᵑɡ", "r̃"})
_PLOSIVE_TOKENS = frozenset({"p", "t", "k", "b", "d", "ɡ", "ᵐb", "ⁿd", "ᵑɡ", "kʷ", "ɡʷ"})
_DIMENSION_KEYS = (
    "identidade_fonemica",
    "precisao_segmental",
    "nasalizacao",
    "qualidade_vocalica",
    "articulacao_consonantal",
    "temporalidade",
    "prosodia",
    "naturalidade",
)


class PhoneticFidelityReport(BaseModel):
    """8-dimension phonetic fidelity evaluation with eliminatory critical-failure gates."""

    identidade_fonemica: float = Field(ge=0.0, le=100.0)
    precisao_segmental: float = Field(ge=0.0, le=100.0)
    nasalizacao: float = Field(ge=0.0, le=100.0)
    qualidade_vocalica: float = Field(ge=0.0, le=100.0)
    articulacao_consonantal: float = Field(ge=0.0, le=100.0)
    temporalidade: float = Field(ge=0.0, le=100.0)
    prosodia: float = Field(ge=0.0, le=100.0)
    naturalidade: float = Field(ge=0.0, le=100.0)
    global_score: float = Field(ge=0.0, le=100.0)
    critical_failures: list[str] = Field(default_factory=list)
    approved: bool = False
    diagnostic_notes: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)


def _clamp_100(val: float) -> float:
    return round(float(np.clip(val, 0.0, 100.0)), 2)


def _has_nasal_expectation(measurements: AcousticMeasurements, ir: Any) -> bool:
    if any(tok in _NASAL_TOKENS for tok in measurements.expected_tokens):
        return True
    segments = _ir_get(ir, "segments", []) or []
    return any(bool(_ir_get(seg, "nasal", False)) for seg in segments)


def _detect_cross_variety_drift(
    measurements: AcousticMeasurements,
    ir: Any,
) -> tuple[bool, list[str]]:
    """Detect PT-BR / Spanish / English phonological drift patterns."""
    notes: list[str] = []
    exp_set = set(measurements.expected_tokens)
    rec_set = set(measurements.recognized_tokens)

    # 1. Simultaneous Tupi /ɨ/ -> /i/ and palatal /ʃ/ -> /s/ leveling
    for sub in measurements.substitutions:
        e_tok = sub.get("expected", "")
        r_tok = sub.get("recognized", "")
        if e_tok == "ʃ" and r_tok == "s":
            notes.append("Palatal /ʃ/ -> /s/ leveling detected")
        if e_tok in ("ɨ", "ɨ̃") and r_tok in ("i", "e") and (
            measurements.central_vowel_f2_score is not None and measurements.central_vowel_f2_score < 0.30
        ):
            notes.append("Central vowel /ɨ/ fronted to /i/ (PT-BR drift)")

    # 2. Diphthongization / glide epenthesis on pure Tupi monophthongs (e.g. e->ei, o->ou)
    if ("j" in measurements.insertions or "w" in measurements.insertions) and (
        "j" not in exp_set and "w" not in exp_set
    ):
        notes.append("Unwanted diphthongal glide epenthesis (/j/ or /w/)")

    # 3. Severe speaker/variety mismatch alongside high PER
    if measurements.speaker_sim > 0.0 and measurements.speaker_sim < 0.42 and measurements.allophone_per > 0.35:
        notes.append(
            f"Speaker/variety drift (speaker_sim={measurements.speaker_sim:.2f}, allo_PER={measurements.allophone_per:.2f})"
        )

    # 4. PT-BR affrication of /t, d/ before /i/ -> /tʃ, dʒ/
    if ("tʃ" in rec_set or "dʒ" in rec_set) and ("tʃ" not in exp_set and "dʒ" not in exp_set):
        notes.append("PT-BR palatal affrication (/tʃ, dʒ/) on dental stop before /i/")

    return len(notes) > 0, notes


def compute_phonetic_fidelity_score(
    measurements: AcousticMeasurements,
    ir: Any,
) -> PhoneticFidelityReport:
    """Compute 8-dimension phonetic fidelity report and enforce eliminatory criteria."""
    notes: list[str] = []
    critical_failures: list[str] = []
    n_exp = max(1, len(measurements.expected_tokens))

    # 1. Identidade Fonêmica (allophone-aware PER + strict PER blend)
    identidade = _clamp_100(100.0 * (1.0 - (0.75 * measurements.allophone_per + 0.25 * measurements.strict_per)))

    # 2. Precisão Segmental (omissions, insertions, substitutions)
    err_count = len(measurements.substitutions) + len(measurements.omissions) + len(measurements.insertions)
    seg_err_rate = err_count / float(n_exp)
    precisao = _clamp_100(100.0 * (1.0 - seg_err_rate))

    # 3. Nasalização
    expects_nasal = _has_nasal_expectation(measurements, ir)
    if expects_nasal:
        # Ideal nasalization_index >= 0.45 -> 100, 0.20 -> 50
        nasalizacao = _clamp_100((measurements.nasalization_index / 0.55) * 100.0)
        if measurements.nasalization_index < 0.22:
            notes.append(f"Weak nasalization index ({measurements.nasalization_index:.3f}) on nasal target")
    else:
        # Oral target should not be overly nasalized
        nasalizacao = _clamp_100(95.0 - max(0.0, measurements.nasalization_index - 0.60) * 80.0)

    # 4. Qualidade Vocálica (formant distances + /ɨ/ central vowel F2 score)
    dists = [
        float(vf["distance_hz"])
        for vf in measurements.vowel_formants
        if "distance_hz" in vf and vf["distance_hz"] >= 0.0
    ]
    if dists:
        mean_dist = float(np.mean(dists))
        formant_score = float(np.clip(100.0 - max(0.0, mean_dist - 120.0) * 0.11, 20.0, 100.0))
    else:
        formant_score = 78.0 if measurements.active_speech_sec > 0.1 else 30.0

    if measurements.central_vowel_f2_score is not None:
        central_pct = measurements.central_vowel_f2_score * 100.0
        qualidade_vocalica = _clamp_100(0.50 * formant_score + 0.50 * central_pct)
        if measurements.central_vowel_f2_score < 0.30:
            notes.append(f"Central vowel /ɨ/ contrast weak (score={measurements.central_vowel_f2_score:.3f})")
    else:
        qualidade_vocalica = _clamp_100(formant_score)

    # 5. Articulação Consonantal (/ʔ/ glottal stop + VOT plausibility + consonant errors)
    cons_components: list[float] = []
    if measurements.glottal_stop_score is not None:
        cons_components.append(measurements.glottal_stop_score * 100.0)
        if measurements.glottal_stop_score < 0.25:
            notes.append(f"Glottal stop /ʔ/ closure missing/weak (score={measurements.glottal_stop_score:.3f})")
    if measurements.vot_ms_estimates:
        # Reasonable Tupi stop VOT 5-65 ms
        vot_scores = [
            100.0 if 4.0 <= v <= 65.0 else max(35.0, 100.0 - abs(v - 30.0) * 1.2)
            for v in measurements.vot_ms_estimates
        ]
        cons_components.append(float(np.mean(vot_scores)))
    if not cons_components:
        cons_components.append(identidade)
    articulacao_consonantal = _clamp_100(float(np.mean(cons_components)))

    # 6. Temporalidade (active speech duration vs expected segment count & continuity)
    segments = _ir_get(ir, "segments", []) or []
    target_ms = sum(float(_ir_get(s, "target_duration_ms", 85.0) or 85.0) for s in segments)
    if target_ms <= 0.0:
        target_ms = n_exp * 90.0
    expected_sec = target_ms / 1000.0
    if expected_sec > 0.0 and measurements.active_speech_sec > 0.0:
        dur_ratio = measurements.active_speech_sec / expected_sec
        # Ideal ratio 0.65..1.65
        if 0.65 <= dur_ratio <= 1.65:
            dur_score = 95.0 - abs(dur_ratio - 1.0) * 15.0
        else:
            dur_score = max(20.0, 90.0 - abs(dur_ratio - 1.0) * 45.0)
    else:
        dur_score = 20.0
    temporalidade = _clamp_100(0.65 * dur_score + 0.35 * (measurements.spectral_continuity * 100.0))

    # 7. Prosódia (F0 stability/contour + continuity)
    if measurements.f0_median_hz > 50.0:
        # Healthy natural speech F0 IQR is typically 10..65 Hz (flat monotone <3 Hz -> lower score)
        iqr = measurements.f0_iqr_hz
        iqr_score = 92.0 if 8.0 <= iqr <= 75.0 else max(45.0, 88.0 - abs(iqr - 25.0) * 0.6)
    else:
        iqr_score = 35.0
        notes.append("No reliable voiced F0 contour detected")
    prosodia = _clamp_100(0.65 * iqr_score + 0.35 * (measurements.spectral_continuity * 100.0))

    # 8. Naturalidade (UTMOS/DNSMOS + artifact penalties + LUFS)
    mos_vals = [v for v in (measurements.utmos, measurements.dnsmos) if v > 0.0]
    if mos_vals:
        mos_mean = float(np.mean(mos_vals))
        mos_pct = float(np.clip(((mos_mean - 1.0) / 3.5) * 100.0, 0.0, 100.0))
    else:
        mos_pct = measurements.spectral_continuity * 85.0
    artifact_pen = len(measurements.artifacts_detected) * 12.0
    if measurements.artifacts_detected:
        notes.append(f"Artifacts: {', '.join(measurements.artifacts_detected)}")
    naturalidade = _clamp_100(mos_pct - artifact_pen)

    # Weighted composite
    global_score = (
        0.22 * identidade
        + 0.18 * precisao
        + 0.12 * nasalizacao
        + 0.12 * qualidade_vocalica
        + 0.12 * articulacao_consonantal
        + 0.08 * temporalidade
        + 0.08 * prosodia
        + 0.08 * naturalidade
    )

    # --- 5 Eliminatory Critical Criteria ---
    if measurements.allophone_per > 0.25 or (
        len(measurements.substitutions) > 0 and measurements.strict_per > 0.35
    ):
        critical_failures.append(CRITICAL_PHONEME_SUBSTITUTION)
        notes.append(
            f"Critical phoneme substitution (allo_PER={measurements.allophone_per:.3f}, subs={len(measurements.substitutions)})"
        )

    if len(measurements.omissions) > 0 or measurements.active_speech_sec < 0.15:
        critical_failures.append(CRITICAL_SEGMENT_OMISSION)
        notes.append(f"Critical segment omission: {measurements.omissions or ['truncated_audio']}")

    if len(measurements.insertions) >= 2 or (len(measurements.insertions) / float(n_exp)) > 0.25:
        critical_failures.append(CRITICAL_EPENTHESIS_INSERTION)
        notes.append(f"Critical epenthesis/insertion: {measurements.insertions}")

    contrast_reasons: list[str] = []
    if measurements.glottal_stop_score is not None and measurements.glottal_stop_score < 0.25:
        contrast_reasons.append(f"/ʔ/={measurements.glottal_stop_score:.2f}")
    if measurements.central_vowel_f2_score is not None and measurements.central_vowel_f2_score < 0.30:
        contrast_reasons.append(f"/ɨ/={measurements.central_vowel_f2_score:.2f}")
    if expects_nasal and measurements.nasalization_index < 0.22:
        contrast_reasons.append(f"nasal={measurements.nasalization_index:.2f}")
    if contrast_reasons:
        critical_failures.append(CRITICAL_CONTRAST_LOSS)
        notes.append(f"Critical contrast loss: {', '.join(contrast_reasons)}")

    drift_hit, drift_notes = _detect_cross_variety_drift(measurements, ir)
    if drift_hit:
        critical_failures.append(CRITICAL_CROSS_VARIETY_DRIFT)
        notes.extend(drift_notes)

    # Cap global_score when critical failures exist so naturalness never masks phonemic failure
    if len(critical_failures) >= 2:
        global_score = min(global_score, 48.0)
    elif len(critical_failures) == 1:
        global_score = min(global_score, 58.0)

    global_score = _clamp_100(global_score)
    approved = (len(critical_failures) == 0) and (global_score >= 70.0)

    # Confidence reflects signal availability (MOS + recognized IPA + active speech)
    conf = 0.45
    if measurements.recognized_ipa:
        conf += 0.25
    if measurements.utmos > 0.0 or measurements.dnsmos > 0.0:
        conf += 0.15
    if measurements.active_speech_sec >= 0.25 and measurements.f0_median_hz > 50.0:
        conf += 0.15
    confidence = round(float(np.clip(conf, 0.0, 1.0)), 3)

    return PhoneticFidelityReport(
        identidade_fonemica=identidade,
        precisao_segmental=precisao,
        nasalizacao=nasalizacao,
        qualidade_vocalica=qualidade_vocalica,
        articulacao_consonantal=articulacao_consonantal,
        temporalidade=temporalidade,
        prosodia=prosodia,
        naturalidade=naturalidade,
        global_score=global_score,
        critical_failures=critical_failures,
        approved=approved,
        diagnostic_notes=notes,
        confidence=confidence,
    )


def compare_dual_audits(audit_a: dict[str, Any], audit_b: dict[str, Any]) -> dict[str, Any]:
    """Compare two independent phonetic audits and flag divergences instead of averaging."""
    score_a = float(audit_a.get("global_score", 0.0) or 0.0)
    score_b = float(audit_b.get("global_score", 0.0) or 0.0)
    score_delta = round(abs(score_a - score_b), 2)

    approved_a = bool(audit_a.get("approved", False))
    approved_b = bool(audit_b.get("approved", False))
    approval_conflict = approved_a != approved_b

    fails_a = set(audit_a.get("critical_failures", []) or [])
    fails_b = set(audit_b.get("critical_failures", []) or [])
    failure_divergences = sorted(fails_a ^ fails_b)

    dimension_divergences: dict[str, dict[str, float]] = {}
    for key in _DIMENSION_KEYS:
        if key in audit_a and key in audit_b:
            va = float(audit_a[key])
            vb = float(audit_b[key])
            delta = round(abs(va - vb), 2)
            if delta > 15.0:
                dimension_divergences[key] = {"audit_a": va, "audit_b": vb, "delta": delta}

    needs_human_review = (
        approval_conflict
        or score_delta > 12.0
        or len(failure_divergences) > 0
        or len(dimension_divergences) > 0
    )
    agreement = not needs_human_review

    if agreement:
        summary = f"Dual audits agree (score_delta={score_delta:.1f}, approved={approved_a})."
    else:
        parts: list[str] = []
        if approval_conflict:
            parts.append(f"approval_conflict({approved_a} vs {approved_b})")
        if score_delta > 12.0:
            parts.append(f"score_delta={score_delta:.1f}")
        if failure_divergences:
            parts.append(f"critical_diff={failure_divergences}")
        if dimension_divergences:
            parts.append(f"dim_diff={list(dimension_divergences.keys())}")
        summary = "Dual audit divergence detected: " + "; ".join(parts)

    return {
        "agreement": agreement,
        "needs_human_review": needs_human_review,
        "score_delta": score_delta,
        "approval_conflict": approval_conflict,
        "failure_divergences": failure_divergences,
        "dimension_divergences": dimension_divergences,
        "summary": summary,
    }


__all__ = [
    "CRITICAL_CONTRAST_LOSS",
    "CRITICAL_CROSS_VARIETY_DRIFT",
    "CRITICAL_EPENTHESIS_INSERTION",
    "CRITICAL_PHONEME_SUBSTITUTION",
    "CRITICAL_SEGMENT_OMISSION",
    "PhoneticFidelityReport",
    "compare_dual_audits",
    "compute_phonetic_fidelity_score",
]

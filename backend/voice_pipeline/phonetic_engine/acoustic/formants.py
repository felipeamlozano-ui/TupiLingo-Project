"""Vocalic-only formant extraction (F1/F2/F3) and multi-cue nasalization analysis.

Uses Praat/parselmouth when available, falling back to calibrated pre-emphasized
Levinson-Durbin LPC root extraction on strictly gated vocalic frames.
"""

from __future__ import annotations

from typing import Optional
import numpy as np
from pydantic import BaseModel, Field

try:
    import parselmouth  # type: ignore[import-not-found]
    _HAS_PARSELMOUTH = True
except ImportError:
    parselmouth = None
    _HAS_PARSELMOUTH = False


class VocalicFormantFrame(BaseModel):
    """Formant measurements for a single verified vocalic frame."""

    time_sec: float
    f1_hz: float
    f2_hz: float
    f3_hz: float
    bw1_hz: float = 0.0
    bw2_hz: float = 0.0
    bw3_hz: float = 0.0
    confidence: float = 0.0


class FormantAnalysisResult(BaseModel):
    """Aggregated vocalic-only formant analysis for an utterance or segment."""

    frames: list[VocalicFormantFrame] = Field(default_factory=list)
    median_f1_hz: float = 0.0
    median_f2_hz: float = 0.0
    median_f3_hz: float = 0.0
    vocalic_frame_count: int = 0
    skipped_non_vocalic_frames: int = 0
    method: str = "lpc_levinson_durbin"


class NasalizationResult(BaseModel):
    """Multi-cue nasalization index (never single-metric)."""

    nasalization_index: float = 0.0
    cues: dict[str, float] = Field(default_factory=dict)
    vocalic_frames_analyzed: int = 0
    confidence: float = 0.0


def _levinson_durbin(r: np.ndarray, order: int) -> np.ndarray:
    """Solve Yule-Walker equations via Levinson-Durbin recursion."""
    a = np.zeros(order + 1, dtype=np.float64)
    a[0] = 1.0
    if r[0] <= 1e-12:
        return a
    e = float(r[0])
    for k in range(1, order + 1):
        acc = float(r[k])
        for j in range(1, k):
            acc += a[j] * float(r[k - j])
        refl = -acc / max(e, 1e-12)
        refl = float(np.clip(refl, -0.999, 0.999))
        a_new = a.copy()
        a_new[k] = refl
        for j in range(1, k):
            a_new[j] = a[j] + refl * a[k - j]
        a = a_new
        e = max(e * (1.0 - refl * refl), 1e-12)
    return a


def _frame_periodicity(frame: np.ndarray, sr: int, f0_min: float = 70.0, f0_max: float = 420.0) -> float:
    """Normalized autocorrelation peak in physiological F0 range."""
    energy = float(np.dot(frame, frame))
    if energy <= 1e-10:
        return 0.0
    centered = frame - np.mean(frame)
    c_energy = float(np.dot(centered, centered))
    if c_energy <= 1e-10:
        return 0.0
    acf = np.correlate(centered, centered, mode="full")[len(centered) - 1 :]
    acf = acf / max(float(acf[0]), 1e-12)
    min_lag = max(2, int(sr / f0_max))
    max_lag = min(len(acf) - 1, int(sr / f0_min))
    if max_lag <= min_lag:
        return 0.0
    return float(np.max(acf[min_lag : max_lag + 1]))


def is_vocalic_frame(
    frame: np.ndarray,
    sr: int,
    rms_floor: float = 0.012,
    min_periodicity: float = 0.42,
    max_zcr: float = 0.24,
) -> tuple[bool, float]:
    """Gate strictly for vocalic frames; rejects silence, bursts, and fricatives.

    Returns (is_vocalic, periodicity_score).
    """
    rms = float(np.sqrt(np.mean(frame * frame)))
    if rms < rms_floor:
        return (False, 0.0)

    zcr = float(np.mean(np.abs(np.diff(np.signbit(frame)))))
    if zcr > max_zcr:
        return (False, 0.0)

    periodicity = _frame_periodicity(frame, sr)
    if periodicity < min_periodicity:
        return (False, periodicity)

    # Check low-to-high spectral energy ratio to exclude voiced fricatives
    win = frame * np.hanning(len(frame))
    spec = np.abs(np.fft.rfft(win)) ** 2
    freqs = np.fft.rfftfreq(len(frame), d=1.0 / sr)
    low_band = float(np.sum(spec[(freqs >= 120.0) & (freqs <= 3200.0)]))
    high_band = float(np.sum(spec[freqs > 3800.0]))
    if low_band <= high_band * 1.15:
        return (False, periodicity)

    return (True, periodicity)


def _extract_lpc_roots_for_frame(
    frame: np.ndarray,
    sr: int,
    lpc_order: Optional[int] = None,
) -> tuple[list[tuple[float, float]], float]:
    """Compute candidate (freq_hz, bandwidth_hz) pairs from LPC polynomial roots."""
    if lpc_order is None:
        # Standard rule of thumb: 2 + sr_khz (e.g. 24 for 22050 Hz, 18 for 16000 Hz)
        lpc_order = max(12, min(28, int(round(sr / 1000.0)) + 2))

    # Pre-emphasis + Hamming window
    pre = np.append(frame[0], frame[1:] - 0.97 * frame[:-1])
    win = pre * np.hamming(len(pre))
    if np.max(np.abs(win)) < 1e-8:
        return ([], 0.0)

    acf_full = np.correlate(win, win, mode="full")[len(win) - 1 :]
    if len(acf_full) <= lpc_order:
        return ([], 0.0)

    a = _levinson_durbin(acf_full[: lpc_order + 1], lpc_order)
    roots = np.roots(a)
    roots = roots[np.imag(roots) >= 0.0]

    candidates: list[tuple[float, float]] = []
    for r in roots:
        mag = float(np.abs(r))
        if mag <= 0.45 or mag >= 0.998:
            continue
        angle = float(np.angle(r))
        freq = angle * (sr / (2.0 * np.pi))
        bw = -(sr / np.pi) * float(np.log(mag))
        if 180.0 <= freq <= 4200.0 and 20.0 <= bw <= 650.0:
            candidates.append((freq, bw))

    candidates.sort(key=lambda item: item[0])
    return (candidates, 1.0)


def _select_f1_f2_f3(
    candidates: list[tuple[float, float]],
) -> Optional[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]]:
    """Select physiologically valid (F1, F2, F3) with minimum inter-formant spacing."""
    f1_cands = [c for c in candidates if 200.0 <= c[0] <= 1050.0]
    if not f1_cands:
        return None
    # Prefer sharpest / lowest valid F1
    f1 = f1_cands[0]

    f2_cands = [c for c in candidates if max(650.0, f1[0] + 220.0) <= c[0] <= 2900.0]
    if not f2_cands:
        return None
    f2 = f2_cands[0]

    f3_cands = [c for c in candidates if max(1700.0, f2[0] + 280.0) <= c[0] <= 4000.0]
    if not f3_cands:
        return None
    f3 = f3_cands[0]
    return (f1, f2, f3)


def extract_vocalic_formants(
    samples: np.ndarray,
    sr: int,
    vocalic_intervals: Optional[list[tuple[float, float]]] = None,
    frame_ms: float = 25.0,
    hop_ms: float = 10.0,
) -> FormantAnalysisResult:
    """Extract F1, F2, F3 strictly on vocalic regions.

    Non-vocalic frames (consonants, fricatives, silence, bursts) are explicitly
    excluded and counted in `skipped_non_vocalic_frames`.
    """
    if len(samples) == 0 or sr <= 0:
        return FormantAnalysisResult(method="parselmouth" if _HAS_PARSELMOUTH else "lpc_levinson_durbin")

    arr = np.asarray(samples, dtype=np.float32)
    peak = float(np.max(np.abs(arr)))
    if peak < 1e-6:
        return FormantAnalysisResult(method="parselmouth" if _HAS_PARSELMOUTH else "lpc_levinson_durbin")

    # Normalize working copy for consistent energy gating
    norm = arr / peak
    rms_global = float(np.sqrt(np.mean(norm * norm)))
    rms_floor = max(0.015, rms_global * 0.22)

    frame_len = max(64, int(sr * frame_ms / 1000.0))
    hop_len = max(32, int(sr * hop_ms / 1000.0))
    if len(norm) < frame_len:
        return FormantAnalysisResult(method="lpc_levinson_durbin")

    # Optional Praat path if parselmouth is installed
    pm_formant = None
    if _HAS_PARSELMOUTH and parselmouth is not None:
        try:
            snd = parselmouth.Sound(arr.astype(np.float64), sampling_frequency=float(sr))
            pm_formant = snd.to_formant_burg(time_step=hop_ms / 1000.0, max_number_of_formants=5, maximum_formant=5500.0)
        except Exception:
            pm_formant = None

    frames_out: list[VocalicFormantFrame] = []
    skipped = 0

    for start in range(0, len(norm) - frame_len + 1, hop_len):
        t_sec = (start + frame_len * 0.5) / float(sr)

        if vocalic_intervals is not None:
            in_interval = any(iv_start <= t_sec <= iv_end for iv_start, iv_end in vocalic_intervals)
            if not in_interval:
                skipped += 1
                continue

        seg = norm[start : start + frame_len]
        is_voc, periodicity = is_vocalic_frame(seg, sr, rms_floor=rms_floor)
        if not is_voc:
            skipped += 1
            continue

        if pm_formant is not None:
            try:
                f1_v = float(pm_formant.get_value_at_time(1, t_sec))
                f2_v = float(pm_formant.get_value_at_time(2, t_sec))
                f3_v = float(pm_formant.get_value_at_time(3, t_sec))
                if (
                    np.isfinite(f1_v)
                    and np.isfinite(f2_v)
                    and np.isfinite(f3_v)
                    and 200.0 <= f1_v <= 1050.0
                    and f1_v + 200.0 <= f2_v <= 2900.0
                    and f2_v + 250.0 <= f3_v <= 4000.0
                ):
                    frames_out.append(
                        VocalicFormantFrame(
                            time_sec=round(t_sec, 4),
                            f1_hz=round(f1_v, 1),
                            f2_hz=round(f2_v, 1),
                            f3_hz=round(f3_v, 1),
                            confidence=round(min(1.0, periodicity), 3),
                        )
                    )
                    continue
            except Exception:
                pass

        cands, _ = _extract_lpc_roots_for_frame(seg, sr)
        selected = _select_f1_f2_f3(cands)
        if selected is None:
            skipped += 1
            continue

        f1, f2, f3 = selected
        frames_out.append(
            VocalicFormantFrame(
                time_sec=round(t_sec, 4),
                f1_hz=round(f1[0], 1),
                f2_hz=round(f2[0], 1),
                f3_hz=round(f3[0], 1),
                bw1_hz=round(f1[1], 1),
                bw2_hz=round(f2[1], 1),
                bw3_hz=round(f3[1], 1),
                confidence=round(min(1.0, periodicity), 3),
            )
        )

    if not frames_out:
        return FormantAnalysisResult(
            frames=[],
            vocalic_frame_count=0,
            skipped_non_vocalic_frames=skipped,
            method="parselmouth" if pm_formant is not None else "lpc_levinson_durbin",
        )

    return FormantAnalysisResult(
        frames=frames_out,
        median_f1_hz=round(float(np.median([f.f1_hz for f in frames_out])), 1),
        median_f2_hz=round(float(np.median([f.f2_hz for f in frames_out])), 1),
        median_f3_hz=round(float(np.median([f.f3_hz for f in frames_out])), 1),
        vocalic_frame_count=len(frames_out),
        skipped_non_vocalic_frames=skipped,
        method="parselmouth" if pm_formant is not None else "lpc_levinson_durbin",
    )


def compute_multi_cue_nasalization(
    samples: np.ndarray,
    sr: int,
    vocalic_intervals: Optional[list[tuple[float, float]]] = None,
    frame_ms: float = 25.0,
    hop_ms: float = 10.0,
) -> NasalizationResult:
    """Compute a multi-cue nasalization index in [0, 1] over vocalic/sonorant frames.

    Combines 3 independent acoustic cues (never single-metric):
    1. `low_freq_murmur_ratio`: 200-450 Hz nasal murmur vs 450-2500 Hz oral energy.
    2. `f1_spectral_flatness`: spectral flatness in 250-1200 Hz (F1 broadening).
    3. `anti_resonance_dip`: energy attenuation in 900-1500 Hz (nasal zero) vs flanking bands.
    """
    if len(samples) == 0 or sr <= 0:
        return NasalizationResult()

    arr = np.asarray(samples, dtype=np.float32)
    peak = float(np.max(np.abs(arr)))
    if peak < 1e-6:
        return NasalizationResult()
    norm = arr / peak

    frame_len = max(64, int(sr * frame_ms / 1000.0))
    hop_len = max(32, int(sr * hop_ms / 1000.0))
    if len(norm) < frame_len:
        return NasalizationResult()

    rms_floor = max(0.015, float(np.sqrt(np.mean(norm * norm))) * 0.2)

    murmur_scores: list[float] = []
    flatness_scores: list[float] = []
    zero_dip_scores: list[float] = []

    for start in range(0, len(norm) - frame_len + 1, hop_len):
        t_sec = (start + frame_len * 0.5) / float(sr)
        if vocalic_intervals is not None:
            if not any(a <= t_sec <= b for a, b in vocalic_intervals):
                continue

        seg = norm[start : start + frame_len]
        is_voc, _ = is_vocalic_frame(seg, sr, rms_floor=rms_floor, min_periodicity=0.35)
        if not is_voc:
            continue

        win = seg * np.hanning(len(seg))
        power = (np.abs(np.fft.rfft(win)) ** 2) + 1e-12
        freqs = np.fft.rfftfreq(len(seg), d=1.0 / sr)

        # Cue 1: Low-frequency nasal murmur (200-450 Hz vs 450-2500 Hz)
        e_murmur = float(np.sum(power[(freqs >= 180.0) & (freqs <= 450.0)]))
        e_oral = float(np.sum(power[(freqs > 450.0) & (freqs <= 2500.0)]))
        murmur_ratio = e_murmur / max(e_murmur + e_oral, 1e-12)
        murmur_scores.append(float(np.clip(murmur_ratio / 0.65, 0.0, 1.0)))

        # Cue 2: Spectral flatness in 250-1200 Hz (broadened F1 under nasal coupling)
        f1_band = power[(freqs >= 250.0) & (freqs <= 1200.0)]
        if len(f1_band) >= 3:
            geom_mean = float(np.exp(np.mean(np.log(f1_band))))
            arith_mean = float(np.mean(f1_band))
            flatness = geom_mean / max(arith_mean, 1e-12)
            flatness_scores.append(float(np.clip(flatness * 2.2, 0.0, 1.0)))

        # Cue 3: Nasal anti-resonance (zero) dip in 900-1500 Hz relative to 200-450 & 1500-2500
        e_zero = float(np.mean(power[(freqs >= 900.0) & (freqs <= 1500.0)])) if np.any((freqs >= 900.0) & (freqs <= 1500.0)) else 1e-12
        e_flank = float(np.mean(power[((freqs >= 200.0) & (freqs <= 450.0)) | ((freqs >= 1500.0) & (freqs <= 2500.0))]))
        dip_ratio = 1.0 - min(1.0, e_zero / max(e_flank, 1e-12))
        zero_dip_scores.append(float(np.clip(dip_ratio, 0.0, 1.0)))

    if not murmur_scores:
        return NasalizationResult()

    c1 = float(np.mean(murmur_scores))
    c2 = float(np.mean(flatness_scores)) if flatness_scores else 0.0
    c3 = float(np.mean(zero_dip_scores)) if zero_dip_scores else 0.0

    # Weighted multi-cue fusion
    composite = float(np.clip(0.45 * c1 + 0.25 * c2 + 0.30 * c3, 0.0, 1.0))
    confidence = float(np.clip(len(murmur_scores) / 10.0, 0.2, 1.0))

    return NasalizationResult(
        nasalization_index=round(composite, 4),
        cues={
            "low_freq_murmur_ratio": round(c1, 4),
            "f1_spectral_flatness": round(c2, 4),
            "anti_resonance_dip": round(c3, 4),
        },
        vocalic_frames_analyzed=len(murmur_scores),
        confidence=round(confidence, 3),
    )

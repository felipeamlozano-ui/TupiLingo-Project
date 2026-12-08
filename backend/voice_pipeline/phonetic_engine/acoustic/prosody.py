"""Temporal, F0 pitch contour, harmonicity (HNR), spectral centroid, and energy analysis."""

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


class PauseInterval(BaseModel):
    """Detected pause/silence interval within an utterance."""

    start_sec: float
    end_sec: float
    duration_sec: float


class ProsodyTemporalResult(BaseModel):
    """Temporal, pitch, harmonicity, and energy profile of an audio signal."""

    total_duration_sec: float = 0.0
    active_speech_sec: float = 0.0
    total_pause_sec: float = 0.0
    pause_count: int = 0
    pauses: list[PauseInterval] = Field(default_factory=list)
    speech_rate_syllables_per_sec: Optional[float] = None
    speech_rate_phonemes_per_sec: Optional[float] = None
    f0_times_sec: list[float] = Field(default_factory=list)
    f0_contour_hz: list[float] = Field(default_factory=list)
    f0_median_hz: float = 0.0
    f0_iqr_hz: float = 0.0
    f0_min_hz: float = 0.0
    f0_max_hz: float = 0.0
    voiced_fraction: float = 0.0
    hnr_db: float = 0.0
    spectral_centroid_hz: float = 0.0
    rms: float = 0.0
    peak: float = 0.0
    dbfs: float = -70.0


def extract_f0_contour(
    samples: np.ndarray,
    sr: int,
    f0_min: float = 70.0,
    f0_max: float = 420.0,
    frame_ms: float = 30.0,
    hop_ms: float = 10.0,
) -> tuple[list[float], list[float], float]:
    """Extract frame-by-frame F0 contour (0.0 for unvoiced) and median HNR in dB."""
    if len(samples) == 0 or sr <= 0:
        return ([], [], 0.0)

    arr = np.asarray(samples, dtype=np.float32)
    peak = float(np.max(np.abs(arr)))
    if peak < 1e-6:
        return ([], [], 0.0)

    if _HAS_PARSELMOUTH and parselmouth is not None:
        try:
            snd = parselmouth.Sound(arr.astype(np.float64), sampling_frequency=float(sr))
            pitch = snd.to_pitch(time_step=hop_ms / 1000.0, pitch_floor=f0_min, pitch_ceiling=f0_max)
            harm = snd.to_harmonicity(time_step=hop_ms / 1000.0, minimum_pitch=f0_min)
            times = list(pitch.xs())
            f0s = [float(pitch.get_value_at_time(t)) for t in times]
            f0s = [round(v, 2) if np.isfinite(v) and v > 0 else 0.0 for v in f0s]
            harm_arr = np.asarray(harm.values, dtype=np.float64).ravel()
            hnr_finite = [float(v) for v in harm_arr if np.isfinite(v) and 0.0 < v < 150.0]
            hnr_med = float(np.median(hnr_finite)) if hnr_finite else 0.0
            return ([round(float(t), 4) for t in times], f0s, round(hnr_med, 2))
        except Exception:
            pass

    norm = arr / peak
    frame_len = max(128, int(sr * frame_ms / 1000.0))
    hop_len = max(32, int(sr * hop_ms / 1000.0))
    if len(norm) < frame_len:
        return ([], [], 0.0)

    min_lag = max(2, int(sr / f0_max))
    max_lag = min(frame_len - 2, int(sr / f0_min))
    rms_floor = max(0.015, float(np.sqrt(np.mean(norm * norm))) * 0.2)

    times_out: list[float] = []
    f0_out: list[float] = []
    hnr_vals_local: list[float] = []

    for start in range(0, len(norm) - frame_len + 1, hop_len):
        t_sec = round((start + frame_len * 0.5) / float(sr), 4)
        times_out.append(t_sec)
        seg = norm[start : start + frame_len]
        rms = float(np.sqrt(np.mean(seg * seg)))
        if rms < rms_floor:
            f0_out.append(0.0)
            continue

        zcr = float(np.mean(np.abs(np.diff(np.signbit(seg)))))
        if zcr > 0.28:
            f0_out.append(0.0)
            continue

        centered = seg - np.mean(seg)
        acf = np.correlate(centered, centered, mode="full")[len(centered) - 1 :]
        if acf[0] <= 1e-10:
            f0_out.append(0.0)
            continue
        # Unbiased normalization by overlap length (N - lag)
        n_seg = len(centered)
        overlap = np.arange(n_seg, 0, -1, dtype=np.float64)
        acf = (acf / overlap) / (float(acf[0]) / float(n_seg))

        window_acf = acf[min_lag : max_lag + 1]
        if len(window_acf) == 0:
            f0_out.append(0.0)
            continue

        rel_idx = int(np.argmax(window_acf))
        r_max = float(window_acf[rel_idx])
        if r_max < 0.42:
            f0_out.append(0.0)
            continue

        lag = min_lag + rel_idx
        # Parabolic interpolation for sub-sample F0 accuracy
        if 0 < rel_idx < len(window_acf) - 1:
            y0, y1, y2 = float(window_acf[rel_idx - 1]), r_max, float(window_acf[rel_idx + 1])
            denom = y0 - 2.0 * y1 + y2
            if abs(denom) > 1e-9:
                lag_refined = lag + 0.5 * (y0 - y2) / denom
            else:
                lag_refined = float(lag)
        else:
            lag_refined = float(lag)

        f0_hz = float(sr) / max(lag_refined, 1.0)
        if f0_min <= f0_hz <= f0_max:
            f0_out.append(round(f0_hz, 2))
            r_clamped = float(np.clip(r_max, 0.01, 0.999))
            hnr_vals_local.append(10.0 * float(np.log10(r_clamped / (1.0 - r_clamped))))
        else:
            f0_out.append(0.0)

    hnr_med = float(np.median(hnr_vals_local)) if hnr_vals_local else 0.0
    return (times_out, f0_out, round(hnr_med, 2))


def analyze_prosody_and_temporal(
    samples: np.ndarray,
    sr: int,
    syllable_count: Optional[int] = None,
    phoneme_count: Optional[int] = None,
    pause_min_ms: float = 60.0,
) -> ProsodyTemporalResult:
    """Compute temporal structure, pauses, speech rate, F0 contour, HNR, and spectral centroid."""
    if len(samples) == 0 or sr <= 0:
        return ProsodyTemporalResult()

    arr = np.asarray(samples, dtype=np.float32)
    total_dur = len(arr) / float(sr)
    rms = float(np.sqrt(np.mean(arr * arr)))
    peak = float(np.max(np.abs(arr)))
    dbfs = float(20.0 * np.log10(max(rms, 1e-7)))

    # Active speech vs internal pauses using 20ms frames / 10ms hop
    frame_len = max(64, int(sr * 0.02))
    hop_len = max(32, int(sr * 0.01))
    hop_sec = hop_len / float(sr)

    active_flags: list[bool] = []
    centroids: list[float] = []
    silence_thresh = max(1e-4, peak * 0.04)

    for start in range(0, max(1, len(arr) - frame_len + 1), hop_len):
        seg = arr[start : start + frame_len]
        if len(seg) == 0:
            continue
        f_rms = float(np.sqrt(np.mean(seg * seg)))
        is_act = f_rms >= silence_thresh
        active_flags.append(is_act)
        if is_act:
            win = seg * np.hanning(len(seg))
            mag = np.abs(np.fft.rfft(win))
            freqs = np.fft.rfftfreq(len(seg), d=1.0 / sr)
            denom = float(np.sum(mag))
            if denom > 1e-9:
                centroids.append(float(np.sum(freqs * mag) / denom))

    active_indices = [i for i, flag in enumerate(active_flags) if flag]
    pauses: list[PauseInterval] = []
    active_speech_sec = 0.0

    if active_indices:
        first_act = active_indices[0]
        last_act = active_indices[-1]
        active_speech_sec = sum(1 for f in active_flags if f) * hop_sec

        # Internal pauses only (between first and last active speech frame)
        in_pause = False
        pause_start_idx = 0
        for idx in range(first_act, last_act + 1):
            if not active_flags[idx] and not in_pause:
                in_pause = True
                pause_start_idx = idx
            elif active_flags[idx] and in_pause:
                in_pause = False
                dur_ms = (idx - pause_start_idx) * hop_sec * 1000.0
                if dur_ms >= pause_min_ms:
                    s_t = round(pause_start_idx * hop_sec, 4)
                    e_t = round(idx * hop_sec, 4)
                    pauses.append(PauseInterval(start_sec=s_t, end_sec=e_t, duration_sec=round(e_t - s_t, 4)))

    total_pause_sec = round(sum(p.duration_sec for p in pauses), 4)

    times, f0_contour, hnr_db = extract_f0_contour(arr, sr)
    voiced_f0 = [f for f in f0_contour if f > 0.0]
    voiced_fraction = len(voiced_f0) / max(len(f0_contour), 1) if f0_contour else 0.0

    if voiced_f0:
        f0_med = float(np.median(voiced_f0))
        q75, q25 = np.percentile(voiced_f0, [75, 25])
        f0_iqr = float(q75 - q25)
        f0_min = float(np.min(voiced_f0))
        f0_max = float(np.max(voiced_f0))
    else:
        f0_med = f0_iqr = f0_min = f0_max = 0.0

    denom_rate = max(active_speech_sec, total_dur * 0.25, 1e-4) if active_speech_sec > 0 else 0.0
    syl_rate = round(syllable_count / denom_rate, 3) if (syllable_count and denom_rate > 0) else None
    pho_rate = round(phoneme_count / denom_rate, 3) if (phoneme_count and denom_rate > 0) else None

    return ProsodyTemporalResult(
        total_duration_sec=round(total_dur, 4),
        active_speech_sec=round(active_speech_sec, 4),
        total_pause_sec=total_pause_sec,
        pause_count=len(pauses),
        pauses=pauses,
        speech_rate_syllables_per_sec=syl_rate,
        speech_rate_phonemes_per_sec=pho_rate,
        f0_times_sec=times,
        f0_contour_hz=f0_contour,
        f0_median_hz=round(f0_med, 2),
        f0_iqr_hz=round(f0_iqr, 2),
        f0_min_hz=round(f0_min, 2),
        f0_max_hz=round(f0_max, 2),
        voiced_fraction=round(voiced_fraction, 4),
        hnr_db=hnr_db,
        spectral_centroid_hz=round(float(np.mean(centroids)), 1) if centroids else 0.0,
        rms=round(rms, 6),
        peak=round(peak, 6),
        dbfs=round(dbfs, 2),
    )

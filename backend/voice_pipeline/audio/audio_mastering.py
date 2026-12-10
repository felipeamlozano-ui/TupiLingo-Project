"""Deterministic 16 kHz mono float32 Studio v2 audio mastering DSP."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Optional

import numpy as np
import soundfile as sf
from scipy import signal

TARGET_SAMPLE_RATE = 16000
TARGET_LUFS = -20.0
STUDIO_V2_MASTERING_VERSION = "studio_v2"
TRUE_PEAK_LIMIT_DBTP = -1.0
HPF_CUTOFF_HZ = 80.0
HPF_ORDER = 4
EQ_CLAMP_DB = 2.5
DEESSER_LOW_HZ = 4500.0
DEESSER_HIGH_HZ = 7500.0
DEESSER_MAX_REDUCTION_DB = 3.0
FADE_IN_MS = 10.0
FADE_OUT_MS = 15.0
EDGE_SILENCE_PAD_MS = 50.0
TRAILING_POST_SPEECH_PAD_MS = 135.0
SHORT_CLIP_MIN_SEC = 0.5

STFT_N_FFT = 1024
STFT_HOP_LENGTH = 256

_DEFAULT_NAVARRO_DIR = (
    Path(__file__).resolve().parents[1] / "data" / "dataset" / "real" / "navarro"
)
_DEFAULT_LTAS_PROFILE_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "navarro_ltas_profile.json"
)


def _to_mono_16k_float64(samples: np.ndarray, orig_sr: int) -> np.ndarray:
    """Convert waveform to finite mono 16 kHz float64."""
    x = np.asarray(samples, dtype=np.float64)
    if x.ndim > 1:
        x = np.mean(x, axis=-1 if x.shape[-1] <= 8 else 0)
    x = x.reshape(-1)
    if x.size == 0:
        return x
    if not np.all(np.isfinite(x)):
        raise ValueError("Audio waveform contains NaN or Inf values.")
    if orig_sr != TARGET_SAMPLE_RATE and orig_sr > 0:
        g = math.gcd(int(orig_sr), TARGET_SAMPLE_RATE)
        up = TARGET_SAMPLE_RATE // g
        down = int(orig_sr) // g
        x = signal.resample_poly(x, up, down)
    return x


def _bs1770_k_weight_coeffs(sample_rate: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return ITU-R BS.1770-4 Stage 1 (high-shelf) & Stage 2 (RLB high-pass) biquads."""
    fs = float(sample_rate)
    # Stage 1: +4 dB high-shelf pre-filter (~1681.97 Hz)
    f0 = min(1681.974450955533, 0.42 * fs)
    g_db = 3.999843853973347
    q = 0.7071752369554196
    k = math.tan(math.pi * f0 / fs)
    vh = 10.0 ** (g_db / 20.0)
    vb = vh ** 0.4996667741545416
    a0 = 1.0 + k / q + k * k
    b1 = np.array(
        [(vh + vb * k / q + k * k) / a0, 2.0 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0],
        dtype=np.float64,
    )
    a1 = np.array(
        [1.0, 2.0 * (k * k - 1.0) / a0, (1.0 - k / q + k * k) / a0],
        dtype=np.float64,
    )

    # Stage 2: Revised Low-frequency B-weighting (RLB) high-pass (~38.14 Hz)
    f0_rlb = min(38.13547087602444, 0.40 * fs)
    q_rlb = 0.5003270373238773
    k_rlb = math.tan(math.pi * f0_rlb / fs)
    a0_rlb = 1.0 + k_rlb / q_rlb + k_rlb * k_rlb
    b2 = np.array([1.0 / a0_rlb, -2.0 / a0_rlb, 1.0 / a0_rlb], dtype=np.float64)
    a2 = np.array(
        [1.0, 2.0 * (k_rlb * k_rlb - 1.0) / a0_rlb, (1.0 - k_rlb / q_rlb + k_rlb * k_rlb) / a0_rlb],
        dtype=np.float64,
    )
    return b1, a1, b2, a2


def measure_integrated_lufs(samples: np.ndarray, sample_rate: int = TARGET_SAMPLE_RATE) -> float:
    """Measure ITU-R BS.1770-4 K-weighted integrated loudness (LUFS) without pyloudnorm."""
    x = np.asarray(samples, dtype=np.float64).reshape(-1)
    if x.size == 0 or sample_rate <= 0:
        return -120.0
    if not np.all(np.isfinite(x)):
        raise ValueError("Audio waveform contains NaN or Inf values.")
    if float(np.sqrt(np.mean(x * x))) <= 1e-10:
        return -120.0

    b1, a1, b2, a2 = _bs1770_k_weight_coeffs(sample_rate)
    y = signal.lfilter(b1, a1, x)
    y = signal.lfilter(b2, a2, y)

    block_len = max(1, int(round(0.400 * sample_rate)))
    step_len = max(1, int(round(0.100 * sample_rate)))
    if len(y) < block_len:
        mean_sq = float(np.mean(y * y))
        return float(max(-120.0, -0.691 + 10.0 * math.log10(max(mean_sq, 1e-12))))

    starts = range(0, len(y) - block_len + 1, step_len)
    block_energies = np.array([float(np.mean(y[s : s + block_len] ** 2)) for s in starts], dtype=np.float64)
    block_lufs = -0.691 + 10.0 * np.log10(np.maximum(block_energies, 1e-12))
    abs_mask = block_lufs > -70.0
    if not np.any(abs_mask):
        mean_sq = float(np.mean(y * y))
        return float(max(-120.0, -0.691 + 10.0 * math.log10(max(mean_sq, 1e-12))))

    abs_mean = float(np.mean(block_energies[abs_mask]))
    rel_thresh = -0.691 + 10.0 * math.log10(max(abs_mean, 1e-12)) - 10.0
    rel_mask = abs_mask & (block_lufs > rel_thresh)
    if not np.any(rel_mask):
        return float(max(-120.0, -0.691 + 10.0 * math.log10(max(abs_mean, 1e-12))))

    gated_energy = float(np.mean(block_energies[rel_mask]))
    return float(max(-120.0, -0.691 + 10.0 * math.log10(max(gated_energy, 1e-12))))


def measure_true_peak_dbtp(samples: np.ndarray, oversample: int = 4) -> float:
    """Estimate inter-sample True Peak in dBTP via polyphase oversampling."""
    x = np.asarray(samples, dtype=np.float64).reshape(-1)
    if x.size == 0:
        return -120.0
    peak_raw = float(np.max(np.abs(x)))
    if oversample > 1 and x.size >= 8:
        up = signal.resample_poly(x, oversample, 1)
        peak = max(peak_raw, float(np.max(np.abs(up))))
    else:
        peak = peak_raw
    return float(20.0 * math.log10(max(peak, 1e-12)))


def _compute_active_ltas_db(x: np.ndarray, sr: int = TARGET_SAMPLE_RATE) -> tuple[np.ndarray, np.ndarray]:
    """Compute speech-normalized LTAS (dB) over active frames using 16 kHz STFT."""
    freqs, _, zxx = signal.stft(
        x,
        fs=sr,
        window="hann",
        nperseg=STFT_N_FFT,
        noverlap=STFT_N_FFT - STFT_HOP_LENGTH,
        boundary="zeros",
        padded=True,
    )
    power = np.abs(zxx) ** 2
    frame_energy = np.sum(power, axis=0)
    peak_e = float(np.max(frame_energy)) if frame_energy.size else 0.0
    active_mask = frame_energy >= max(1e-12, peak_e * 10.0 ** (-35.0 / 10.0))
    if not np.any(active_mask):
        active_mask = np.ones_like(frame_energy, dtype=bool)
    mean_power = np.mean(power[:, active_mask], axis=1)
    ltas_db = 10.0 * np.log10(np.maximum(mean_power, 1e-12))

    # Normalize relative to 200-4000 Hz speech band mean so EQ matching is level-invariant.
    speech_band = (freqs >= 200.0) & (freqs <= 4000.0)
    ref_level = float(np.mean(ltas_db[speech_band])) if np.any(speech_band) else float(np.mean(ltas_db))
    return freqs, ltas_db - ref_level


def build_navarro_ltas_profile(
    navarro_dir: Optional[Path | str] = None,
    output_path: Optional[Path | str] = None,
    max_files: int = 64,
) -> dict[str, Any]:
    """Build and optionally save Navarro 64-recording LTAS profile JSON."""
    src_dir = Path(navarro_dir) if navarro_dir is not None else _DEFAULT_NAVARRO_DIR
    wav_files = sorted(src_dir.rglob("*.wav"))[:max_files]
    if not wav_files:
        raise FileNotFoundError(f"No Navarro WAV files found in {src_dir}")

    ltas_list: list[np.ndarray] = []
    harshness_ratios_db: list[float] = []
    freqs_ref: Optional[np.ndarray] = None

    sos_hpf = signal.butter(HPF_ORDER, HPF_CUTOFF_HZ, btype="highpass", fs=TARGET_SAMPLE_RATE, output="sos")
    for wav_path in wav_files:
        data, sr = sf.read(str(wav_path), dtype="float64")
        x = _to_mono_16k_float64(data, sr)
        if x.size < STFT_N_FFT:
            continue
        x = x - float(np.mean(x))
        x = signal.sosfilt(sos_hpf, x)
        freqs, ltas_norm = _compute_active_ltas_db(x, TARGET_SAMPLE_RATE)
        freqs_ref = freqs
        ltas_list.append(ltas_norm)

        # Compute 4.5-7.5 kHz vs 500-2500 Hz ratio for de-esser threshold
        lin_pow = 10.0 ** (ltas_norm / 10.0)
        e_harsh = float(np.sum(lin_pow[(freqs >= DEESSER_LOW_HZ) & (freqs <= DEESSER_HIGH_HZ)]))
        e_mid = float(np.sum(lin_pow[(freqs >= 500.0) & (freqs <= 2500.0)]))
        harshness_ratios_db.append(10.0 * math.log10(max(e_harsh, 1e-12) / max(e_mid, 1e-12)))

    if not ltas_list or freqs_ref is None:
        raise ValueError(f"No valid audio segments >= {STFT_N_FFT} samples in {src_dir}")

    stack = np.vstack(ltas_list)
    profile: dict[str, Any] = {
        "sample_rate": TARGET_SAMPLE_RATE,
        "n_fft": STFT_N_FFT,
        "hop_length": STFT_HOP_LENGTH,
        "num_recordings": len(ltas_list),
        "freqs_hz": [round(float(f), 4) for f in freqs_ref],
        "mean_ltas_db": [round(float(v), 4) for v in np.mean(stack, axis=0)],
        "std_ltas_db": [round(float(v), 4) for v in np.std(stack, axis=0)],
        "harshness_band_ratio_mean_db": round(float(np.mean(harshness_ratios_db)), 4),
        "harshness_band_ratio_p75_db": round(float(np.percentile(harshness_ratios_db, 75)), 4),
    }

    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    return profile


def load_navarro_ltas_profile(
    profile_path: Optional[Path | str] = None,
    navarro_dir: Optional[Path | str] = None,
) -> Optional[dict[str, Any]]:
    """Load cached Navarro LTAS profile JSON or build it if Navarro WAVs exist."""
    path = Path(profile_path) if profile_path is not None else _DEFAULT_LTAS_PROFILE_PATH
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    src_dir = Path(navarro_dir) if navarro_dir is not None else _DEFAULT_NAVARRO_DIR
    if src_dir.exists() and any(src_dir.rglob("*.wav")):
        return build_navarro_ltas_profile(navarro_dir=src_dir, output_path=path)
    return None


def _smooth_gaussian_1d(arr: np.ndarray, sigma_bins: float = 3.0) -> np.ndarray:
    """Apply deterministic Gaussian smoothing across frequency bins."""
    radius = int(math.ceil(3.0 * sigma_bins))
    offsets = np.arange(-radius, radius + 1, dtype=np.float64)
    kernel = np.exp(-0.5 * (offsets / sigma_bins) ** 2)
    kernel /= np.sum(kernel)
    padded = np.pad(arr, radius, mode="edge")
    return np.convolve(padded, kernel, mode="valid")


def _apply_smoothed_eq_matching(
    x: np.ndarray,
    navarro_profile: Optional[dict[str, Any]],
    sr: int = TARGET_SAMPLE_RATE,
    clamp_db: float = EQ_CLAMP_DB,
) -> tuple[np.ndarray, dict[str, float]]:
    """Apply smoothed LTAS EQ match clamped strictly to +-2.5 dB to protect F1/F2/F3."""
    if x.size < STFT_N_FFT:
        return x, {"boxiness_eq_delta_db": 0.0, "max_eq_abs_db": 0.0}

    freqs, input_ltas = _compute_active_ltas_db(x, sr)
    if navarro_profile is not None and len(navarro_profile.get("mean_ltas_db", [])) == len(freqs):
        target_ltas = np.asarray(navarro_profile["mean_ltas_db"], dtype=np.float64)
        raw_delta = target_ltas - input_ltas
    else:
        # Fallback: gently tame 250-400 Hz boxiness only if it exceeds 500-2500 Hz by >3 dB
        raw_delta = np.zeros_like(freqs)
        boxy_mask = (freqs >= 250.0) & (freqs <= 400.0)
        mid_mask = (freqs >= 500.0) & (freqs <= 2500.0)
        excess = float(np.mean(input_ltas[boxy_mask])) - float(np.mean(input_ltas[mid_mask]))
        if excess > 3.0:
            raw_delta[boxy_mask] = -(excess - 3.0)

    smoothed_delta = _smooth_gaussian_1d(raw_delta, sigma_bins=3.5)

    # Taper smoothly to 0 dB below 90 Hz (already HPF'd) and above 7500 Hz
    taper = np.ones_like(freqs)
    low_taper = (freqs >= 60.0) & (freqs < 120.0)
    taper[freqs < 60.0] = 0.0
    taper[low_taper] = 0.5 * (1.0 - np.cos(math.pi * (freqs[low_taper] - 60.0) / 60.0))
    high_taper = freqs > 7200.0
    taper[high_taper] = np.clip((8000.0 - freqs[high_taper]) / 800.0, 0.0, 1.0)

    eq_db = np.clip(smoothed_delta * taper, -clamp_db, clamp_db)
    gain_curve = 10.0 ** (eq_db / 20.0)

    # Apply via zero-phase STFT overlap-add (preserves temporal alignment & glottal stops)
    _, _, zxx = signal.stft(
        x,
        fs=sr,
        window="hann",
        nperseg=STFT_N_FFT,
        noverlap=STFT_N_FFT - STFT_HOP_LENGTH,
        boundary="zeros",
        padded=True,
    )
    zxx_eq = zxx * gain_curve[:, None]
    _, y = signal.istft(
        zxx_eq,
        fs=sr,
        window="hann",
        nperseg=STFT_N_FFT,
        noverlap=STFT_N_FFT - STFT_HOP_LENGTH,
        boundary="zeros",
    )
    y = y[: len(x)]
    boxy_bins = (freqs >= 250.0) & (freqs <= 400.0)
    return y, {
        "boxiness_eq_delta_db": round(float(np.mean(eq_db[boxy_bins])), 4),
        "max_eq_abs_db": round(float(np.max(np.abs(eq_db))), 4),
    }


def _apply_soft_deesser(
    x: np.ndarray,
    navarro_profile: Optional[dict[str, Any]],
    sr: int = TARGET_SAMPLE_RATE,
    max_reduction_db: float = DEESSER_MAX_REDUCTION_DB,
) -> tuple[np.ndarray, float]:
    """Soft dynamic damping on 4.5-7.5 kHz (max 3.0 dB reduction when exceeding Navarro threshold)."""
    if x.size < 64:
        return x, 0.0

    sos_harsh = signal.butter(
        4, [DEESSER_LOW_HZ, DEESSER_HIGH_HZ], btype="bandpass", fs=sr, output="sos"
    )
    sos_mid = signal.butter(4, [500.0, 2500.0], btype="bandpass", fs=sr, output="sos")

    harsh_band = signal.sosfilt(sos_harsh, x)
    mid_band = signal.sosfilt(sos_mid, x)

    # 20 ms moving-RMS envelopes
    win_len = max(1, int(round(0.020 * sr)))
    kernel = np.ones(win_len, dtype=np.float64) / float(win_len)
    harsh_rms = np.sqrt(np.maximum(np.convolve(harsh_band * harsh_band, kernel, mode="same"), 1e-16))
    mid_rms = np.sqrt(np.maximum(np.convolve(mid_band * mid_band, kernel, mode="same"), 1e-16))

    # Navarro 4.5-7.5 kHz vs 500-2500 Hz threshold (default -14 dB if no profile)
    thresh_db = -14.0
    if navarro_profile is not None and "harshness_band_ratio_p75_db" in navarro_profile:
        thresh_db = float(navarro_profile["harshness_band_ratio_p75_db"]) + 1.5

    ratio_db = 20.0 * np.log10(harsh_rms / np.maximum(mid_rms, 1e-8))
    excess_db = np.maximum(0.0, ratio_db - thresh_db)

    # Soft-knee 2:1 ratio, strictly clamped to max_reduction_db (e.g. 3.0 dB)
    reduction_db = np.minimum(max_reduction_db, 0.5 * excess_db)
    # Only engage on audible frames (avoid boosting/modulating silence)
    audible = harsh_rms > 1e-5
    reduction_db = np.where(audible, reduction_db, 0.0)

    gain = 10.0 ** (-reduction_db / 20.0)
    y = x - (1.0 - gain) * harsh_band
    return y, round(float(np.max(reduction_db)), 4)


def _apply_true_peak_limiter(
    x: np.ndarray,
    limit_dbtp: float = TRUE_PEAK_LIMIT_DBTP,
    sr: int = TARGET_SAMPLE_RATE,
) -> np.ndarray:
    """Smooth lookahead True Peak limiter keeping 4x oversampled peak <= limit_dbtp."""
    if x.size == 0:
        return x
    target_lin = 10.0 ** (limit_dbtp / 20.0) * 0.995  # tiny safety margin under -1.0 dBTP
    tp_db = measure_true_peak_dbtp(x, oversample=4)
    if tp_db <= limit_dbtp:
        return x

    # Compute sample-level needed gain with 5 ms attack / 40 ms release smoothing
    abs_x = np.abs(x)
    # Estimate oversampled local peak envelope using max-filter over 3-sample neighborhood
    padded = np.pad(abs_x, 1, mode="edge")
    local_peak = np.maximum.reduce([padded[:-2], padded[1:-1], padded[2:]])
    # Scale slightly to account for inter-sample peaks
    os_peak_ratio = (10.0 ** (tp_db / 20.0)) / max(float(np.max(abs_x)), 1e-12)
    est_peak = local_peak * max(1.0, os_peak_ratio)

    desired_gain = np.minimum(1.0, target_lin / np.maximum(est_peak, 1e-12))
    # Smooth gain envelope (bidirectional lookahead minimum + release)
    lookahead = max(1, int(round(0.005 * sr)))
    win = np.ones(lookahead, dtype=np.float64) / float(lookahead)
    smooth_gain = np.minimum(desired_gain, np.convolve(desired_gain, win, mode="same"))
    y = x * smooth_gain

    # Final exact true-peak ceiling guarantee
    final_tp_db = measure_true_peak_dbtp(y, oversample=4)
    if final_tp_db > limit_dbtp:
        y = y * (target_lin / (10.0 ** (final_tp_db / 20.0)))
    return y


def _condition_edges(
    x: np.ndarray,
    sr: int = TARGET_SAMPLE_RATE,
    fade_in_ms: float = FADE_IN_MS,
    fade_out_ms: float = FADE_OUT_MS,
    pad_ms: float = EDGE_SILENCE_PAD_MS,
    trailing_post_speech_pad_ms: float = TRAILING_POST_SPEECH_PAD_MS,
) -> np.ndarray:
    """Trim outer dead silence, preserve 120-150 ms post-speech tail before fade-out, and pad >=50 ms silence."""
    if x.size == 0:
        return x
    peak = float(np.max(np.abs(x)))
    if peak <= 1e-8:
        pad_n = int(round((pad_ms / 1000.0) * sr))
        return np.zeros(max(x.size, 2 * pad_n), dtype=np.float64)

    # Trim only outer dead silence (< -55 dB of peak), preserving all internal pauses/glottal stops
    thresh = peak * (10.0 ** (-55.0 / 20.0))
    active = np.where(np.abs(x) >= thresh)[0]
    trailing_n = max(0, int(round((trailing_post_speech_pad_ms / 1000.0) * sr)))
    if active.size == 0:
        core = np.concatenate([x.copy(), np.zeros(trailing_n, dtype=np.float64)])
    else:
        margin = int(round(0.005 * sr))
        start = max(0, int(active[0]) - margin)
        speech_end = min(len(x), int(active[-1]) + 1 + margin)
        # Preserve up to trailing_n samples of natural tail (e.g. glottal release) and zero-pad remainder
        avail_tail = x[speech_end : speech_end + trailing_n]
        if len(avail_tail) < trailing_n:
            tail_buf = np.concatenate(
                [avail_tail.copy(), np.zeros(trailing_n - len(avail_tail), dtype=np.float64)]
            )
        else:
            tail_buf = avail_tail.copy()
        core = np.concatenate([x[start:speech_end].copy(), tail_buf])

    n_in = min(len(core), int(round((fade_in_ms / 1000.0) * sr)))
    if n_in > 1:
        t_in = np.linspace(0.0, math.pi, n_in, endpoint=True)
        core[:n_in] *= 0.5 * (1.0 - np.cos(t_in))

    n_out = min(len(core), int(round((fade_out_ms / 1000.0) * sr)))
    if n_out > 1:
        t_out = np.linspace(0.0, math.pi, n_out, endpoint=True)
        core[-n_out:] *= 0.5 * (1.0 + np.cos(t_out))

    pad_n = int(round((pad_ms / 1000.0) * sr))
    pad = np.zeros(pad_n, dtype=np.float64)
    return np.concatenate([pad, core, pad])


def is_already_mastered(
    metadata: Optional[dict[str, Any]] = None,
    *,
    audio_path: Optional[Path | str] = None,
    version: str = STUDIO_V2_MASTERING_VERSION,
) -> bool:
    """Return True if metadata or a sibling JSON sidecar marks the audio as already mastered."""
    if isinstance(metadata, dict):
        meta_ver = metadata.get("mastering_version")
        if meta_ver == version:
            return True
        if metadata.get("studio_v2_mastered") is True and meta_ver in (None, version):
            return True
        dsp_stats = metadata.get("dsp_stats")
        if isinstance(dsp_stats, dict) and is_already_mastered(dsp_stats, version=version):
            return True

    if audio_path is not None:
        sidecar = Path(audio_path).with_suffix(".json")
        if sidecar.is_file():
            try:
                loaded = json.loads(sidecar.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                loaded = None
            if isinstance(loaded, dict) and is_already_mastered(loaded, version=version):
                return True

    return False


def master_waveform(
    samples: np.ndarray,
    sample_rate: int = TARGET_SAMPLE_RATE,
    *,
    navarro_profile: Optional[dict[str, Any]] = None,
    target_lufs: float = TARGET_LUFS,
    true_peak_limit_dbtp: float = TRUE_PEAK_LIMIT_DBTP,
    pad_ms: float = EDGE_SILENCE_PAD_MS,
    trailing_post_speech_pad_ms: float = TRAILING_POST_SPEECH_PAD_MS,
    source_metadata: Optional[dict[str, Any]] = None,
    allow_remaster: bool = False,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Apply full deterministic Studio v2 mastering chain and return (float32_16k, metadata)."""
    if not allow_remaster and is_already_mastered(source_metadata):
        raise ValueError(
            f"Refusing double mastering: source metadata is already mastered with "
            f"{STUDIO_V2_MASTERING_VERSION}. Provide raw unmastered source."
        )
    x = _to_mono_16k_float64(samples, sample_rate)
    if x.size == 0:
        return np.zeros(0, dtype=np.float32), {
            "sample_rate": TARGET_SAMPLE_RATE,
            "lufs": -120.0,
            "true_peak_dbtp": -120.0,
            "short_clip_fallback": False,
            "studio_v2_mastered": True,
            "mastering_version": STUDIO_V2_MASTERING_VERSION,
        }

    is_short_clip = len(x) < int(round(SHORT_CLIP_MIN_SEC * TARGET_SAMPLE_RATE))

    # 1. DC offset removal + 4th-order Butterworth SOS HPF at 80 Hz
    x = x - float(np.mean(x))
    sos_hpf = signal.butter(HPF_ORDER, HPF_CUTOFF_HZ, btype="highpass", fs=TARGET_SAMPLE_RATE, output="sos")
    x = signal.sosfilt(sos_hpf, x)

    # 2. Smoothed Navarro LTAS EQ matching strictly clamped to +-2.5 dB
    if navarro_profile is None:
        navarro_profile = load_navarro_ltas_profile()
    x, eq_meta = _apply_smoothed_eq_matching(x, navarro_profile, sr=TARGET_SAMPLE_RATE)

    # 3. Soft dynamic de-esser on 4.5-7.5 kHz (max 3.0 dB)
    x, deesser_max_red_db = _apply_soft_deesser(x, navarro_profile, sr=TARGET_SAMPLE_RATE)

    # 4. Edge conditioning (10 ms fade-in, 120-150 ms post-speech tail before 15 ms fade-out, >=50 ms silence pad)
    x = _condition_edges(
        x,
        sr=TARGET_SAMPLE_RATE,
        pad_ms=max(EDGE_SILENCE_PAD_MS, pad_ms),
        trailing_post_speech_pad_ms=trailing_post_speech_pad_ms,
    )

    # 5. Loudness normalization (-20.0 LUFS) with safe short-clip (< 0.5s) RMS fallback + True Peak limiter
    if is_short_clip or len(x) < int(round(SHORT_CLIP_MIN_SEC * TARGET_SAMPLE_RATE)):
        peak = float(np.max(np.abs(x))) if x.size else 0.0
        if peak > 1e-8:
            active_thresh = peak * (10.0 ** (-35.0 / 20.0))
            active_samples = x[np.abs(x) >= active_thresh]
            if active_samples.size == 0:
                active_samples = x
            rms = float(np.sqrt(np.mean(active_samples * active_samples)))
            if rms > 1e-9:
                rms_db = 20.0 * math.log10(rms)
                gain_db = float(np.clip(target_lufs - rms_db, -36.0, 36.0))
                x = x * (10.0 ** (gain_db / 20.0))
                x = _apply_true_peak_limiter(x, limit_dbtp=true_peak_limit_dbtp, sr=TARGET_SAMPLE_RATE)
    else:
        lufs_before = measure_integrated_lufs(x, TARGET_SAMPLE_RATE)
        if math.isfinite(lufs_before) and lufs_before > -90.0:
            gain_db = float(np.clip(target_lufs - lufs_before, -36.0, 36.0))
            x = x * (10.0 ** (gain_db / 20.0))
            x = _apply_true_peak_limiter(x, limit_dbtp=true_peak_limit_dbtp, sr=TARGET_SAMPLE_RATE)
            # One bounded trim pass if limiter pushed LUFS slightly below target with available headroom
            lufs_mid = measure_integrated_lufs(x, TARGET_SAMPLE_RATE)
            tp_mid = measure_true_peak_dbtp(x, oversample=4)
            headroom_db = true_peak_limit_dbtp - tp_mid
            if math.isfinite(lufs_mid) and lufs_mid > -90.0 and abs(target_lufs - lufs_mid) > 0.15 and headroom_db > 0.05:
                trim_db = min(headroom_db - 0.02, target_lufs - lufs_mid)
                if trim_db > 0.0 or target_lufs < lufs_mid:
                    x = x * (10.0 ** (trim_db / 20.0))
                    x = _apply_true_peak_limiter(x, limit_dbtp=true_peak_limit_dbtp, sr=TARGET_SAMPLE_RATE)

    if not np.all(np.isfinite(x)):
        x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)

    out = np.asarray(x, dtype=np.float32)
    final_lufs = measure_integrated_lufs(out, TARGET_SAMPLE_RATE)
    final_tp = measure_true_peak_dbtp(out, oversample=4)
    return out, {
        "sample_rate": TARGET_SAMPLE_RATE,
        "lufs": round(final_lufs if math.isfinite(final_lufs) else -120.0, 3),
        "true_peak_dbtp": round(final_tp if math.isfinite(final_tp) else -120.0, 3),
        "boxiness_eq_delta_db": eq_meta["boxiness_eq_delta_db"],
        "max_eq_abs_db": eq_meta["max_eq_abs_db"],
        "deesser_max_reduction_db": deesser_max_red_db,
        "edge_silence_pad_ms": max(EDGE_SILENCE_PAD_MS, pad_ms),
        "trailing_post_speech_pad_ms": trailing_post_speech_pad_ms,
        "short_clip_fallback": bool(is_short_clip),
        "studio_v2_mastered": True,
        "mastering_version": STUDIO_V2_MASTERING_VERSION,
    }


def master_audio_file(
    input_path: Path | str,
    output_path: Path | str,
    *,
    navarro_profile: Optional[dict[str, Any]] = None,
    target_lufs: float = TARGET_LUFS,
    source_metadata: Optional[dict[str, Any]] = None,
    allow_remaster: bool = False,
) -> dict[str, Any]:
    """Read WAV/FLAC, apply Studio v2 mastering, and write 16 kHz mono PCM_16 WAV."""
    src = Path(input_path)
    dst = Path(output_path)
    if not allow_remaster and is_already_mastered(source_metadata, audio_path=src):
        raise ValueError(
            f"Refusing double mastering for {src}: audio/metadata is already mastered with "
            f"{STUDIO_V2_MASTERING_VERSION}. Provide raw unmastered source."
        )
    samples, sr = sf.read(str(src), dtype="float64")
    mastered, meta = master_waveform(
        samples,
        sr,
        navarro_profile=navarro_profile,
        target_lufs=target_lufs,
        source_metadata=source_metadata,
        allow_remaster=allow_remaster,
    )
    dst.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(dst), mastered, TARGET_SAMPLE_RATE, subtype="PCM_16")
    meta["input_path"] = str(src)
    meta["output_path"] = str(dst)
    meta["subtype"] = "PCM_16"
    return meta

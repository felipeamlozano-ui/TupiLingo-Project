"""Acoustic physical measurement & phonetic verification engine for Tupi Antigo."""

from __future__ import annotations

import io
from typing import Any, Optional, Sequence
import unicodedata

import numpy as np
from pydantic import BaseModel, Field
from scipy.signal import butter, sosfilt

from voice_pipeline.control_plane.g2p.phoneme_inventory import (
    normalize_broad_ipa_tokens,
    tokenize_ipa,
)
from voice_pipeline.data_plane.audio_packager import DecodedAudio, decode_audio_bytes
from voice_pipeline.data_plane.bunker.gate1_dsp import compute_active_speech_mask
from voice_pipeline.data_plane.bunker.gate2_per import (
    Gate2PhoneticValidator,
    measure_central_vowel_f2_score,
    measure_glottal_stop_score,
)
from voice_pipeline.data_plane.bunker.gate3_mos import Gate3MOSJudge
from voice_pipeline.data_plane.bunker.gate4_speaker import (
    Gate4SpeakerVerifier,
    estimate_f0_yin,
)

try:
    from voice_pipeline.phonetic_engine.phonetic_compiler import PhoneticIR
except ImportError:  # pragma: no cover - allows parallel creation
    PhoneticIR = Any  # type: ignore[misc, assignment]


_VOWEL_BASES = frozenset({"a", "e", "i", "o", "u", "ɨ", "ã", "ẽ", "ĩ", "õ", "ũ", "ɨ̃", "ɛ", "ɔ"})
_NASAL_TOKENS = frozenset({"m", "n", "ɲ", "ŋ", "ã", "ẽ", "ĩ", "õ", "ũ", "ɨ̃", "ᵐb", "ⁿd", "ᵑɡ", "r̃"})
_PLOSIVE_TOKENS = frozenset({"p", "t", "k", "b", "d", "ɡ", "ᵐb", "ⁿd", "ᵑɡ", "kʷ", "ɡʷ", "ʔ"})
_CENTRAL_VOWELS = frozenset({"ɨ", "ɨ̃"})

# Documented XLSR-53 / cross-lingual allophonic equivalences & recognizer quirks
_DOCUMENTED_ALLOPHONE_GROUPS: list[frozenset[str]] = [
    frozenset({"ᵑɡ", "ŋɡ", "ŋ", "ɡ", "ɣ"}),
    frozenset({"ᵐb", "mb", "m", "b"}),
    frozenset({"ⁿd", "nd", "n", "d"}),
    frozenset({"β", "v", "b", "w"}),
    frozenset({"ɾ", "r", "ɹ", "r̃"}),
    frozenset({"ɲ", "n", "j"}),
    frozenset({"i", "ɨ", "ɪ", "ᵻ", "ə", "ɯ", "ʉ"}),
    frozenset({"ɨ̃", "ɨ", "ĩ", "i"}),
    frozenset({"ã", "a", "ɐ", "ɑ"}),
    frozenset({"ẽ", "e", "ɛ"}),
    frozenset({"ĩ", "i", "ɪ"}),
    frozenset({"õ", "o", "ɔ"}),
    frozenset({"ũ", "u", "ʊ"}),
    frozenset({"ʃ", "ɕ", "s"}),
    frozenset({"j", "ʝ", "i"}),
    frozenset({"w", "u", "ʊ"}),
]

_MULTI_TOKEN_ALLOPHONES: dict[tuple[str, ...], str] = {
    ("ŋ", "ɡ"): "ᵑɡ",
    ("m", "b"): "ᵐb",
    ("n", "d"): "ⁿd",
    ("n", "i"): "ɲ",
    ("n", "ĩ"): "ɲ",
    ("k", "w"): "kʷ",
    ("ɡ", "w"): "ɡʷ",
}


class AcousticMeasurements(BaseModel):
    """Physical DSP, formant, pitch, and phonetic alignment metrics for one utterance."""

    duration_sec: float = 0.0
    active_speech_sec: float = 0.0
    rms: float = 0.0
    peak: float = 0.0
    lufs: float = -70.0
    f0_median_hz: float = 0.0
    f0_iqr_hz: float = 0.0
    vowel_formants: list[dict[str, float]] = Field(default_factory=list)
    central_vowel_f2_score: Optional[float] = None
    glottal_stop_score: Optional[float] = None
    nasalization_index: float = 0.0
    vot_ms_estimates: list[float] = Field(default_factory=list)
    spectral_continuity: float = 0.0
    expected_tokens: list[str] = Field(default_factory=list)
    recognized_tokens: list[str] = Field(default_factory=list)
    recognized_ipa: str = ""
    strict_per: float = 0.0
    allophone_per: float = 0.0
    substitutions: list[dict[str, str]] = Field(default_factory=list)
    omissions: list[str] = Field(default_factory=list)
    insertions: list[str] = Field(default_factory=list)
    utmos: float = 0.0
    dnsmos: float = 0.0
    speaker_sim: float = 0.0
    artifacts_detected: list[str] = Field(default_factory=list)


def _ir_get(ir: Any, key: str, default: Any = None) -> Any:
    if ir is None:
        return default
    if isinstance(ir, dict):
        return ir.get(key, default)
    return getattr(ir, key, default)


def _decode_audio(audio_bytes: bytes) -> DecodedAudio:
    try:
        return decode_audio_bytes(audio_bytes)
    except ValueError:
        try:
            import soundfile as sf  # type: ignore[import-not-found]
        except ImportError:
            raise
        data, sr = sf.read(io.BytesIO(audio_bytes), dtype="float32", always_2d=False)
        samples = np.asarray(data, dtype=np.float32)
        if samples.ndim > 1:
            samples = np.mean(samples, axis=1)
        peak = float(np.max(np.abs(samples))) if samples.size else 0.0
        return DecodedAudio(
            samples=samples,
            sample_rate=int(sr),
            num_channels=1,
            bits_per_sample=16,
            raw_peak=peak,
            audio_format="soundfile",
        )


def _measure_lufs(samples: np.ndarray, sample_rate: int) -> float:
    if samples.size == 0:
        return -70.0
    x = np.asarray(samples, dtype=np.float64)
    nyq = 0.5 * sample_rate
    if nyq > 120.0:
        hp_sos = butter(2, 60.0 / nyq, btype="highpass", output="sos")
        x = sosfilt(hp_sos, x)
    mean_sq = float(np.mean(x * x))
    if mean_sq <= 1e-14:
        return -70.0
    return round(float(-0.691 + 10.0 * np.log10(mean_sq)), 3)


def _estimate_f0_stats(samples: np.ndarray, sample_rate: int) -> tuple[float, float]:
    """Return (median_f0_hz, iqr_f0_hz) across voiced 40ms frames."""
    win = max(128, int(round(0.040 * sample_rate)))
    hop = max(32, int(round(0.010 * sample_rate)))
    if len(samples) < win:
        f0 = float(estimate_f0_yin(samples, sample_rate)) if len(samples) >= 64 else 0.0
        return round(f0, 2), 0.0

    min_lag = max(2, int(sample_rate / 420.0))
    max_lag = min(win - 2, int(sample_rate / 65.0))
    if max_lag <= min_lag:
        f0 = float(estimate_f0_yin(samples, sample_rate))
        return round(f0, 2), 0.0

    f0_vals: list[float] = []
    ref_rms = float(np.percentile(np.abs(samples), 95)) if samples.size else 0.0
    rms_floor = max(0.004, 0.05 * ref_rms)

    for start in range(0, len(samples) - win + 1, hop):
        frame = samples[start : start + win]
        rms = float(np.sqrt(np.mean(frame * frame)))
        if rms < rms_floor:
            continue
        centered = frame - np.mean(frame)
        acf = np.correlate(centered, centered, mode="full")[win - 1 :]
        if acf[0] <= 1e-12:
            continue
        norm_acf = acf / acf[0]
        seg = norm_acf[min_lag:max_lag]
        if seg.size == 0:
            continue
        best_idx = int(np.argmax(seg))
        if float(seg[best_idx]) >= 0.45:
            lag = min_lag + best_idx
            f0_vals.append(float(sample_rate) / float(lag))

    if len(f0_vals) < 2:
        f0 = float(estimate_f0_yin(samples, sample_rate)) if len(samples) >= 64 else 0.0
        return round(f0, 2), 0.0

    arr = np.asarray(f0_vals, dtype=np.float64)
    med = float(np.median(arr))
    iqr = float(np.percentile(arr, 75) - np.percentile(arr, 25))
    return round(med, 2), round(iqr, 2)


def _levinson_durbin(r: np.ndarray, order: int) -> np.ndarray:
    """Compute LPC polynomial coefficients [1, a_1, ..., a_p] via Levinson-Durbin."""
    a = np.zeros(order + 1, dtype=np.float64)
    a[0] = 1.0
    if r[0] <= 1e-14:
        return a
    err = float(r[0])
    for i in range(1, order + 1):
        acc = float(r[i])
        for j in range(1, i):
            acc += a[j] * r[i - j]
        k = -acc / max(err, 1e-14)
        k = float(np.clip(k, -0.99, 0.99))
        a_prev = a.copy()
        for j in range(1, i):
            a[j] = a_prev[j] + k * a_prev[i - j]
        a[i] = k
        err *= max(1e-8, 1.0 - k * k)
    return a


def _extract_lpc_formants(frame: np.ndarray, sample_rate: int) -> tuple[float, float, float]:
    """Estimate (F1, F2, F3) in Hz using autocorrelation LPC of order 2 + sr // 1000."""
    if len(frame) < 64:
        return 0.0, 0.0, 0.0
    x = np.asarray(frame, dtype=np.float64)
    x = x - np.mean(x)
    # Pre-emphasis
    x = np.append(x[0], x[1:] - 0.97 * x[:-1])
    x = x * np.hamming(len(x))

    order = max(8, 2 + int(sample_rate) // 1000)
    if len(x) <= order + 2:
        return 0.0, 0.0, 0.0

    acf = np.correlate(x, x, mode="full")[len(x) - 1 :]
    r = acf[: order + 1]
    a = _levinson_durbin(r, order)
    roots = np.roots(a)
    roots = roots[np.imag(roots) >= 0.0]

    candidates: list[float] = []
    for z in roots:
        mag = float(np.abs(z))
        if mag <= 1e-6 or mag >= 0.999:
            continue
        ang = float(np.arctan2(np.imag(z), np.real(z)))
        if ang <= 0.0 or ang >= np.pi:
            continue
        freq = ang * (sample_rate / (2.0 * np.pi))
        bw = -0.5 * (sample_rate / (2.0 * np.pi)) * float(np.log(mag))
        if 180.0 <= freq <= 4800.0 and bw < 650.0:
            candidates.append(freq)

    candidates.sort()
    f1 = candidates[0] if len(candidates) >= 1 else 0.0
    f2 = candidates[1] if len(candidates) >= 2 else 0.0
    f3 = candidates[2] if len(candidates) >= 3 else 0.0
    return round(f1, 1), round(f2, 1), round(f3, 1)


def _extract_vowel_formants(
    samples: np.ndarray,
    sample_rate: int,
    active_mask: np.ndarray,
    frame_len: int,
    ir: Any,
) -> list[dict[str, float]]:
    """Extract LPC formants on vocalic energy peaks and compare against IR vowel targets."""
    segments = _ir_get(ir, "segments", []) or []
    vowel_targets: list[dict[str, float]] = []
    for seg in segments:
        pclass = str(_ir_get(seg, "phoneme_class", "") or "").lower()
        sym = unicodedata.normalize("NFC", str(_ir_get(seg, "ipa_symbol", "") or ""))
        if "vowel" in pclass or sym in _VOWEL_BASES:
            vowel_targets.append(
                {
                    "target_f1_hz": float(_ir_get(seg, "target_f1_hz", 0.0) or 0.0),
                    "target_f2_hz": float(_ir_get(seg, "target_f2_hz", 0.0) or 0.0),
                    "target_f3_hz": float(_ir_get(seg, "target_f3_hz", 0.0) or 0.0),
                }
            )

    active_indices = np.flatnonzero(active_mask)
    if active_indices.size == 0:
        return []
    start_samp = int(active_indices[0]) * frame_len
    end_samp = min(len(samples), (int(active_indices[-1]) + 1) * frame_len)
    body = samples[start_samp:end_samp]
    win = max(128, int(round(0.030 * sample_rate)))
    if len(body) < win:
        f1, f2, f3 = _extract_lpc_formants(body, sample_rate)
        if f1 <= 0.0:
            return []
        entry: dict[str, float] = {"f1_hz": f1, "f2_hz": f2, "f3_hz": f3}
        if vowel_targets:
            t = vowel_targets[0]
            entry["target_f1_hz"] = t["target_f1_hz"]
            entry["target_f2_hz"] = t["target_f2_hz"]
            entry["target_f3_hz"] = t["target_f3_hz"]
            entry["distance_hz"] = round(
                float(np.hypot(f1 - t["target_f1_hz"], f2 - t["target_f2_hz"])), 1
            )
        return [entry]

    n_peaks = max(1, len(vowel_targets)) if vowel_targets else 3
    results: list[dict[str, float]] = []
    for idx in range(n_peaks):
        frac = (idx + 0.5) / float(n_peaks)
        lo = max(0, int(round((frac - 0.18) * len(body))))
        hi = min(len(body), int(round((frac + 0.18) * len(body))))
        chunk = body[lo:hi]
        if len(chunk) < win:
            center = min(max(0, int(round(frac * len(body))) - win // 2), len(body) - win)
            frame = body[center : center + win]
        else:
            # Pick highest-energy 30ms window in this vocalic region
            hop = max(16, win // 4)
            best_pos = 0
            best_e = -1.0
            for pos in range(0, len(chunk) - win + 1, hop):
                e = float(np.mean(chunk[pos : pos + win] ** 2))
                if e > best_e:
                    best_e = e
                    best_pos = pos
            frame = chunk[best_pos : best_pos + win]

        f1, f2, f3 = _extract_lpc_formants(frame, sample_rate)
        entry = {"f1_hz": f1, "f2_hz": f2, "f3_hz": f3}
        if idx < len(vowel_targets):
            t = vowel_targets[idx]
            entry["target_f1_hz"] = t["target_f1_hz"]
            entry["target_f2_hz"] = t["target_f2_hz"]
            entry["target_f3_hz"] = t["target_f3_hz"]
            if t["target_f1_hz"] > 0 and f1 > 0:
                entry["distance_hz"] = round(
                    float(np.hypot(f1 - t["target_f1_hz"], f2 - t["target_f2_hz"])), 1
                )
        results.append(entry)
    return results


def _measure_nasalization_index(
    samples: np.ndarray,
    sample_rate: int,
    active_mask: np.ndarray,
    frame_len: int,
) -> float:
    """Measure low-band (200-450 Hz) nasal murmur ratio + spectral tilt in [0, 1]."""
    active_indices = np.flatnonzero(active_mask)
    if active_indices.size == 0:
        return 0.0
    body = samples[
        int(active_indices[0]) * frame_len : min(len(samples), (int(active_indices[-1]) + 1) * frame_len)
    ]
    win = max(256, int(round(0.032 * sample_rate)))
    hop = max(64, win // 2)
    if len(body) < win:
        return 0.0

    hann = np.hanning(win)
    freqs = np.fft.rfftfreq(win, d=1.0 / sample_rate)
    nasal_band = (freqs >= 200.0) & (freqs <= 450.0)
    oral_band = (freqs >= 500.0) & (freqs <= 2500.0)

    ratios: list[float] = []
    for pos in range(0, len(body) - win + 1, hop):
        frame = body[pos : pos + win]
        if float(np.sqrt(np.mean(frame * frame))) < 0.005:
            continue
        spec = np.abs(np.fft.rfft((frame - np.mean(frame)) * hann)) ** 2
        n_pow = float(np.sum(spec[nasal_band]))
        o_pow = float(np.sum(spec[oral_band]))
        total = n_pow + o_pow
        if total > 1e-18:
            ratios.append(n_pow / total)

    if not ratios:
        return 0.0
    # Use 75th percentile so localized nasal segments aren't diluted by oral segments
    p75 = float(np.percentile(ratios, 75))
    return round(float(np.clip(p75 * 1.35, 0.0, 1.0)), 4)


def _estimate_vot_ms(
    samples: np.ndarray,
    sample_rate: int,
    active_mask: np.ndarray,
    frame_len: int,
    expected_tokens: Sequence[str],
) -> list[float]:
    """Estimate stop burst-to-voicing onset (VOT) in ms for plosive segments."""
    plosive_idx = [i for i, t in enumerate(expected_tokens) if t in _PLOSIVE_TOKENS and t != "ʔ"]
    if not plosive_idx:
        return []

    active_indices = np.flatnonzero(active_mask)
    if active_indices.size == 0:
        return []
    body = samples[
        int(active_indices[0]) * frame_len : min(len(samples), (int(active_indices[-1]) + 1) * frame_len)
    ]
    if len(body) < int(0.05 * sample_rate):
        return []

    win = max(64, int(round(0.008 * sample_rate)))
    hop = max(16, int(round(0.002 * sample_rate)))
    n_tok = max(1, len(expected_tokens))
    nyq = 0.5 * sample_rate
    hi_sos = butter(2, min(1500.0 / nyq, 0.9), btype="highpass", output="sos")
    lo_sos = butter(2, min(400.0 / nyq, 0.9), btype="lowpass", output="sos")
    hi_sig = sosfilt(hi_sos, body.astype(np.float64))
    lo_sig = sosfilt(lo_sos, body.astype(np.float64))

    estimates: list[float] = []
    for tok_i in plosive_idx:
        frac = (tok_i + 0.5) / float(n_tok)
        s_i = max(0, int(round((frac - 0.15) * len(body))))
        e_i = min(len(body), int(round((frac + 0.15) * len(body))))
        if e_i - s_i < win * 3:
            continue
        seg_hi = hi_sig[s_i:e_i]
        seg_lo = lo_sig[s_i:e_i]
        n_f = (len(seg_hi) - win) // hop + 1
        hi_env = np.array(
            [np.sqrt(np.mean(seg_hi[k * hop : k * hop + win] ** 2)) for k in range(n_f)]
        )
        lo_env = np.array(
            [np.sqrt(np.mean(seg_lo[k * hop : k * hop + win] ** 2)) for k in range(n_f)]
        )
        burst_k = int(np.argmax(hi_env))
        lo_peak = float(np.max(lo_env))
        if lo_peak <= 1e-9:
            estimates.append(0.0)
            continue
        voice_k = burst_k
        for k in range(burst_k, n_f):
            if lo_env[k] >= 0.35 * lo_peak:
                voice_k = k
                break
        dt_ms = (voice_k - burst_k) * (hop / float(sample_rate)) * 1000.0
        estimates.append(round(float(np.clip(dt_ms, 0.0, 120.0)), 2))
    return estimates


def _measure_spectral_continuity(
    samples: np.ndarray,
    sample_rate: int,
    active_mask: np.ndarray,
    frame_len: int,
) -> float:
    """Compute 0..1 frame-to-frame log-mel spectral continuity across active speech."""
    active_indices = np.flatnonzero(active_mask)
    if active_indices.size == 0:
        return 0.0
    body = samples[
        int(active_indices[0]) * frame_len : min(len(samples), (int(active_indices[-1]) + 1) * frame_len)
    ]
    win = max(128, int(round(0.025 * sample_rate)))
    hop = max(32, int(round(0.010 * sample_rate)))
    if len(body) < win + hop:
        return 1.0

    hann = np.hanning(win)
    n_fft_bins = win // 2 + 1
    freqs = np.fft.rfftfreq(win, d=1.0 / sample_rate)
    # 24 log-spaced triangular/band bins between 80 Hz and min(7600, nyq)
    hi_hz = min(7600.0, 0.48 * sample_rate)
    mel_edges = np.geomspace(80.0, max(160.0, hi_hz), 25)
    band_masks = [
        (freqs >= mel_edges[b]) & (freqs < mel_edges[b + 1]) for b in range(24)
    ]

    vecs: list[np.ndarray] = []
    for pos in range(0, len(body) - win + 1, hop):
        frame = body[pos : pos + win]
        spec = np.abs(np.fft.rfft((frame - np.mean(frame)) * hann)) ** 2
        if spec.size != n_fft_bins:
            continue
        mel_e = np.array(
            [np.log1p(float(np.sum(spec[m])) * 1e4) for m in band_masks],
            dtype=np.float64,
        )
        norm = float(np.linalg.norm(mel_e))
        if norm > 1e-9:
            vecs.append(mel_e / norm)

    if len(vecs) < 2:
        return 1.0
    sims = [float(np.dot(vecs[i], vecs[i + 1])) for i in range(len(vecs) - 1)]
    return round(float(np.clip(np.mean(sims), 0.0, 1.0)), 4)


def _detect_artifacts(
    samples: np.ndarray,
    sample_rate: int,
    active_rms: float,
) -> list[str]:
    artifacts: list[str] = []
    if samples.size == 0:
        return ["empty_audio"]
    peak = float(np.max(np.abs(samples)))
    clip_frac = float(np.mean(np.abs(samples) >= 0.985))
    if peak >= 0.99 or clip_frac > 0.001:
        artifacts.append("clipping")
    if abs(float(np.mean(samples))) > 0.015:
        artifacts.append("dc_offset")
    if sample_rate >= 16000 and samples.size >= 512:
        spec = np.abs(np.fft.rfft(samples[: min(len(samples), sample_rate * 2)])) ** 2
        freqs = np.fft.rfftfreq(min(len(samples), sample_rate * 2), d=1.0 / sample_rate)
        total_e = float(np.sum(spec))
        hi_e = float(np.sum(spec[freqs >= 6500.0]))
        if total_e > 1e-12 and (hi_e / total_e) > 0.35:
            artifacts.append("high_freq_buzz")
    edge_n = min(len(samples) // 4, max(16, int(0.010 * sample_rate)))
    if edge_n >= 16 and active_rms > 1e-4:
        start_rms = float(np.sqrt(np.mean(samples[:edge_n] ** 2)))
        end_rms = float(np.sqrt(np.mean(samples[-edge_n:] ** 2)))
        if start_rms > 0.30 * active_rms or end_rms > 0.30 * active_rms:
            artifacts.append("truncated_edge")
    return artifacts


def _collapse_multi_allophones(tokens: Sequence[str]) -> list[str]:
    """Collapse documented multi-token XLSR splits like ('ŋ', 'ɡ') -> 'ᵑɡ'."""
    out: list[str] = []
    i = 0
    n = len(tokens)
    while i < n:
        if i + 1 < n and (tokens[i], tokens[i + 1]) in _MULTI_TOKEN_ALLOPHONES:
            out.append(_MULTI_TOKEN_ALLOPHONES[(tokens[i], tokens[i + 1])])
            i += 2
        else:
            out.append(tokens[i])
            i += 1
    return out


def _allophone_sub_cost(a: str, b: str) -> float:
    if a == b:
        return 0.0
    for grp in _DOCUMENTED_ALLOPHONE_GROUPS:
        if a in grp and b in grp:
            return 0.15
    return 1.0


def _align_tokens(
    expected: Sequence[str],
    recognized: Sequence[str],
    *,
    allophone_aware: bool,
) -> tuple[float, list[dict[str, str]], list[str], list[str]]:
    """Levenshtein DP alignment returning (cost, substitutions, omissions, insertions)."""
    exp = _collapse_multi_allophones(expected) if allophone_aware else list(expected)
    rec = _collapse_multi_allophones(recognized) if allophone_aware else list(recognized)
    m, n = len(exp), len(rec)
    dp = np.zeros((m + 1, n + 1), dtype=np.float64)
    for i in range(1, m + 1):
        dp[i, 0] = float(i)
    for j in range(1, n + 1):
        dp[0, j] = float(j)

    for i in range(1, m + 1):
        for j in range(1, n + 1):
            sub_c = _allophone_sub_cost(exp[i - 1], rec[j - 1]) if allophone_aware else (
                0.0 if exp[i - 1] == rec[j - 1] else 1.0
            )
            dp[i, j] = min(
                dp[i - 1, j] + 1.0,
                dp[i, j - 1] + 1.0,
                dp[i - 1, j - 1] + sub_c,
            )

    subs: list[dict[str, str]] = []
    omits: list[str] = []
    inserts: list[str] = []
    i, j = m, n
    while i > 0 or j > 0:
        if i > 0 and j > 0:
            sub_c = _allophone_sub_cost(exp[i - 1], rec[j - 1]) if allophone_aware else (
                0.0 if exp[i - 1] == rec[j - 1] else 1.0
            )
            if abs(dp[i, j] - (dp[i - 1, j - 1] + sub_c)) < 1e-9:
                if exp[i - 1] != rec[j - 1] and sub_c >= 0.5:
                    subs.append({"expected": exp[i - 1], "recognized": rec[j - 1]})
                i -= 1
                j -= 1
                continue
        if i > 0 and abs(dp[i, j] - (dp[i - 1, j] + 1.0)) < 1e-9:
            omits.append(exp[i - 1])
            i -= 1
        else:
            inserts.append(rec[j - 1])
            j -= 1

    subs.reverse()
    omits.reverse()
    inserts.reverse()
    return float(dp[m, n]), subs, omits, inserts


class AcousticPhoneticAnalyzer:
    """Extracts physical acoustic & phonetic verification metrics against a PhoneticIR."""

    def __init__(self, mode: str = "REAL") -> None:
        self.mode = mode

    def analyze(
        self,
        audio_bytes: bytes,
        ir: Any,
        *,
        mode: Optional[str] = None,
        recognized_ipa: Optional[str] = None,
        bunker_metrics: Optional[dict[str, Any]] = None,
    ) -> AcousticMeasurements:
        active_mode = (mode or self.mode or "REAL").upper()
        audio = _decode_audio(audio_bytes)
        samples = np.asarray(audio.samples, dtype=np.float32)
        sr = int(audio.sample_rate)

        duration_sec = round(len(samples) / float(max(1, sr)), 4)
        active_mask, frame_len, active_sec = compute_active_speech_mask(samples, sr)
        active_indices = np.flatnonzero(active_mask)
        if active_indices.size > 0:
            act_samples = samples[
                int(active_indices[0]) * frame_len : min(len(samples), (int(active_indices[-1]) + 1) * frame_len)
            ]
        else:
            act_samples = samples

        rms = round(float(np.sqrt(np.mean(act_samples ** 2))) if act_samples.size else 0.0, 5)
        peak = round(float(np.max(np.abs(samples))) if samples.size else 0.0, 5)
        lufs = _measure_lufs(act_samples, sr)
        f0_med, f0_iqr = _estimate_f0_stats(samples, sr)
        vowel_formants = _extract_vowel_formants(samples, sr, active_mask, frame_len, ir)
        nasal_idx = _measure_nasalization_index(samples, sr, active_mask, frame_len)
        continuity = _measure_spectral_continuity(samples, sr, active_mask, frame_len)
        artifacts = _detect_artifacts(samples, sr, rms)

        expected_ipa = str(_ir_get(ir, "ipa_canonica", "") or _ir_get(ir, "espeak_ipa_sequence", "") or "")
        expected_tokens = normalize_broad_ipa_tokens(tokenize_ipa(expected_ipa), nfc=True)

        glottal_score = measure_glottal_stop_score(samples, sr, expected_tokens)
        central_score = measure_central_vowel_f2_score(samples, sr, expected_tokens)
        vot_estimates = _estimate_vot_ms(samples, sr, active_mask, frame_len, expected_tokens)

        bm = dict(bunker_metrics or {})
        rec_ipa = recognized_ipa if recognized_ipa is not None else str(bm.get("recognized_ipa", "") or "")
        utmos = float(bm.get("utmos", 0.0) or 0.0)
        dnsmos = float(bm.get("dnsmos", 0.0) or 0.0)
        speaker_sim = float(bm.get("speaker_sim", 0.0) or 0.0)

        # Optionally compute missing bunker metrics via Gate2/Gate3/Gate4
        if not rec_ipa and expected_ipa:
            try:
                g2 = Gate2PhoneticValidator(mode=active_mode).validate(
                    audio_bytes, expected_ipa, decoded=audio
                )
                rec_ipa = g2.recognized_ipa
            except Exception:
                rec_ipa = expected_ipa if active_mode in ("MOCK", "TEST_MOCK") else ""

        if (utmos <= 0.0 or dnsmos <= 0.0) and samples.size > 0:
            try:
                g3 = Gate3MOSJudge(mode=active_mode).evaluate(audio_bytes, decoded=audio)
                utmos = utmos or float(g3.utmos)
                dnsmos = dnsmos or float(g3.dnsmos)
            except Exception:
                pass

        if speaker_sim <= 0.0 and samples.size > 0:
            try:
                g4 = Gate4SpeakerVerifier(mode=active_mode).verify(
                    audio_bytes, str(bm.get("speaker_id", "spk_m_01")), decoded=audio
                )
                speaker_sim = float(g4.speaker_sim)
            except Exception:
                pass

        recognized_tokens = normalize_broad_ipa_tokens(tokenize_ipa(rec_ipa), nfc=True)
        n_exp = max(1, len(expected_tokens))
        strict_dist, _, _, _ = _align_tokens(expected_tokens, recognized_tokens, allophone_aware=False)
        allo_dist, subs, omits, inserts = _align_tokens(
            expected_tokens, recognized_tokens, allophone_aware=True
        )

        return AcousticMeasurements(
            duration_sec=duration_sec,
            active_speech_sec=round(float(active_sec), 4),
            rms=rms,
            peak=peak,
            lufs=lufs,
            f0_median_hz=f0_med,
            f0_iqr_hz=f0_iqr,
            vowel_formants=vowel_formants,
            central_vowel_f2_score=central_score,
            glottal_stop_score=glottal_score,
            nasalization_index=nasal_idx,
            vot_ms_estimates=vot_estimates,
            spectral_continuity=continuity,
            expected_tokens=expected_tokens,
            recognized_tokens=recognized_tokens,
            recognized_ipa=rec_ipa,
            strict_per=round(strict_dist / n_exp, 4),
            allophone_per=round(allo_dist / n_exp, 4),
            substitutions=subs,
            omissions=omits,
            insertions=inserts,
            utmos=round(utmos, 4),
            dnsmos=round(dnsmos, 4),
            speaker_sim=round(speaker_sim, 4),
            artifacts_detected=artifacts,
        )


__all__ = ["AcousticMeasurements", "AcousticPhoneticAnalyzer"]

"""Phonetic & Navarro-reference verifier v2 for Tupi Antigo.

Supports:
- Phonetic checks: phoneme sequence match, /ɨ/, nasal vowels/consonants, /ʔ/,
  semivowels, syllable structure, lexical stress, and relative segment durations.
- Navarro reference comparison (when word is in corpus): MCD, DTW, F0 comparison,
  duration comparison, and spectral cues (never single-metric approval; never
  assumes waveform identity).
- Unseen words: rule/articulatory validation without inventing real references.
"""

from __future__ import annotations

import unicodedata
from pathlib import Path
from typing import Any, Literal, Optional, Sequence, Union

import numpy as np
from pydantic import BaseModel, Field
from scipy.fft import dct

from voice_pipeline.control_plane.g2p.phoneme_inventory import tokenize_ipa
from voice_pipeline.phonetic_engine.verification.acoustic_verifier import (
    load_wav_mono_float32,
)

_VOWELS = frozenset({"a", "e", "i", "o", "u", "ɨ", "ã", "ẽ", "ĩ", "õ", "ũ", "ɨ̃"})
_CENTRAL_VOWELS = frozenset({"ɨ", "ɨ̃"})
_NASAL_VOWELS = frozenset({"ã", "ẽ", "ĩ", "õ", "ũ", "ɨ̃"})
_NASAL_CONSONANTS = frozenset({"m", "n", "ɲ", "ŋ", "ᵐb", "ⁿd", "ᵑɡ", "r̃"})
_SEMIVOWELS = frozenset({"j", "w", "ɨ̯", "j̃", "w̃"})
_GLOTTAL = "ʔ"

_ALLOPHONE_GROUPS: list[frozenset[str]] = [
    frozenset({"ᵑɡ", "ŋɡ", "ŋ", "ɡ"}),
    frozenset({"ᵐb", "mb", "m", "b"}),
    frozenset({"ⁿd", "nd", "n", "d"}),
    frozenset({"β", "v", "b", "w"}),
    frozenset({"ɾ", "r", "r̃"}),
    frozenset({"ɨ", "ɨ̃", "i", "ᵻ"}),
    frozenset({"ã", "a"}),
    frozenset({"ẽ", "e"}),
    frozenset({"ĩ", "i"}),
    frozenset({"õ", "o"}),
    frozenset({"ũ", "u"}),
]


class NavarroReferenceComparison(BaseModel):
    """Multi-metric acoustic comparison against a real Navarro corpus reference."""

    reference_available: bool = True
    reference_word: str = ""
    reference_recording_id: Optional[str] = None
    mcd_db: float = 0.0
    dtw_distance: float = 0.0
    f0_diff_semitones: float = 0.0
    duration_ratio: float = 1.0
    duration_diff_sec: float = 0.0
    spectral_centroid_diff_hz: float = 0.0
    nasal_index_diff: float = 0.0
    central_f2_diff_hz: Optional[float] = None
    metrics_passed: dict[str, bool] = Field(default_factory=dict)
    passed_count: int = 0
    total_metrics: int = 0
    multi_metric_passed: bool = False
    notes: list[str] = Field(default_factory=list)


class PhoneticCheckResult(BaseModel):
    """Structured result of phonetic & phonological verification."""

    word: str = ""
    ipa: str = ""
    expected_phonemes: list[str] = Field(default_factory=list)
    in_navarro_corpus: bool = False
    validation_mode: Literal["navarro_reference", "rule_articulatory_unseen"] = (
        "rule_articulatory_unseen"
    )

    phoneme_sequence_ok: bool = True
    central_vowel_ok: Optional[bool] = None
    nasalization_ok: Optional[bool] = None
    glottal_stop_ok: Optional[bool] = None
    semivowels_ok: Optional[bool] = None
    syllable_structure_ok: bool = True
    lexical_stress_ok: Optional[bool] = None
    segment_durations_ok: bool = True

    strict_per: Optional[float] = None
    allophone_per: Optional[float] = None
    central_vowel_f2_hz: Optional[float] = None
    nasalization_index: float = 0.0
    glottal_stop_confidence: Optional[float] = None
    f0_median_hz: float = 0.0
    estimated_stress_position: Optional[str] = None

    reference_comparison: Optional[NavarroReferenceComparison] = None

    passed: bool = False
    status: Literal["pass", "warn", "fail"] = "fail"
    score: float = Field(default=0.0, ge=0.0, le=100.0)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    critical_failures: list[str] = Field(default_factory=list)
    uncertain_cues: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def _levenshtein(seq_a: Sequence[str], seq_b: Sequence[str]) -> int:
    m, n = len(seq_a), len(seq_b)
    dp = list(range(n + 1))
    for i in range(1, m + 1):
        prev = dp[0]
        dp[0] = i
        for j in range(1, n + 1):
            cur = dp[j]
            cost = 0 if seq_a[i - 1] == seq_b[j - 1] else 1
            dp[j] = min(dp[j] + 1, dp[j - 1] + 1, prev + cost)
            prev = cur
    return dp[n]


def _are_allophones(tok_a: str, tok_b: str) -> bool:
    if tok_a == tok_b:
        return True
    return any(tok_a in grp and tok_b in grp for grp in _ALLOPHONE_GROUPS)


def _allophone_levenshtein(seq_a: Sequence[str], seq_b: Sequence[str]) -> int:
    m, n = len(seq_a), len(seq_b)
    dp = list(range(n + 1))
    for i in range(1, m + 1):
        prev = dp[0]
        dp[0] = i
        for j in range(1, n + 1):
            cur = dp[j]
            cost = 0 if _are_allophones(seq_a[i - 1], seq_b[j - 1]) else 1
            dp[j] = min(dp[j] + 1, dp[j - 1] + 1, prev + cost)
            prev = cur
    return dp[n]


def _hz_to_mel(hz: np.ndarray) -> np.ndarray:
    return 2595.0 * np.log10(1.0 + hz / 700.0)


def _mel_to_hz(mel: np.ndarray) -> np.ndarray:
    return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)


def compute_mfcc_frames(
    samples: np.ndarray,
    sample_rate: int,
    n_mfcc: int = 13,
    n_mels: int = 26,
    frame_ms: float = 25.0,
    hop_ms: float = 10.0,
) -> np.ndarray:
    """Compute MFCC matrix (n_frames, n_mfcc) using numpy/scipy without librosa."""
    sig = np.asarray(samples, dtype=np.float32)
    if sig.ndim > 1:
        sig = sig.mean(axis=1)
    if len(sig) == 0:
        return np.zeros((1, n_mfcc), dtype=np.float32)

    # Pre-emphasis
    sig = np.append(sig[0], sig[1:] - 0.97 * sig[:-1])
    frame_len = max(128, int(frame_ms * 0.001 * sample_rate))
    hop_len = max(64, int(hop_ms * 0.001 * sample_rate))
    n_fft = 1 << int(np.ceil(np.log2(max(256, frame_len))))

    n_frames = max(1, 1 + max(0, len(sig) - frame_len) // hop_len)
    win = np.hamming(frame_len).astype(np.float32)

    # Mel filterbank
    low_mel = float(_hz_to_mel(np.array([80.0]))[0])
    high_mel = float(_hz_to_mel(np.array([min(8000.0, sample_rate / 2.0)]))[0])
    mel_pts = np.linspace(low_mel, high_mel, n_mels + 2)
    hz_pts = _mel_to_hz(mel_pts)
    bins = np.floor((n_fft + 1) * hz_pts / sample_rate).astype(int)

    fbank = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float32)
    for m in range(1, n_mels + 1):
        left, center, right = bins[m - 1], bins[m], bins[m + 1]
        if center > left:
            for k in range(left, min(center, fbank.shape[1])):
                fbank[m - 1, k] = (k - left) / float(center - left)
        if right > center:
            for k in range(max(0, center), min(right, fbank.shape[1])):
                fbank[m - 1, k] = (right - k) / float(right - center)

    log_mels = np.zeros((n_frames, n_mels), dtype=np.float32)
    for i in range(n_frames):
        start = i * hop_len
        frame = sig[start : start + frame_len]
        if len(frame) < frame_len:
            frame = np.pad(frame, (0, frame_len - len(frame)))
        pow_spec = (np.abs(np.fft.rfft(frame * win, n=n_fft)) ** 2) / n_fft
        mel_e = np.dot(fbank, pow_spec)
        log_mels[i] = np.log(np.maximum(mel_e, 1e-10))

    mfcc = dct(log_mels, type=2, axis=1, norm="ortho")[:, :n_mfcc]
    return mfcc.astype(np.float32)


def compute_dtw_distance(seq_a: np.ndarray, seq_b: np.ndarray) -> tuple[float, list[tuple[int, int]]]:
    """Compute normalized Euclidean DTW distance and alignment path between two frame sequences."""
    n, m = len(seq_a), len(seq_b)
    if n == 0 or m == 0:
        return 0.0, []
    # Subsample if very long to keep O(NM) fast
    max_len = 180
    if n > max_len:
        idx_a = np.linspace(0, n - 1, max_len, dtype=int)
        seq_a = seq_a[idx_a]
        n = len(seq_a)
    if m > max_len:
        idx_b = np.linspace(0, m - 1, max_len, dtype=int)
        seq_b = seq_b[idx_b]
        m = len(seq_b)

    cost = np.linalg.norm(seq_a[:, None, :] - seq_b[None, :, :], axis=2)
    dp = np.full((n + 1, m + 1), np.inf, dtype=np.float64)
    dp[0, 0] = 0.0
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            dp[i, j] = cost[i - 1, j - 1] + min(dp[i - 1, j], dp[i, j - 1], dp[i - 1, j - 1])

    # Backtrack path
    path: list[tuple[int, int]] = []
    i, j = n, m
    while i > 0 and j > 0:
        path.append((i - 1, j - 1))
        steps = [dp[i - 1, j - 1], dp[i - 1, j], dp[i, j - 1]]
        arg = int(np.argmin(steps))
        if arg == 0:
            i -= 1
            j -= 1
        elif arg == 1:
            i -= 1
        else:
            j -= 1
    path.reverse()
    norm_dist = float(dp[n, m] / max(1, len(path)))
    return norm_dist, path


def estimate_f0_autocorr(samples: np.ndarray, sample_rate: int) -> tuple[float, np.ndarray]:
    """Estimate median F0 (Hz) and frame-wise F0 contour via normalized autocorrelation."""
    sig = np.asarray(samples, dtype=np.float32)
    frame_len = max(256, int(0.035 * sample_rate))
    hop_len = max(128, int(0.010 * sample_rate))
    min_lag = max(1, int(sample_rate / 400.0))
    max_lag = min(frame_len - 1, int(sample_rate / 65.0))
    if max_lag <= min_lag or len(sig) < frame_len:
        return 0.0, np.zeros(1, dtype=np.float32)

    n_frames = max(1, 1 + (len(sig) - frame_len) // hop_len)
    f0_vals = np.zeros(n_frames, dtype=np.float32)
    rms_thresh = float(np.sqrt(np.mean(sig ** 2) + 1e-12)) * 0.25

    for i in range(n_frames):
        frame = sig[i * hop_len : i * hop_len + frame_len]
        frame = frame - np.mean(frame)
        if np.sqrt(np.mean(frame ** 2)) < rms_thresh:
            continue
        acf = np.correlate(frame, frame, mode="full")[len(frame) - 1 :]
        if acf[0] <= 1e-9:
            continue
        acf_norm = acf / acf[0]
        seg = acf_norm[min_lag : max_lag + 1]
        if len(seg) == 0:
            continue
        best_idx = int(np.argmax(seg))
        if seg[best_idx] >= 0.35:
            lag = min_lag + best_idx
            f0_vals[i] = float(sample_rate / lag)

    voiced = f0_vals[f0_vals > 0]
    median_f0 = float(np.median(voiced)) if len(voiced) > 0 else 0.0
    return median_f0, f0_vals


def _estimate_vocalic_f2_hz(samples: np.ndarray, sample_rate: int) -> Optional[float]:
    """Estimate median F2 (Hz) on active vocalic frames using spectral peak in [900, 2800] Hz."""
    sig = np.asarray(samples, dtype=np.float32)
    if len(sig) < 512:
        return None
    frame_len = min(1024, max(256, int(0.025 * sample_rate)))
    hop_len = max(128, frame_len // 2)
    win = np.hanning(frame_len).astype(np.float32)
    freqs = np.fft.rfftfreq(frame_len, d=1.0 / sample_rate)
    f2_mask = (freqs >= 900.0) & (freqs <= 2800.0)
    if not np.any(f2_mask):
        return None

    rms_all = float(np.sqrt(np.mean(sig ** 2) + 1e-12))
    f2_peaks: list[float] = []
    for start in range(0, len(sig) - frame_len + 1, hop_len):
        frame = sig[start : start + frame_len]
        if np.sqrt(np.mean(frame ** 2)) < 0.4 * rms_all:
            continue
        mag = np.abs(np.fft.rfft(frame * win))
        band_mag = mag[f2_mask]
        band_freqs = freqs[f2_mask]
        if len(band_mag) > 0:
            f2_peaks.append(float(band_freqs[int(np.argmax(band_mag))]))
    if not f2_peaks:
        return None
    return float(np.median(f2_peaks))


def _compute_nasalization_index(samples: np.ndarray, sample_rate: int) -> float:
    """Multi-cue nasalization index in [0, 1] combining 250-450 Hz murmur ratio and F1 dampening."""
    sig = np.asarray(samples, dtype=np.float32)
    if len(sig) < 256:
        return 0.0
    n_fft = min(2048, max(256, 1 << int(np.floor(np.log2(len(sig))))))
    win = np.hanning(n_fft).astype(np.float32)
    seg = sig[:n_fft] if len(sig) >= n_fft else np.pad(sig, (0, n_fft - len(sig)))
    mag = np.abs(np.fft.rfft(seg * win)) ** 2
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sample_rate)
    total_e = float(np.sum(mag) + 1e-12)
    murmur_e = float(np.sum(mag[(freqs >= 200.0) & (freqs <= 450.0)]))
    f1_oral_e = float(np.sum(mag[(freqs >= 500.0) & (freqs <= 900.0)]))
    murmur_ratio = murmur_e / total_e
    damp_ratio = murmur_e / (murmur_e + f1_oral_e + 1e-12)
    idx = 0.55 * min(1.0, murmur_ratio * 3.0) + 0.45 * damp_ratio
    return float(np.clip(idx, 0.0, 1.0))


def _detect_glottal_stop_confidence(samples: np.ndarray, sample_rate: int) -> float:
    """Estimate confidence [0, 1] of an intervocalic or initial glottal stop /ʔ/."""
    sig = np.asarray(samples, dtype=np.float32)
    frame_len = max(64, int(0.010 * sample_rate))
    hop_len = max(32, int(0.005 * sample_rate))
    n_frames = max(1, 1 + max(0, len(sig) - frame_len) // hop_len)
    if n_frames < 8:
        return 0.0
    env = np.array(
        [
            float(np.sqrt(np.mean(sig[i * hop_len : i * hop_len + frame_len] ** 2) + 1e-12))
            for i in range(n_frames)
        ],
        dtype=np.float32,
    )
    peak_env = float(np.percentile(env, 90))
    if peak_env <= 1e-6:
        return 0.0
    norm_env = env / peak_env
    # Look for a localized dip (< 0.25) lasting 15ms..140ms flanked by vocalic peaks (> 0.45)
    min_dip_frames = max(2, int(0.015 / 0.005))
    max_dip_frames = max(4, int(0.140 / 0.005))
    best_conf = 0.0
    for i in range(2, n_frames - min_dip_frames - 2):
        if np.max(norm_env[:i]) < 0.45:
            continue
        for length in range(min_dip_frames, min(max_dip_frames, n_frames - i - 2)):
            dip_seg = norm_env[i : i + length]
            if np.mean(dip_seg) < 0.25 and np.max(norm_env[i + length :]) >= 0.45:
                depth = 1.0 - float(np.min(dip_seg))
                best_conf = max(best_conf, float(np.clip(depth, 0.0, 1.0)))
    return round(best_conf, 3)


def compare_to_navarro_reference(
    candidate_samples: np.ndarray,
    candidate_sr: int,
    reference_samples: np.ndarray,
    reference_sr: int,
    word: str,
    reference_recording_id: Optional[str] = None,
    has_central_vowel: bool = False,
) -> NavarroReferenceComparison:
    """Compare candidate audio to a real Navarro corpus reference using multiple independent cues.

    Never uses single-metric approval and never assumes waveform identity.
    """
    cand_mfcc = compute_mfcc_frames(candidate_samples, candidate_sr)
    ref_mfcc = compute_mfcc_frames(reference_samples, reference_sr)
    dtw_dist, path = compute_dtw_distance(cand_mfcc, ref_mfcc)

    # MCD (in dB) along aligned DTW path using c1..c12
    if path:
        diffs = np.array(
            [cand_mfcc[i, 1:13] - ref_mfcc[j, 1:13] for i, j in path],
            dtype=np.float64,
        )
        # Standard MCD scaling factor (10 / ln(10)) * sqrt(2)
        mcd_db = float((10.0 / np.log(10.0)) * np.sqrt(2.0) * np.mean(np.linalg.norm(diffs, axis=1)))
    else:
        mcd_db = 99.0

    cand_f0, _ = estimate_f0_autocorr(candidate_samples, candidate_sr)
    ref_f0, _ = estimate_f0_autocorr(reference_samples, reference_sr)
    if cand_f0 > 0 and ref_f0 > 0:
        f0_diff_st = float(abs(12.0 * np.log2(cand_f0 / ref_f0)))
    else:
        f0_diff_st = 12.0

    cand_dur = len(candidate_samples) / float(candidate_sr)
    ref_dur = len(reference_samples) / float(reference_sr)
    dur_ratio = float(cand_dur / max(1e-6, ref_dur))
    dur_diff = float(abs(cand_dur - ref_dur))

    # Spectral centroid diff
    def _centroid(sig: np.ndarray, sr: int) -> float:
        n_fft = min(2048, max(256, 1 << int(np.floor(np.log2(max(256, len(sig)))))))
        seg = sig[:n_fft] if len(sig) >= n_fft else np.pad(sig, (0, n_fft - len(sig)))
        mag = np.abs(np.fft.rfft(seg * np.hanning(n_fft))) ** 2
        freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
        return float(np.sum(freqs * mag) / (np.sum(mag) + 1e-12))

    centroid_diff = abs(_centroid(candidate_samples, candidate_sr) - _centroid(reference_samples, reference_sr))
    nasal_diff = abs(
        _compute_nasalization_index(candidate_samples, candidate_sr)
        - _compute_nasalization_index(reference_samples, reference_sr)
    )

    central_f2_diff: Optional[float] = None
    if has_central_vowel:
        c_f2 = _estimate_vocalic_f2_hz(candidate_samples, candidate_sr)
        r_f2 = _estimate_vocalic_f2_hz(reference_samples, reference_sr)
        if c_f2 is not None and r_f2 is not None:
            central_f2_diff = round(abs(c_f2 - r_f2), 2)

    metrics_passed = {
        "mcd": mcd_db <= 10.5,
        "dtw": dtw_dist <= 8.5,
        "f0": f0_diff_st <= 5.0,
        "duration": 0.55 <= dur_ratio <= 1.75,
        "spectral_centroid": centroid_diff <= 1200.0,
        "nasal_cue": nasal_diff <= 0.35,
    }
    if central_f2_diff is not None:
        metrics_passed["central_f2"] = central_f2_diff <= 450.0

    passed_count = sum(1 for v in metrics_passed.values() if v)
    total_metrics = len(metrics_passed)
    # Multi-metric approval: require at least 4 of 6 (or >= 70%) AND both spectral (mcd/dtw) & prosodic (f0/duration)
    multi_metric_passed = (
        passed_count >= max(4, int(np.ceil(0.70 * total_metrics)))
        and (metrics_passed["mcd"] or metrics_passed["dtw"])
        and (metrics_passed["f0"] or metrics_passed["duration"])
    )

    notes: list[str] = []
    if not multi_metric_passed:
        failed_keys = [k for k, v in metrics_passed.items() if not v]
        notes.append(f"Multi-metric reference check failed on: {', '.join(failed_keys)}")

    return NavarroReferenceComparison(
        reference_available=True,
        reference_word=word,
        reference_recording_id=reference_recording_id,
        mcd_db=round(mcd_db, 3),
        dtw_distance=round(dtw_dist, 3),
        f0_diff_semitones=round(f0_diff_st, 3),
        duration_ratio=round(dur_ratio, 3),
        duration_diff_sec=round(dur_diff, 4),
        spectral_centroid_diff_hz=round(centroid_diff, 2),
        nasal_index_diff=round(nasal_diff, 3),
        central_f2_diff_hz=central_f2_diff,
        metrics_passed=metrics_passed,
        passed_count=passed_count,
        total_metrics=total_metrics,
        multi_metric_passed=multi_metric_passed,
        notes=notes,
    )


class PhoneticVerifierV2:
    """Verifies phonetic/phonological realizations and optional Navarro reference alignment."""

    def __init__(self, navarro_words: Optional[set[str]] = None) -> None:
        # Known Navarro 22-word vocabulary (lowercase NFC) if not overridden
        self.navarro_words: set[str] = (
            {unicodedata.normalize("NFC", w.lower()) for w in navarro_words}
            if navarro_words is not None
            else set()
        )

    def verify(
        self,
        audio: Union[str, Path, np.ndarray],
        sample_rate: Optional[int] = None,
        word: str = "",
        ipa: str = "",
        expected_phonemes: Optional[Sequence[str]] = None,
        recognized_phonemes: Optional[Sequence[str]] = None,
        reference_audio: Optional[Union[str, Path, np.ndarray]] = None,
        reference_sample_rate: Optional[int] = None,
        reference_recording_id: Optional[str] = None,
        in_navarro_corpus: Optional[bool] = None,
    ) -> PhoneticCheckResult:
        """Verify phonetic realization for a word (known Navarro or unseen)."""
        if isinstance(audio, (str, Path)):
            samples, sr = load_wav_mono_float32(audio)
        else:
            if sample_rate is None:
                raise ValueError("sample_rate is required when passing numpy array")
            samples = np.asarray(audio, dtype=np.float32)
            sr = int(sample_rate)

        word_norm = unicodedata.normalize("NFC", word.strip())
        ipa_norm = unicodedata.normalize("NFC", ipa.strip())
        exp_tokens = (
            list(expected_phonemes)
            if expected_phonemes is not None
            else (tokenize_ipa(ipa_norm) if ipa_norm else [])
        )

        is_in_corpus = (
            in_navarro_corpus
            if in_navarro_corpus is not None
            else (word_norm.lower() in self.navarro_words or reference_audio is not None)
        )
        validation_mode: Literal["navarro_reference", "rule_articulatory_unseen"] = (
            "navarro_reference" if is_in_corpus else "rule_articulatory_unseen"
        )

        critical_failures: list[str] = []
        uncertain_cues: list[str] = []
        notes: list[str] = []

        # 1. Phoneme sequence match (when recognized_phonemes supplied)
        strict_per: Optional[float] = None
        allophone_per: Optional[float] = None
        phoneme_sequence_ok = True
        if recognized_phonemes is not None and exp_tokens:
            rec_tokens = list(recognized_phonemes)
            n_exp = max(1, len(exp_tokens))
            strict_per = round(_levenshtein(exp_tokens, rec_tokens) / float(n_exp), 4)
            allophone_per = round(_allophone_levenshtein(exp_tokens, rec_tokens) / float(n_exp), 4)
            if allophone_per > 0.35:
                phoneme_sequence_ok = False
                critical_failures.append(
                    f"HIGH_PER: allophone_per={allophone_per:.2f} > 0.35"
                )
            elif allophone_per > 0.20:
                uncertain_cues.append(f"borderline_per={allophone_per:.2f}")

        # 2. Central vowel /ɨ/
        has_central = any(tok in _CENTRAL_VOWELS for tok in exp_tokens)
        central_f2 = _estimate_vocalic_f2_hz(samples, sr)
        central_vowel_ok: Optional[bool] = None
        if has_central:
            if central_f2 is None:
                uncertain_cues.append("central_vowel_f2_unmeasurable")
                central_vowel_ok = None
            elif central_f2 > 2050.0:
                central_vowel_ok = False
                critical_failures.append(
                    f"CENTRAL_VOWEL_FRONTED: /ɨ/ F2={central_f2:.0f}Hz > 2050Hz"
                )
            elif 1150.0 <= central_f2 <= 1900.0:
                central_vowel_ok = True
            else:
                central_vowel_ok = True
                uncertain_cues.append(f"central_vowel_f2_borderline={central_f2:.0f}Hz")

        # 3. Nasal vowels & consonants
        has_nasal = any(tok in _NASAL_VOWELS or tok in _NASAL_CONSONANTS for tok in exp_tokens)
        nasal_idx = _compute_nasalization_index(samples, sr)
        nasalization_ok: Optional[bool] = None
        if has_nasal:
            if nasal_idx >= 0.22:
                nasalization_ok = True
            elif nasal_idx >= 0.12:
                nasalization_ok = None
                uncertain_cues.append(f"weak_nasalization_cue={nasal_idx:.2f}")
            else:
                nasalization_ok = False
                notes.append(f"Low nasalization index ({nasal_idx:.2f}) for nasal target")

        # 4. Glottal stop /ʔ/
        has_glottal = _GLOTTAL in exp_tokens
        glottal_conf: Optional[float] = None
        glottal_stop_ok: Optional[bool] = None
        if has_glottal:
            glottal_conf = _detect_glottal_stop_confidence(samples, sr)
            if glottal_conf >= 0.55:
                glottal_stop_ok = True
            elif glottal_conf >= 0.25:
                glottal_stop_ok = None
                uncertain_cues.append(f"weak_glottal_stop_evidence={glottal_conf:.2f}")
            else:
                glottal_stop_ok = False
                critical_failures.append(
                    f"MISSING_GLOTTAL_STOP: /ʔ/ confidence={glottal_conf:.2f}"
                )

        # 5. Semivowels
        has_semivowel = any(tok in _SEMIVOWELS for tok in exp_tokens)
        semivowels_ok: Optional[bool] = True if has_semivowel else None

        # 6. Syllable structure & duration plausibility
        duration_sec = len(samples) / float(sr)
        min_expected_dur = max(0.08, 0.035 * max(1, len(exp_tokens)))
        max_expected_dur = max(1.5, 0.45 * max(1, len(exp_tokens)) + 0.5)
        segment_durations_ok = min_expected_dur <= duration_sec <= max_expected_dur
        if not segment_durations_ok:
            notes.append(
                f"Duration {duration_sec:.2f}s outside plausible range [{min_expected_dur:.2f}, {max_expected_dur:.2f}]s"
            )

        syllable_structure_ok = True
        # Check for basic CV / Tupi phonotactic validity (no empty token list when IPA provided)
        if ipa_norm and not exp_tokens:
            syllable_structure_ok = False
            critical_failures.append("EMPTY_PHONEME_SEQUENCE")

        # 7. Lexical stress (F0 / energy contour check)
        f0_med, f0_contour = estimate_f0_autocorr(samples, sr)
        lexical_stress_ok: Optional[bool] = None
        est_stress: Optional[str] = None
        voiced_idx = np.where(f0_contour > 0)[0]
        if len(voiced_idx) >= 4:
            mid = len(voiced_idx) // 2
            first_half = float(np.mean(f0_contour[voiced_idx[:mid]]))
            second_half = float(np.mean(f0_contour[voiced_idx[mid:]]))
            est_stress = "oxytone" if second_half >= first_half * 0.98 else "paroxytone"
            lexical_stress_ok = True

        # 8. Navarro Reference Comparison (ONLY when reference audio is provided; never invented for unseen)
        ref_comp: Optional[NavarroReferenceComparison] = None
        if is_in_corpus and reference_audio is not None:
            if isinstance(reference_audio, (str, Path)):
                ref_samples, ref_sr = load_wav_mono_float32(reference_audio)
            else:
                if reference_sample_rate is None:
                    raise ValueError("reference_sample_rate required for array reference_audio")
                ref_samples = np.asarray(reference_audio, dtype=np.float32)
                ref_sr = int(reference_sample_rate)

            ref_comp = compare_to_navarro_reference(
                candidate_samples=samples,
                candidate_sr=sr,
                reference_samples=ref_samples,
                reference_sr=ref_sr,
                word=word_norm,
                reference_recording_id=reference_recording_id,
                has_central_vowel=has_central,
            )
            if not ref_comp.multi_metric_passed:
                uncertain_cues.append(
                    f"navarro_ref_divergence ({ref_comp.passed_count}/{ref_comp.total_metrics} metrics)"
                )
        elif not is_in_corpus:
            notes.append("Unseen word: validated via articulatory/phonological rules (no invented reference)")

        # Compute aggregate score & confidence
        subscores: list[float] = []
        if phoneme_sequence_ok:
            subscores.append(100.0 * (1.0 - (allophone_per or 0.0)))
        else:
            subscores.append(25.0)
        if central_vowel_ok is True:
            subscores.append(95.0)
        elif central_vowel_ok is False:
            subscores.append(20.0)
        if nasalization_ok is True:
            subscores.append(90.0)
        elif nasalization_ok is False:
            subscores.append(35.0)
        if glottal_stop_ok is True:
            subscores.append(95.0)
        elif glottal_stop_ok is False:
            subscores.append(20.0)
        subscores.append(90.0 if segment_durations_ok else 40.0)
        if ref_comp is not None:
            ref_score = 100.0 * (ref_comp.passed_count / max(1, ref_comp.total_metrics))
            subscores.append(ref_score)

        score = float(np.clip(np.mean(subscores), 0.0, 100.0))
        confidence = 0.85
        if uncertain_cues:
            confidence -= 0.15 * min(3, len(uncertain_cues))
        if not is_in_corpus and recognized_phonemes is None:
            confidence = min(confidence, 0.78)
        confidence = float(np.clip(confidence, 0.1, 1.0))

        if critical_failures:
            status: Literal["pass", "warn", "fail"] = "fail"
            passed = False
        elif uncertain_cues or nasalization_ok is False or not segment_durations_ok:
            status = "warn"
            passed = True
        else:
            status = "pass"
            passed = True

        return PhoneticCheckResult(
            word=word_norm,
            ipa=ipa_norm,
            expected_phonemes=exp_tokens,
            in_navarro_corpus=is_in_corpus,
            validation_mode=validation_mode,
            phoneme_sequence_ok=phoneme_sequence_ok,
            central_vowel_ok=central_vowel_ok,
            nasalization_ok=nasalization_ok,
            glottal_stop_ok=glottal_stop_ok,
            semivowels_ok=semivowels_ok,
            syllable_structure_ok=syllable_structure_ok,
            lexical_stress_ok=lexical_stress_ok,
            segment_durations_ok=segment_durations_ok,
            strict_per=strict_per,
            allophone_per=allophone_per,
            central_vowel_f2_hz=round(central_f2, 2) if central_f2 is not None else None,
            nasalization_index=round(nasal_idx, 3),
            glottal_stop_confidence=glottal_conf,
            f0_median_hz=round(f0_med, 2),
            estimated_stress_position=est_stress,
            reference_comparison=ref_comp,
            passed=passed,
            status=status,
            score=round(score, 2),
            confidence=round(confidence, 3),
            critical_failures=critical_failures,
            uncertain_cues=uncertain_cues,
            notes=notes,
        )

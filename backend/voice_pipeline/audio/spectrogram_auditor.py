"""16 kHz STFT + Parselmouth spectrogram auditor for Studio v2."""

from __future__ import annotations

import json
import logging
import math
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np
import parselmouth
import soundfile as sf
from scipy import signal

from voice_pipeline.audio.audio_mastering import (
    STFT_HOP_LENGTH,
    STFT_N_FFT,
    TARGET_SAMPLE_RATE,
    _to_mono_16k_float64,
)
from voice_pipeline.control_plane.g2p.phoneme_inventory import (
    normalize_broad_ipa_tokens,
    tokenize_ipa,
)

logger = logging.getLogger(__name__)

NAVARRO_REAL_DIR = (
    Path(__file__).resolve().parents[1] / "data" / "dataset" / "real" / "navarro"
)
_DEFAULT_SPECTRAL_PROFILE_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "navarro_spectral_profile.json"
)

PROSODIC_BREAK_MIN_MS = 180.0
GLOTTAL_PAUSE_MIN_MS = 25.0
MIN_ACTIVE_MS_PER_PHONEME = 60.0
MIN_EXPECTED_DURATION_RATIO = 0.55
MIN_WORDS_FOR_DURATION_FLOOR = 3
MIN_TWO_WORD_SYLLABLES_FOR_DURATION_FLOOR = 6
MIN_TWO_WORD_PHONEMES_FOR_DURATION_FLOOR = 12


@dataclass
class SpectralAuditResult:
    """Per-audio spectral, formant, prosodic, and edge-cut audit metrics."""

    duration_sec: float
    subgrave_energy_db: float
    subgrave_energy_ratio: float
    boxiness_index_db: float
    harshness_band_db: float
    harshness_spectral_flatness: float
    metallic_harshness_score: float
    f1_median_hz: float
    f2_median_hz: float
    f3_median_hz: float
    formant_voiced_ratio: float
    formant_integrity_score: float
    prosodic_break_count: int
    max_internal_silence_ms: float
    has_prosodic_break: bool
    glottal_pause_count: int
    end_20ms_rms_db: float
    end_20ms_drop_db: float
    abrupt_end_cut: bool
    active_speech_duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PhraseCompletenessResult:
    """End-of-phrase completeness gate result (tail phoneme coverage + active duration floor)."""

    passed: bool
    reason: str
    word_count: int
    expected_phoneme_count: int
    recognized_phoneme_count: int
    tail_deleted_count: int
    last_word_deleted: bool
    tail_coverage_failed: bool
    active_duration_ms: float
    ms_per_phoneme: float
    expected_duration_ms: Optional[float]
    duration_ratio: Optional[float]
    duration_floor_failed: bool
    short_utterance_protected: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _compute_stft_power(x: np.ndarray, sr: int = TARGET_SAMPLE_RATE) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute 16 kHz Hann STFT (n_fft=1024, hop_length=256) power spectrogram."""
    freqs, times, zxx = signal.stft(
        x,
        fs=sr,
        window="hann",
        nperseg=STFT_N_FFT,
        noverlap=STFT_N_FFT - STFT_HOP_LENGTH,
        boundary="zeros",
        padded=True,
    )
    return freqs, times, np.abs(zxx) ** 2


def _extract_formants_parselmouth(
    x: np.ndarray, sr: int = TARGET_SAMPLE_RATE
) -> tuple[float, float, float, float, float]:
    """Extract voiced median F1, F2, F3 (Hz), voiced ratio, and integrity score via Parselmouth."""
    if x.size < int(0.064 * sr) or float(np.max(np.abs(x))) < 1e-6:
        return 0.0, 0.0, 0.0, 0.0, 0.0

    snd = parselmouth.Sound(np.asarray(x, dtype=np.float64), sampling_frequency=float(sr))
    pitch = snd.to_pitch(time_step=0.01, pitch_floor=70.0, pitch_ceiling=450.0)
    formant = snd.to_formant_burg(
        time_step=0.01, max_number_of_formants=5, maximum_formant=5500.0, window_length=0.025
    )

    f1_vals: list[float] = []
    f2_vals: list[float] = []
    f3_vals: list[float] = []
    total_frames = 0
    valid_frames = 0

    for t in formant.ts():
        total_frames += 1
        f0 = pitch.get_value_at_time(t)
        if not np.isfinite(f0) or f0 <= 0.0:
            continue
        f1 = formant.get_value_at_time(1, t)
        f2 = formant.get_value_at_time(2, t)
        f3 = formant.get_value_at_time(3, t)
        if (
            np.isfinite(f1)
            and np.isfinite(f2)
            and np.isfinite(f3)
            and 150.0 <= f1 < f2 < f3 <= 5000.0
        ):
            valid_frames += 1
            f1_vals.append(float(f1))
            f2_vals.append(float(f2))
            f3_vals.append(float(f3))

    if not f1_vals:
        return 0.0, 0.0, 0.0, 0.0, 0.0

    voiced_ratio = float(valid_frames) / max(1, total_frames)
    f1_med = float(np.median(f1_vals))
    f2_med = float(np.median(f2_vals))
    f3_med = float(np.median(f3_vals))

    # Integrity score [0..1]: valid physiological vowel spacing & voiced coverage
    spacing_ok = (f2_med - f1_med >= 250.0) and (f3_med - f2_med >= 300.0)
    in_range = (200.0 <= f1_med <= 1000.0) and (700.0 <= f2_med <= 2800.0) and (1800.0 <= f3_med <= 3800.0)
    integrity = min(1.0, (0.5 if spacing_ok else 0.2) + (0.3 if in_range else 0.0) + 0.2 * min(1.0, voiced_ratio / 0.35))
    return f1_med, f2_med, f3_med, voiced_ratio, float(integrity)


def _detect_internal_silences(x: np.ndarray, sr: int = TARGET_SAMPLE_RATE) -> tuple[int, float, int]:
    """Detect internal silence runs: prosodic breaks (>180 ms) and glottal pauses (25-180 ms)."""
    frame_len = max(1, int(round(0.010 * sr)))  # 10 ms frames
    n_frames = len(x) // frame_len
    if n_frames < 5:
        return 0, 0.0, 0

    frames = x[: n_frames * frame_len].reshape(n_frames, frame_len)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-16)
    speech_ref = float(np.percentile(rms, 90))
    if speech_ref <= 1e-6:
        return 0, 0.0, 0

    # Silence threshold: -32 dB below 90th-percentile speech RMS
    thresh = speech_ref * (10.0 ** (-32.0 / 20.0))
    is_speech = rms >= thresh
    speech_idx = np.where(is_speech)[0]
    if speech_idx.size < 2:
        return 0, 0.0, 0

    first_speech = int(speech_idx[0])
    last_speech = int(speech_idx[-1])
    internal_silence = ~is_speech[first_speech : last_speech + 1]

    prosodic_breaks = 0
    glottal_pauses = 0
    max_silence_ms = 0.0
    run = 0
    for silent in internal_silence:
        if silent:
            run += 1
        elif run > 0:
            dur_ms = run * 10.0
            max_silence_ms = max(max_silence_ms, dur_ms)
            if dur_ms > PROSODIC_BREAK_MIN_MS:
                prosodic_breaks += 1
            elif dur_ms >= GLOTTAL_PAUSE_MIN_MS:
                glottal_pauses += 1
            run = 0
    if run > 0:
        dur_ms = run * 10.0
        max_silence_ms = max(max_silence_ms, dur_ms)
        if dur_ms > PROSODIC_BREAK_MIN_MS:
            prosodic_breaks += 1
        elif dur_ms >= GLOTTAL_PAUSE_MIN_MS:
            glottal_pauses += 1

    return prosodic_breaks, max_silence_ms, glottal_pauses


def _detect_abrupt_end_cut(x: np.ndarray, sr: int = TARGET_SAMPLE_RATE) -> tuple[float, float, bool]:
    """Measure last 20 ms RMS & drop to detect abrupt mid-speech cuts."""
    n_20 = max(1, int(round(0.020 * sr)))
    if x.size < 3 * n_20:
        return -120.0, 0.0, False

    overall_rms = float(np.sqrt(np.mean(x * x)))
    if overall_rms <= 1e-7:
        return -120.0, 0.0, False

    last_20 = x[-n_20:]
    prev_40 = x[-3 * n_20 : -n_20]
    last_rms = float(np.sqrt(np.mean(last_20 * last_20)))
    prev_rms = float(np.sqrt(np.mean(prev_40 * prev_40)))

    last_db = 20.0 * math.log10(max(last_rms, 1e-12))
    prev_db = 20.0 * math.log10(max(prev_rms, 1e-12))
    overall_db = 20.0 * math.log10(max(overall_rms, 1e-12))
    drop_db = prev_db - last_db

    # Abrupt cut if audio ends with active speech energy (within 25 dB of overall RMS)
    # OR if last 10ms->last 2ms has a sudden hard truncation while still energetic.
    active_at_end = last_db > (overall_db - 25.0) and last_db > -45.0
    n_5 = max(1, int(round(0.005 * sr)))
    tail_5_rms = float(np.sqrt(np.mean(x[-n_5:] ** 2)))
    tail_5_db = 20.0 * math.log10(max(tail_5_rms, 1e-12))
    unpadded_cliff = (last_db > -50.0) and (tail_5_db > -45.0)
    abrupt = bool(active_at_end or unpadded_cliff)
    return round(last_db, 3), round(drop_db, 3), abrupt


def audit_waveform(
    samples: np.ndarray,
    sample_rate: int = TARGET_SAMPLE_RATE,
) -> SpectralAuditResult:
    """Compute all Studio v2 spectrogram, formant, prosodic, and edge-cut metrics."""
    x = _to_mono_16k_float64(samples, sample_rate)
    duration_sec = float(len(x)) / float(TARGET_SAMPLE_RATE) if x.size else 0.0
    if x.size < STFT_N_FFT:
        return SpectralAuditResult(
            duration_sec=round(duration_sec, 4),
            subgrave_energy_db=-120.0,
            subgrave_energy_ratio=0.0,
            boxiness_index_db=0.0,
            harshness_band_db=-60.0,
            harshness_spectral_flatness=0.0,
            metallic_harshness_score=0.0,
            f1_median_hz=0.0,
            f2_median_hz=0.0,
            f3_median_hz=0.0,
            formant_voiced_ratio=0.0,
            formant_integrity_score=0.0,
            prosodic_break_count=0,
            max_internal_silence_ms=0.0,
            has_prosodic_break=False,
            glottal_pause_count=0,
            end_20ms_rms_db=-120.0,
            end_20ms_drop_db=0.0,
            abrupt_end_cut=False,
        )

    freqs, _, power = _compute_stft_power(x, TARGET_SAMPLE_RATE)
    frame_energy = np.sum(power, axis=0)
    peak_e = float(np.max(frame_energy)) if frame_energy.size else 0.0
    active_mask = frame_energy >= max(1e-12, peak_e * (10.0 ** (-35.0 / 10.0)))
    if not np.any(active_mask):
        active_mask = np.ones_like(frame_energy, dtype=bool)
    mean_spec = np.mean(power[:, active_mask], axis=1)

    total_e = float(np.sum(mean_spec)) + 1e-16
    subgrave_mask = freqs < 80.0
    boxy_mask = (freqs >= 250.0) & (freqs <= 400.0)
    mid_mask = (freqs >= 500.0) & (freqs <= 2500.0)
    harsh_mask = (freqs >= 4500.0) & (freqs <= 7500.0)

    e_sub = float(np.sum(mean_spec[subgrave_mask]))
    e_boxy = float(np.sum(mean_spec[boxy_mask]))
    e_mid = float(np.sum(mean_spec[mid_mask]))
    e_harsh = float(np.sum(mean_spec[harsh_mask]))

    sub_ratio = e_sub / total_e
    sub_db = 10.0 * math.log10(max(sub_ratio, 1e-12))
    boxiness_db = 10.0 * math.log10(max(e_boxy, 1e-16) / max(e_mid, 1e-16))
    harsh_band_db = 10.0 * math.log10(max(e_harsh, 1e-16) / max(e_mid, 1e-16))

    harsh_bins = np.maximum(mean_spec[harsh_mask], 1e-16)
    flatness = float(np.exp(np.mean(np.log(harsh_bins))) / np.mean(harsh_bins))
    flatness = float(np.clip(flatness, 0.0, 1.0))
    metallic_score = float(
        np.clip(0.65 * max(0.0, (harsh_band_db + 30.0) / 30.0) + 0.35 * flatness, 0.0, 1.0)
    )

    f1, f2, f3, voiced_ratio, formant_score = _extract_formants_parselmouth(x, TARGET_SAMPLE_RATE)
    prosodic_breaks, max_sil_ms, glottal_pauses = _detect_internal_silences(x, TARGET_SAMPLE_RATE)
    end_rms_db, end_drop_db, abrupt_end = _detect_abrupt_end_cut(x, TARGET_SAMPLE_RATE)
    active_ms = compute_active_speech_duration_ms(x, TARGET_SAMPLE_RATE)

    return SpectralAuditResult(
        duration_sec=round(duration_sec, 4),
        subgrave_energy_db=round(sub_db, 3),
        subgrave_energy_ratio=round(sub_ratio, 6),
        boxiness_index_db=round(boxiness_db, 3),
        harshness_band_db=round(harsh_band_db, 3),
        harshness_spectral_flatness=round(flatness, 4),
        metallic_harshness_score=round(metallic_score, 4),
        f1_median_hz=round(f1, 2),
        f2_median_hz=round(f2, 2),
        f3_median_hz=round(f3, 2),
        formant_voiced_ratio=round(voiced_ratio, 4),
        formant_integrity_score=round(formant_score, 4),
        prosodic_break_count=prosodic_breaks,
        max_internal_silence_ms=round(max_sil_ms, 2),
        has_prosodic_break=prosodic_breaks > 0,
        glottal_pause_count=glottal_pauses,
        end_20ms_rms_db=end_rms_db,
        end_20ms_drop_db=end_drop_db,
        abrupt_end_cut=abrupt_end,
        active_speech_duration_ms=active_ms,
    )


def compute_active_speech_duration_ms(
    samples: np.ndarray,
    sample_rate: int = TARGET_SAMPLE_RATE,
) -> float:
    """Compute active speech duration (ms) using 10 ms RMS frames above -32 dB of 90th-pct RMS."""
    x = _to_mono_16k_float64(samples, sample_rate)
    if x.size == 0:
        return 0.0
    frame_len = max(1, int(round(0.010 * TARGET_SAMPLE_RATE)))
    n_frames = len(x) // frame_len
    if n_frames == 0:
        return round((len(x) / float(TARGET_SAMPLE_RATE)) * 1000.0, 2) if float(np.max(np.abs(x))) > 1e-6 else 0.0
    frames = x[: n_frames * frame_len].reshape(n_frames, frame_len)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-16)
    speech_ref = float(np.percentile(rms, 90))
    if speech_ref <= 1e-6:
        return 0.0
    thresh = speech_ref * (10.0 ** (-32.0 / 20.0))
    active_frames = int(np.sum(rms >= thresh))
    return round(active_frames * 10.0, 2)


def _align_phoneme_tail_deletions(
    expected_tokens: Sequence[str],
    recognized_tokens: Sequence[str],
) -> tuple[list[str], int]:
    """Align expected vs recognized IPA tokens and count consecutive trailing deletions."""
    n = len(expected_tokens)
    m = len(recognized_tokens)
    if n == 0:
        return [], 0
    if m == 0:
        return ["DEL"] * n, n

    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        dp[i][0] = float(i)
    for j in range(1, m + 1):
        dp[0][j] = float(j)

    for i in range(1, n + 1):
        exp_nfc = unicodedata.normalize("NFC", expected_tokens[i - 1])
        for j in range(1, m + 1):
            rec_nfc = unicodedata.normalize("NFC", recognized_tokens[j - 1])
            sub_cost = 0.0 if exp_nfc == rec_nfc else 1.0
            dp[i][j] = min(
                dp[i - 1][j - 1] + sub_cost,
                dp[i - 1][j] + 1.0,
                dp[i][j - 1] + 1.0,
            )

    ops = ["DEL"] * n
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0:
            exp_nfc = unicodedata.normalize("NFC", expected_tokens[i - 1])
            rec_nfc = unicodedata.normalize("NFC", recognized_tokens[j - 1])
            sub_cost = 0.0 if exp_nfc == rec_nfc else 1.0
            if abs(dp[i][j] - (dp[i - 1][j - 1] + sub_cost)) < 1e-9:
                ops[i - 1] = "MATCH" if sub_cost == 0.0 else "SUB"
                i -= 1
                j -= 1
                continue
        if i > 0 and abs(dp[i][j] - (dp[i - 1][j] + 1.0)) < 1e-9:
            ops[i - 1] = "DEL"
            i -= 1
        else:
            j -= 1

    tail_deleted = 0
    for op in reversed(ops):
        if op == "DEL":
            tail_deleted += 1
        else:
            break
    return ops, tail_deleted


_VOWEL_NUCLEI = frozenset(
    {"a", "e", "i", "o", "u", "ɨ", "ã", "ẽ", "ĩ", "õ", "ũ", "ɨ̃", "ɛ", "ɔ", "ɐ", "ɑ", "ə", "ɪ", "ʊ"}
)


def _split_ipa_words(expected_ipa: str) -> tuple[list[list[str]], int]:
    """Split expected IPA into word token lists and estimate syllable count."""
    text = (expected_ipa or "").strip()
    if not text:
        return [], 0

    import re

    # Strip outer phonemic/phonetic slashes like "/kãuˈĩ ˈtaβa puˈpe/"
    if text.startswith("/") and text.endswith("/") and text.count("/") == 2:
        text = text[1:-1].strip()

    # Explicit word boundaries: double+ spaces, '|', or internal '/'
    if re.search(r"(\s{2,}|\||/)", text):
        raw_words = [w.strip() for w in re.split(r"(?:\s{2,}|\||/)+", text) if w.strip()]
    else:
        raw_words = [w.strip() for w in text.split() if w.strip()]

    word_token_lists: list[list[str]] = []
    for chunk in raw_words:
        toks = normalize_broad_ipa_tokens(tokenize_ipa(chunk), nfc=True)
        if toks:
            word_token_lists.append(toks)

    # If every space-separated chunk is a single phoneme (e.g. "k a t u"), treat as 1 phoneme-spaced utterance
    if len(word_token_lists) > 1 and all(len(w) == 1 for w in word_token_lists) and not re.search(r"(\s{2,}|\||/)", text):
        flat = [w[0] for w in word_token_lists]
        word_token_lists = [flat]

    all_tokens = [tok for w in word_token_lists for tok in w]
    syllable_count = sum(1 for tok in all_tokens if unicodedata.normalize("NFC", tok) in _VOWEL_NUCLEI)
    return word_token_lists, syllable_count


def evaluate_phrase_completeness(
    samples: np.ndarray,
    sample_rate: int,
    expected_ipa: str,
    recognized_ipa_or_tokens: Optional[str | Sequence[str]] = None,
    *,
    expected_duration_ms: Optional[float] = None,
    min_ms_per_phoneme: float = MIN_ACTIVE_MS_PER_PHONEME,
    min_duration_ratio: float = MIN_EXPECTED_DURATION_RATIO,
    min_words_for_duration_floor: int = MIN_WORDS_FOR_DURATION_FLOOR,
) -> PhraseCompletenessResult:
    """Mandatory end-of-phrase completeness gate: tail phoneme coverage & active duration floor."""
    word_token_lists, syllable_count = _split_ipa_words(expected_ipa)

    expected_tokens = [tok for word in word_token_lists for tok in word]
    word_count = len(word_token_lists)
    n_exp = len(expected_tokens)
    last_word_len = len(word_token_lists[-1]) if word_token_lists else 0

    recognized_tokens: list[str] = []
    tail_deleted_count = 0
    last_word_deleted = False
    tail_coverage_failed = False

    if recognized_ipa_or_tokens is not None:
        if isinstance(recognized_ipa_or_tokens, str):
            recognized_tokens = normalize_broad_ipa_tokens(tokenize_ipa(recognized_ipa_or_tokens), nfc=True)
        else:
            recognized_tokens = normalize_broad_ipa_tokens([str(t) for t in recognized_ipa_or_tokens], nfc=True)

        if n_exp > 0:
            _, tail_deleted_count = _align_phoneme_tail_deletions(expected_tokens, recognized_tokens)
            last_word_deleted = (
                (word_count >= 2 and last_word_len >= 1 and tail_deleted_count >= last_word_len)
                or (word_count == 1 and len(recognized_tokens) == 0)
            )
            tail_coverage_failed = (n_exp >= 2 and tail_deleted_count >= 2) or last_word_deleted

    active_ms = compute_active_speech_duration_ms(samples, sample_rate)
    ms_per_phoneme = round(active_ms / float(n_exp), 2) if n_exp > 0 else 0.0
    duration_ratio: Optional[float] = None
    if expected_duration_ms is not None and expected_duration_ms > 0.0:
        duration_ratio = round(active_ms / float(expected_duration_ms), 4)

    is_long_two_word = (word_count == 2) and (
        syllable_count >= MIN_TWO_WORD_SYLLABLES_FOR_DURATION_FLOOR
        or n_exp >= MIN_TWO_WORD_PHONEMES_FOR_DURATION_FLOOR
    )
    short_utterance_protected = (
        (word_count < min_words_for_duration_floor and not is_long_two_word)
        or (syllable_count <= 2)
    )
    duration_floor_failed = False
    fail_reasons: list[str] = []

    if tail_coverage_failed:
        if last_word_deleted:
            fail_reasons.append(f"last_word_deleted (tail_deleted={tail_deleted_count}/{last_word_len})")
        else:
            fail_reasons.append(f"tail_phonemes_deleted={tail_deleted_count}")

    if not short_utterance_protected and n_exp > 0:
        if ms_per_phoneme < min_ms_per_phoneme:
            duration_floor_failed = True
            fail_reasons.append(f"active_ms_per_phoneme={ms_per_phoneme:.1f} (<{min_ms_per_phoneme:.1f})")
        if duration_ratio is not None and duration_ratio < min_duration_ratio:
            duration_floor_failed = True
            fail_reasons.append(f"duration_ratio={duration_ratio:.3f} (<{min_duration_ratio:.2f})")

    passed = not (tail_coverage_failed or duration_floor_failed)
    reason = (
        "PASS: "
        + f"words={word_count}, tail_del={tail_deleted_count}, active={active_ms:.0f}ms ({ms_per_phoneme:.1f}ms/ph)"
        if passed
        else "FAIL: " + "; ".join(fail_reasons)
    )
    return PhraseCompletenessResult(
        passed=passed,
        reason=reason,
        word_count=word_count,
        expected_phoneme_count=n_exp,
        recognized_phoneme_count=len(recognized_tokens),
        tail_deleted_count=tail_deleted_count,
        last_word_deleted=last_word_deleted,
        tail_coverage_failed=tail_coverage_failed,
        active_duration_ms=active_ms,
        ms_per_phoneme=ms_per_phoneme,
        expected_duration_ms=expected_duration_ms,
        duration_ratio=duration_ratio,
        duration_floor_failed=duration_floor_failed,
        short_utterance_protected=short_utterance_protected,
    )


def audit_audio_file(audio_path: Path | str) -> SpectralAuditResult:
    """Load WAV/FLAC and run `audit_waveform`."""
    data, sr = sf.read(str(audio_path), dtype="float64")
    return audit_waveform(data, sr)


def build_navarro_spectral_profile(
    navarro_dir: Optional[Path | str] = None,
    output_path: Optional[Path | str] = None,
    max_files: int = 64,
) -> dict[str, Any]:
    """Build aggregate spectral & formant profile from up to 64 Navarro real recordings."""
    src_dir = Path(navarro_dir) if navarro_dir is not None else NAVARRO_REAL_DIR
    wav_files = sorted(src_dir.rglob("*.wav"))[:max_files]
    if not wav_files:
        raise FileNotFoundError(f"No Navarro WAV files found in {src_dir}")

    results: list[dict[str, Any]] = []
    mean_specs_db: list[np.ndarray] = []
    freqs_ref: Optional[np.ndarray] = None

    for wav_path in wav_files:
        data, sr = sf.read(str(wav_path), dtype="float64")
        x = _to_mono_16k_float64(data, sr)
        if x.size < STFT_N_FFT:
            continue
        res = audit_waveform(x, TARGET_SAMPLE_RATE).to_dict()
        results.append(res)

        freqs, _, power = _compute_stft_power(x, TARGET_SAMPLE_RATE)
        freqs_ref = freqs
        mean_pow = np.mean(power, axis=1)
        mean_specs_db.append(10.0 * np.log10(np.maximum(mean_pow, 1e-12)))

    if not results or freqs_ref is None:
        raise ValueError(f"No valid Navarro recordings found in {src_dir}")

    numeric_keys = [
        "subgrave_energy_db",
        "boxiness_index_db",
        "harshness_band_db",
        "harshness_spectral_flatness",
        "metallic_harshness_score",
        "f1_median_hz",
        "f2_median_hz",
        "f3_median_hz",
        "formant_integrity_score",
    ]
    summary: dict[str, Any] = {}
    for k in numeric_keys:
        vals = [float(r[k]) for r in results if float(r[k]) != 0.0 or "db" in k or "score" in k]
        arr = np.asarray(vals if vals else [0.0], dtype=np.float64)
        summary[k] = {
            "mean": round(float(np.mean(arr)), 4),
            "std": round(float(np.std(arr)), 4),
            "p10": round(float(np.percentile(arr, 10)), 4),
            "p90": round(float(np.percentile(arr, 90)), 4),
        }

    profile: dict[str, Any] = {
        "sample_rate": TARGET_SAMPLE_RATE,
        "num_recordings": len(results),
        "metrics_summary": summary,
        "freqs_hz": [round(float(f), 4) for f in freqs_ref],
        "mean_spectrum_db": [round(float(v), 4) for v in np.mean(np.vstack(mean_specs_db), axis=0)],
    }

    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    return profile


def compare_against_navarro(
    audit_result: SpectralAuditResult | dict[str, Any],
    navarro_profile: dict[str, Any],
) -> dict[str, float]:
    """Compute metric deltas (sample - navarro_mean) against Navarro profile."""
    res = audit_result.to_dict() if isinstance(audit_result, SpectralAuditResult) else audit_result
    summary = navarro_profile.get("metrics_summary", {})
    deltas: dict[str, float] = {}
    for key in (
        "subgrave_energy_db",
        "boxiness_index_db",
        "harshness_band_db",
        "harshness_spectral_flatness",
        "metallic_harshness_score",
        "f1_median_hz",
        "f2_median_hz",
        "f3_median_hz",
        "formant_integrity_score",
    ):
        if key in res and key in summary:
            deltas[f"delta_{key}"] = round(float(res[key]) - float(summary[key]["mean"]), 4)
    return deltas


def _mean_spectrogram_for_files(paths: Sequence[Path | str]) -> tuple[np.ndarray, np.ndarray]:
    """Compute mean time-frequency spectrogram (freq x time_frames) in dB across files."""
    specs: list[np.ndarray] = []
    freqs_ref: Optional[np.ndarray] = None
    target_frames = 64
    for p in paths:
        data, sr = sf.read(str(p), dtype="float64")
        x = _to_mono_16k_float64(data, sr)
        if x.size < STFT_N_FFT:
            continue
        freqs, _, power = _compute_stft_power(x, TARGET_SAMPLE_RATE)
        freqs_ref = freqs
        db = 10.0 * np.log10(np.maximum(power, 1e-12))
        # Resample time axis to fixed width for visual comparison
        idx = np.linspace(0, db.shape[1] - 1, target_frames).astype(int)
        specs.append(db[:, idx])
    if not specs or freqs_ref is None:
        return np.zeros((STFT_N_FFT // 2 + 1, target_frames)), np.linspace(0, 8000, STFT_N_FFT // 2 + 1)
    return np.mean(np.stack(specs, axis=0), axis=0), freqs_ref


def generate_pre_b41k_comparison(
    raw_paths: Sequence[Path | str],
    mastered_paths: Sequence[Path | str],
    navarro_profile_or_dir: Path | str | dict[str, Any] = NAVARRO_REAL_DIR,
    output_png_path: Path | str = "pre_b41k_comparison.png",
    output_json_path: Path | str = "pre_b41k_spectral_report.json",
) -> dict[str, Any]:
    """Generate pre_b41k_spectral_report.json with deltas and pre_b41k_comparison.png (graceful fallback)."""
    if isinstance(navarro_profile_or_dir, dict):
        navarro_profile = navarro_profile_or_dir
    else:
        p = Path(navarro_profile_or_dir)
        if p.is_file():
            navarro_profile = json.loads(p.read_text(encoding="utf-8"))
        else:
            navarro_profile = build_navarro_spectral_profile(navarro_dir=p)

    raw_audits = [audit_audio_file(p).to_dict() for p in raw_paths]
    mastered_audits = [audit_audio_file(p).to_dict() for p in mastered_paths]

    def _agg(items: list[dict[str, Any]]) -> dict[str, float]:
        if not items:
            return {}
        keys = [
            "subgrave_energy_db",
            "boxiness_index_db",
            "harshness_band_db",
            "harshness_spectral_flatness",
            "metallic_harshness_score",
            "f1_median_hz",
            "f2_median_hz",
            "f3_median_hz",
            "formant_integrity_score",
        ]
        return {k: round(float(np.mean([float(it[k]) for it in items])), 4) for k in keys}

    raw_mean = _agg(raw_audits)
    mastered_mean = _agg(mastered_audits)
    raw_vs_navarro = compare_against_navarro(raw_mean, navarro_profile) if raw_mean else {}
    mastered_vs_navarro = compare_against_navarro(mastered_mean, navarro_profile) if mastered_mean else {}
    mastering_deltas = {
        k: round(mastered_mean[k] - raw_mean[k], 4)
        for k in raw_mean
        if k in mastered_mean
    }

    png_generated = False
    png_fallback_reason: Optional[str] = None
    out_png = Path(output_png_path)
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt  # type: ignore[import-not-found]

        raw_spec, freqs = _mean_spectrogram_for_files(raw_paths)
        mast_spec, _ = _mean_spectrogram_for_files(mastered_paths)
        nav_spec_1d = np.asarray(navarro_profile.get("mean_spectrum_db", []), dtype=np.float64)
        nav_spec = (
            np.tile(nav_spec_1d[:, None], (1, raw_spec.shape[1]))
            if nav_spec_1d.size == len(freqs)
            else mast_spec
        )

        fig, axes = plt.subplots(1, 3, figsize=(15, 4), sharey=True)
        for ax, spec, title in zip(
            axes,
            [raw_spec, mast_spec, nav_spec],
            ["b40k Raw Mean", "b40k Mastered Mean", "Navarro 64 Mean"],
        ):
            ax.imshow(
                spec,
                aspect="auto",
                origin="lower",
                extent=[0, 1, float(freqs[0]), float(freqs[-1])],
                cmap="magma",
                vmin=-90,
                vmax=-10,
            )
            ax.set_title(title)
            ax.set_xlabel("Normalized Time")
        axes[0].set_ylabel("Frequency (Hz)")
        fig.tight_layout()
        out_png.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(str(out_png), dpi=150)
        plt.close(fig)
        png_generated = True
    except ImportError:
        png_fallback_reason = "matplotlib not installed"
        logger.warning("matplotlib not installed; skipping PNG generation for %s", out_png)
    except Exception as exc:
        png_fallback_reason = f"matplotlib render failed: {exc}"
        logger.warning("Failed to generate %s: %s", out_png, exc)

    report: dict[str, Any] = {
        "num_raw": len(raw_paths),
        "num_mastered": len(mastered_paths),
        "navarro_num_recordings": navarro_profile.get("num_recordings", 0),
        "raw_mean": raw_mean,
        "mastered_mean": mastered_mean,
        "mastering_deltas": mastering_deltas,
        "raw_vs_navarro_deltas": raw_vs_navarro,
        "mastered_vs_navarro_deltas": mastered_vs_navarro,
        "png_generated": png_generated,
        "png_path": str(out_png) if png_generated else None,
        "png_fallback_reason": png_fallback_reason,
        "raw_per_file": raw_audits,
        "mastered_per_file": mastered_audits,
    }

    out_json = Path(output_json_path)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report

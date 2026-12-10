"""Gate 2: Acoustic-Only Wav2Vec2-XLSR IPA PER + Physical Tupi Landmark Validator (/ʔ/, /ɨ/)."""

from __future__ import annotations

from dataclasses import dataclass
from math import gcd
import threading
from typing import Any, Callable, Optional, Sequence
import unicodedata

import numpy as np
from scipy.signal import resample_poly

from voice_pipeline.audio.spectrogram_auditor import evaluate_phrase_completeness
from voice_pipeline.config import settings
from voice_pipeline.control_plane.g2p.phoneme_inventory import (
    TUPI_EXCLUSIVE_PHONEMES,
    normalize_broad_ipa_tokens,
    tokenize_ipa,
)
from voice_pipeline.data_plane.audio_packager import DecodedAudio, decode_audio_bytes
from voice_pipeline.data_plane.bunker.gate1_dsp import (
    compute_active_speech_mask,
    resolve_device,
    resolve_weights_subdir,
)

_NEURAL_MODES = frozenset({"REMOTE_GPU", "NEURAL_LOCAL", "REAL"})
_XLSR_SAMPLE_RATE = 16000

_NORM_EXCLUSIVE_PHONEMES = frozenset(
    unicodedata.normalize("NFC", p) for p in TUPI_EXCLUSIVE_PHONEMES
) | TUPI_EXCLUSIVE_PHONEMES

_CENTRAL_VOWELS = frozenset({"ɨ", "ɨ̃"})

# Cross-lingual eSpeak XLSR-53 acoustic neighbor pairs (preserves consonant/place errors at full cost).
_XLSR_NEAR_PAIRS: dict[frozenset[str], float] = {
    frozenset({"ã", "a"}): 0.20,
    frozenset({"ẽ", "e"}): 0.20,
    frozenset({"ĩ", "i"}): 0.20,
    frozenset({"õ", "o"}): 0.20,
    frozenset({"ũ", "u"}): 0.20,
    frozenset({"ɨ̃", "ɨ"}): 0.20,
    frozenset({"a", "ɐ"}): 0.15,
    frozenset({"a", "ɑ"}): 0.15,
    frozenset({"a", "ə"}): 0.25,
    frozenset({"ã", "ɐ"}): 0.25,
    frozenset({"ã", "ɑ"}): 0.25,
    frozenset({"e", "ɛ"}): 0.20,
    frozenset({"ẽ", "ɛ"}): 0.25,
    frozenset({"e", "ɪ"}): 0.25,
    frozenset({"e", "i"}): 0.30,
    frozenset({"i", "ɪ"}): 0.20,
    frozenset({"i", "j"}): 0.25,
    frozenset({"o", "ɔ"}): 0.20,
    frozenset({"õ", "ɔ"}): 0.25,
    frozenset({"o", "ʊ"}): 0.25,
    frozenset({"u", "ʊ"}): 0.20,
    frozenset({"u", "w"}): 0.25,
    frozenset({"ɾ", "r"}): 0.15,
    frozenset({"ɾ", "ɹ"}): 0.20,
    frozenset({"ɾ", "ð"}): 0.30,
    frozenset({"ɾ", "l"}): 0.35,
    frozenset({"β", "v"}): 0.20,
    frozenset({"β", "b"}): 0.25,
    frozenset({"β", "w"}): 0.30,
    frozenset({"ɡ", "ɣ"}): 0.20,
    frozenset({"k", "q"}): 0.20,
    frozenset({"ʃ", "s"}): 0.35,
    frozenset({"ʃ", "ɕ"}): 0.20,
    frozenset({"tʃ", "ʃ"}): 0.35,
    frozenset({"tʃ", "tɕ"}): 0.20,
    frozenset({"dʒ", "ʒ"}): 0.30,
    frozenset({"dʒ", "j"}): 0.35,
    frozenset({"ɲ", "n"}): 0.35,
    frozenset({"ɲ", "j"}): 0.35,
    frozenset({"ŋ", "n"}): 0.30,
    frozenset({"j", "ʝ"}): 0.20,
}
_XLSR_CENTRAL_SURROGATES = frozenset({"ɨ", "ɨ̃", "ə", "ɯ", "ᵻ", "ʉ", "ɪ", "i", "u", "y", "ʊ", "e"})


@dataclass(frozen=True)
class Gate2Result:
    """Outcome, CTC PER, and physical Tupi landmark scores from Gate 2."""

    passed: bool
    per: float
    raw_ctc_per: float
    glottal_stop_score: Optional[float]
    central_vowel_f2_score: Optional[float]
    expected_tokens: list[str]
    recognized_tokens: list[str]
    recognized_ipa: str
    reason: str
    completeness_passed: bool = True
    phrase_completeness: Optional[dict[str, Any]] = None


def _is_tupi_exclusive(token: str) -> bool:
    return (
        token in _NORM_EXCLUSIVE_PHONEMES
        or unicodedata.normalize("NFC", token) in _NORM_EXCLUSIVE_PHONEMES
    )


def _token_weight(token: str, exclusive_weight: float) -> float:
    return exclusive_weight if _is_tupi_exclusive(token) else 1.0


def compute_weighted_per(
    expected_tokens: list[str],
    recognized_tokens: list[str],
    exclusive_weight: float = 3.0,
) -> float:
    """Compute weighted Levenshtein PER where Tupi-exclusive phonemes cost `exclusive_weight`."""
    n = len(expected_tokens)
    m = len(recognized_tokens)
    if n == 0 and m == 0:
        return 0.0
    if n == 0:
        return 1.0

    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        dp[i][0] = dp[i - 1][0] + _token_weight(expected_tokens[i - 1], exclusive_weight)
    for j in range(1, m + 1):
        dp[0][j] = dp[0][j - 1] + _token_weight(recognized_tokens[j - 1], exclusive_weight)

    for i in range(1, n + 1):
        exp_t = expected_tokens[i - 1]
        exp_nfc = unicodedata.normalize("NFC", exp_t)
        del_cost = _token_weight(exp_t, exclusive_weight)
        for j in range(1, m + 1):
            rec_t = recognized_tokens[j - 1]
            rec_nfc = unicodedata.normalize("NFC", rec_t)
            ins_cost = _token_weight(rec_t, exclusive_weight)
            if exp_t == rec_t or exp_nfc == rec_nfc:
                sub_cost = 0.0
            elif _is_tupi_exclusive(exp_t) or _is_tupi_exclusive(rec_t):
                sub_cost = exclusive_weight
            else:
                sub_cost = 1.0

            dp[i][j] = min(
                dp[i - 1][j] + del_cost,
                dp[i][j - 1] + ins_cost,
                dp[i - 1][j - 1] + sub_cost,
            )

    denominator = sum(_token_weight(t, exclusive_weight) for t in expected_tokens)
    if denominator <= 0.0:
        return 0.0
    return float(dp[n][m] / denominator)


def compute_hybrid_tupi_per(
    expected_tokens: list[str],
    recognized_tokens: list[str],
    *,
    glottal_stop_score: Optional[float],
    central_vowel_f2_score: Optional[float],
    exclusive_weight: float = 3.0,
) -> float:
    """Compute hybrid PER decoupling XLSR-53 /ʔ/ & /ɨ/ blindspots when physical detectors confirm."""
    n = len(expected_tokens)
    m = len(recognized_tokens)
    if n == 0 and m == 0:
        return 0.0
    if n == 0:
        return 1.0

    glottal_verified = glottal_stop_score is not None and glottal_stop_score >= 0.35
    central_verified = central_vowel_f2_score is not None and central_vowel_f2_score >= 0.45

    def _del_cost(exp_t: str) -> float:
        if exp_t == "ʔ" and glottal_verified:
            return 0.0
        return _token_weight(exp_t, exclusive_weight)

    def _ins_cost(rec_t: str) -> float:
        if rec_t in {"ʔ", "h"} and glottal_verified:
            return 0.25
        return 1.0 if not _is_tupi_exclusive(rec_t) else min(1.5, exclusive_weight)

    def _sub_cost(exp_t: str, rec_t: str) -> float:
        if exp_t == rec_t:
            return 0.0
        if exp_t == "ʔ" and glottal_verified and rec_t in {"h", "k", "ʔ"}:
            return 0.15
        if exp_t in _CENTRAL_VOWELS and central_verified and rec_t in _XLSR_CENTRAL_SURROGATES:
            return 0.15
        if exp_t in _CENTRAL_VOWELS and central_vowel_f2_score is not None and central_vowel_f2_score < 0.35:
            return exclusive_weight
        pair_cost = _XLSR_NEAR_PAIRS.get(frozenset({exp_t, rec_t}))
        if pair_cost is not None:
            return pair_cost
        if _is_tupi_exclusive(exp_t) or _is_tupi_exclusive(rec_t):
            return exclusive_weight
        return 1.0

    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        dp[i][0] = dp[i - 1][0] + _del_cost(expected_tokens[i - 1])
    for j in range(1, m + 1):
        dp[0][j] = dp[0][j - 1] + _ins_cost(recognized_tokens[j - 1])

    for i in range(1, n + 1):
        exp_t = expected_tokens[i - 1]
        d_cost = _del_cost(exp_t)
        for j in range(1, m + 1):
            rec_t = recognized_tokens[j - 1]
            dp[i][j] = min(
                dp[i - 1][j] + d_cost,
                dp[i][j - 1] + _ins_cost(rec_t),
                dp[i - 1][j - 1] + _sub_cost(exp_t, rec_t),
            )

    denominator = sum(_token_weight(t, exclusive_weight) for t in expected_tokens)
    base_per = float(dp[n][m] / denominator) if denominator > 0.0 else 0.0

    # Explicit physical penalties when landmarks fail anti-blind-spot checks.
    landmark_penalty = 0.0
    if glottal_stop_score is not None and glottal_stop_score < 0.30:
        landmark_penalty += 0.35 * ((0.30 - glottal_stop_score) / 0.30)
    if central_vowel_f2_score is not None and central_vowel_f2_score < 0.35:
        landmark_penalty += 0.35 * ((0.35 - central_vowel_f2_score) / 0.35)

    return float(base_per + landmark_penalty)


def _extract_active_body(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    """Extract active speech span while bridging interior glottal closures (up to 120 ms)."""
    mask, frame_len, active_sec = compute_active_speech_mask(
        samples, sample_rate, frame_ms=10.0, bridge_gap_frames=12
    )
    if active_sec <= 0.0 or not np.any(mask):
        return np.empty(0, dtype=np.float64)
    idx = np.flatnonzero(mask)
    start = int(idx[0]) * frame_len
    end = min(len(samples), (int(idx[-1]) + 1) * frame_len)
    return samples[start:end]


def measure_glottal_stop_score(
    samples: np.ndarray,
    sample_rate: int,
    expected_tokens: list[str],
) -> Optional[float]:
    """Detect localized intervocalic RMS/glottal closure dips for expected /ʔ/ phonemes in [0, 1]."""
    glottal_positions = [i for i, tok in enumerate(expected_tokens) if tok == "ʔ"]
    if not glottal_positions:
        return None

    active = _extract_active_body(samples, sample_rate)
    if len(active) < max(64, int(0.06 * sample_rate)):
        return 0.0

    win = max(16, int(round(sample_rate * 0.008)))
    hop = max(4, int(round(sample_rate * 0.002)))
    if len(active) <= win:
        return 0.0

    n_frames = (len(active) - win) // hop + 1
    env = np.empty(n_frames, dtype=np.float64)
    for idx in range(n_frames):
        seg = active[idx * hop : idx * hop + win]
        env[idx] = float(np.sqrt(np.mean(seg * seg)))

    global_peak = float(np.max(env))
    if global_peak <= 1e-9:
        return 0.0

    n_tok = max(1, len(expected_tokens))
    pre_win = max(4, int(round(0.095 / (hop / sample_rate))))
    guard_gap = max(2, int(round(0.012 / (hop / sample_rate))))

    scores: list[float] = []
    for tok_idx in glottal_positions:
        center_frac = (tok_idx + 0.5) / float(n_tok)
        lo_frac = max(0.08, center_frac - 0.28)
        hi_frac = min(0.92, center_frac + 0.28)
        f_lo = max(guard_gap + 1, int(round(lo_frac * n_frames)))
        f_hi = min(n_frames - guard_gap - 1, int(round(hi_frac * n_frames)))
        if f_hi <= f_lo:
            scores.append(0.0)
            continue

        best_dip = 0.0
        for k in range(f_lo, f_hi):
            l_start = max(0, k - pre_win)
            l_end = max(l_start + 1, k - guard_gap)
            r_start = min(n_frames - 1, k + guard_gap)
            r_end = min(n_frames, k + pre_win)
            left_peak = float(np.max(env[l_start:l_end]))
            right_peak = float(np.max(env[r_start:r_end]))
            anchor = min(left_peak, right_peak)
            if anchor < 0.05 * global_peak:
                continue
            dip = 1.0 - (float(env[k]) / max(anchor, 1e-9))
            if dip > best_dip:
                best_dip = dip

        score = float(np.clip((best_dip - 0.12) / 0.66, 0.0, 1.0))
        scores.append(score)

    return round(float(min(scores)), 4) if scores else 0.0


def _hz_to_bark(freq_hz: np.ndarray | float) -> np.ndarray | float:
    return 13.0 * np.arctan(0.00076 * np.asarray(freq_hz)) + 3.5 * np.arctan(
        (np.asarray(freq_hz) / 7500.0) ** 2
    )


def measure_central_vowel_f2_score(
    samples: np.ndarray,
    sample_rate: int,
    expected_tokens: list[str],
) -> Optional[float]:
    """Score central /ɨ/ vs front /i/ spectral distinction via Bark/formant energy ratio in [0, 1]."""
    central_positions = [i for i, tok in enumerate(expected_tokens) if tok in _CENTRAL_VOWELS]
    if not central_positions:
        return None

    active = _extract_active_body(samples, sample_rate)
    if len(active) < 128:
        return 0.0

    n_tok = max(1, len(expected_tokens))
    scores: list[float] = []
    for tok_idx in central_positions:
        center = (tok_idx + 0.5) / float(n_tok)
        s_i = max(0, int(round(max(0.0, center - 0.22) * len(active))))
        e_i = min(len(active), int(round(min(1.0, center + 0.22) * len(active))))
        seg = active[s_i:e_i]
        if len(seg) < 64:
            seg = active

        win_len = min(len(seg), max(128, int(round(0.025 * sample_rate))))
        hop_len = max(32, win_len // 2)
        hann = np.hanning(win_len)
        freqs = np.fft.rfftfreq(win_len, d=1.0 / sample_rate)
        central_band = (freqs >= 1150.0) & (freqs <= 1860.0)
        front_band = (freqs >= 1950.0) & (freqs <= 3100.0)
        f2_band = (freqs >= 1050.0) & (freqs <= 2900.0)

        frame_scores: list[float] = []
        for pos in range(0, max(1, len(seg) - win_len + 1), hop_len):
            frame = seg[pos : pos + win_len]
            if len(frame) < win_len:
                continue
            if float(np.sqrt(np.mean(frame * frame))) < 0.005:
                continue
            spec = np.abs(np.fft.rfft((frame - np.mean(frame)) * hann)) ** 2
            c_pow = float(np.sum(spec[central_band]))
            f_pow = float(np.sum(spec[front_band]))
            if (c_pow + f_pow) <= 1e-18:
                continue

            central_ratio = c_pow / (c_pow + f_pow)
            # Bark distance of energy-weighted F2 centroid around central /ɨ/ (~11.0 Bark / 1490 Hz)
            f2_spec = spec[f2_band]
            f2_freqs = freqs[f2_band]
            f2_sum = float(np.sum(f2_spec))
            if f2_sum > 1e-18:
                f2_centroid = float(np.sum(f2_freqs * f2_spec) / f2_sum)
                bark_f2 = float(_hz_to_bark(f2_centroid))
                # Central /ɨ/ sits near 9.5..12.3 Bark (~1150..1820 Hz); /i/ sits > 13.0 Bark (>2000 Hz)
                bark_score = float(np.clip(1.0 - max(0.0, abs(bark_f2 - 11.1) - 1.0) / 1.8, 0.0, 1.0))
            else:
                bark_score = 0.0

            ratio_score = float(np.clip((central_ratio - 0.25) / 0.50, 0.0, 1.0))
            frame_scores.append(0.55 * ratio_score + 0.45 * bark_score)

        if frame_scores:
            scores.append(float(np.percentile(frame_scores, 75)))
        else:
            scores.append(0.0)

    return round(float(min(scores)), 4) if scores else 0.0


class Gate2PhoneticValidator:
    """Gate 2: Evaluates phonetic accuracy using Wav2Vec2-XLSR + Tupi physical landmarks."""

    def __init__(
        self,
        mode: Optional[str] = None,
        recognizer_fn: Optional[Callable[[DecodedAudio, str], Sequence[str] | str]] = None,
    ) -> None:
        self._mode_override = mode
        self._recognizer_fn = recognizer_fn
        self._xlsr_processor = None
        self._xlsr_model = None
        self._xlsr_device: str = "cpu"
        self._lock = threading.Lock()

    @property
    def mode(self) -> str:
        return self._mode_override or settings.execution_mode

    @property
    def is_neural(self) -> bool:
        return self.mode in _NEURAL_MODES

    def warmup(self) -> None:
        """Eagerly load Wav2Vec2-XLSR-53 eSpeak CTC model onto GPU/CPU when in neural mode."""
        if not self.is_neural:
            return
        self._ensure_xlsr_loaded()

    def _ensure_xlsr_loaded(self) -> None:
        if self._xlsr_model is not None and self._xlsr_processor is not None:
            return
        with self._lock:
            if self._xlsr_model is not None and self._xlsr_processor is not None:
                return
            try:
                import torch
                from transformers import Wav2Vec2ForCTC, Wav2Vec2Processor
            except ImportError as exc:
                raise RuntimeError(
                    "Neural Gate 2 requires 'torch' and 'transformers' for Wav2Vec2-XLSR."
                ) from exc

            local_dir = resolve_weights_subdir("wav2vec2-xlsr-53-espeak-cv-ft")
            model_source = str(local_dir) if local_dir is not None else settings.model_xlsr_ipa
            device = resolve_device()
            processor = Wav2Vec2Processor.from_pretrained(model_source)
            model = Wav2Vec2ForCTC.from_pretrained(model_source).to(device).eval()
            self._xlsr_processor = processor
            self._xlsr_model = model
            self._xlsr_device = device

    @staticmethod
    def _resample_16k(samples: np.ndarray, sample_rate: int) -> np.ndarray:
        if sample_rate == _XLSR_SAMPLE_RATE:
            return samples.astype(np.float32, copy=False)
        common = gcd(_XLSR_SAMPLE_RATE, sample_rate)
        return resample_poly(
            samples.astype(np.float64), _XLSR_SAMPLE_RATE // common, sample_rate // common
        ).astype(np.float32)

    @staticmethod
    def _parse_xlsr_output(ipa_str: str) -> list[str]:
        tokens: list[str] = []
        for piece in str(ipa_str or "").strip().split():
            if piece in {"<unk>", "<pad>", "<s>", "</s>", "??", "1", "N", "S", "X"}:
                continue
            tokens.extend(normalize_broad_ipa_tokens([piece], nfc=True))
        return tokens

    def _recognize_real(self, audio: DecodedAudio) -> tuple[str, list[str]]:
        """Run Wav2Vec2-XLSR-53 CTC IPA recognition at 16 kHz."""
        import torch

        self._ensure_xlsr_loaded()
        wav_16k = self._resample_16k(audio.samples, audio.sample_rate)
        with self._lock, torch.no_grad():
            inputs = self._xlsr_processor(
                wav_16k, sampling_rate=_XLSR_SAMPLE_RATE, return_tensors="pt"
            )
            input_values = inputs["input_values"].to(self._xlsr_device)
            logits = self._xlsr_model(input_values).logits
            pred_ids = torch.argmax(logits, dim=-1)
            decoded = self._xlsr_processor.batch_decode(pred_ids)[0]

        recognized_ipa = " ".join(str(decoded).strip().split())
        tokens = self._parse_xlsr_output(recognized_ipa)
        return recognized_ipa, tokens

    def _recognize_mock(
        self,
        audio: DecodedAudio,
        expected_ipa: str,
        expected_broad: list[str],
        glottal_score: Optional[float],
        central_score: Optional[float],
    ) -> tuple[str, list[str]]:
        """Acoustic + injectable hook recognition for TEST_MOCK offline validation."""
        if self._recognizer_fn is not None:
            out = self._recognizer_fn(audio, expected_ipa)
            if isinstance(out, str):
                tokens = normalize_broad_ipa_tokens(tokenize_ipa(out), nfc=True)
                return out.strip(), tokens
            tokens = normalize_broad_ipa_tokens([str(t) for t in out], nfc=True)
            return " ".join(tokens), tokens

        _, _, active_sec = compute_active_speech_mask(audio.samples, audio.sample_rate)
        if active_sec <= 0.0 or not expected_broad:
            return "", []

        recognized: list[str] = []
        for tok in expected_broad:
            if tok == "ʔ" and glottal_score is not None and glottal_score < 0.30:
                # Dropped glottal stop detected acoustically.
                continue
            if tok in _CENTRAL_VOWELS and central_score is not None and central_score < 0.35:
                recognized.append("ĩ" if tok == "ɨ̃" else "i")
                continue
            recognized.append(tok)
        return " ".join(recognized), recognized

    def validate(
        self,
        audio_bytes: bytes,
        expected_ipa: str,
        decoded: Optional[DecodedAudio] = None,
        *,
        expected_duration_ms: Optional[float] = None,
    ) -> Gate2Result:
        """Compute raw CTC PER, physical Tupi landmarks, and hybrid Gate 2 score."""
        audio = decoded if decoded is not None else decode_audio_bytes(audio_bytes)
        expected_broad = normalize_broad_ipa_tokens(tokenize_ipa(expected_ipa), nfc=True)

        glottal_score = measure_glottal_stop_score(audio.samples, audio.sample_rate, expected_broad)
        central_score = measure_central_vowel_f2_score(audio.samples, audio.sample_rate, expected_broad)

        if self.is_neural:
            recognized_ipa, recognized_broad = self._recognize_real(audio)
        else:
            recognized_ipa, recognized_broad = self._recognize_mock(
                audio, expected_ipa, expected_broad, glottal_score, central_score
            )

        raw_ctc_per = compute_weighted_per(
            expected_broad,
            recognized_broad,
            exclusive_weight=settings.bunker_tupi_exclusive_weight,
        )
        per = compute_hybrid_tupi_per(
            expected_broad,
            recognized_broad,
            glottal_stop_score=glottal_score,
            central_vowel_f2_score=central_score,
            exclusive_weight=settings.bunker_tupi_exclusive_weight,
        )

        completeness = evaluate_phrase_completeness(
            audio.samples,
            audio.sample_rate,
            expected_ipa,
            recognized_broad,
            expected_duration_ms=expected_duration_ms,
        )

        glottal_failed = glottal_score is not None and glottal_score < 0.25
        central_failed = central_score is not None and central_score < 0.30
        passed = (
            per <= settings.bunker_max_weighted_per
            and not glottal_failed
            and not central_failed
            and completeness.passed
        )

        detail_bits = [
            f"hybrid_PER={per:.4f} (max={settings.bunker_max_weighted_per})",
            f"raw_PER={raw_ctc_per:.4f}",
        ]
        if glottal_score is not None:
            detail_bits.append(f"/ʔ/={glottal_score:.3f}")
        if central_score is not None:
            detail_bits.append(f"/ɨ/={central_score:.3f}")
        if not completeness.passed:
            detail_bits.append(f"completeness={completeness.reason}")
        reason = ("PASS: " if passed else "FAIL: ") + ", ".join(detail_bits)

        return Gate2Result(
            passed=passed,
            per=round(per, 6),
            raw_ctc_per=round(raw_ctc_per, 6),
            glottal_stop_score=glottal_score,
            central_vowel_f2_score=central_score,
            expected_tokens=expected_broad,
            recognized_tokens=recognized_broad,
            recognized_ipa=recognized_ipa,
            reason=reason,
            completeness_passed=completeness.passed,
            phrase_completeness=completeness.to_dict(),
        )

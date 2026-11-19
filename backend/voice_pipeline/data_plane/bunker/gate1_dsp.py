"""Gate 1: DSP, LUFS, and Speech-Rate Sanity Validator supporting lossless WAV and FLAC."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Optional

import numpy as np

from voice_pipeline.config import settings
from voice_pipeline.control_plane.g2p.phoneme_inventory import tokenize_ipa
from voice_pipeline.data_plane.audio_packager import (
    DecodedAudio,
    decode_audio_bytes,
    measure_integrated_lufs,
)

DecodedWav = DecodedAudio

MIN_ACTIVE_SPEECH_SEC = 0.18
MIN_PLAUSIBLE_LUFS = -35.0
MAX_PLAUSIBLE_LUFS = -8.0


def resolve_device(preferred: Optional[str] = None) -> str:
    """Return CUDA device string when torch CUDA is available, else CPU (safe without torch)."""
    if preferred:
        return preferred
    try:
        import torch  # type: ignore[import-not-found]

        if torch.cuda.is_available():
            return "cuda:0"
    except Exception:
        pass
    return "cpu"


def resolve_weights_subdir(subdir: str, explicit_dir: Optional[Path] = None) -> Optional[Path]:
    """Locate pre-downloaded Node 2 local weights directory if present on disk."""
    candidates: list[Path] = []
    if explicit_dir is not None:
        exp = Path(explicit_dir)
        candidates.append(exp / subdir)
        candidates.append(exp)
    env_root = os.environ.get("TUPI_NODE2_WEIGHTS_DIR", "").strip()
    if env_root:
        candidates.append(Path(env_root) / subdir)
    repo_root = Path(__file__).resolve().parents[4]
    candidates.extend(
        [
            Path("/content/tupilingo/models") / subdir,
            Path("/content/tupilingo/weights") / subdir,
            repo_root / "weights" / subdir,
            Path(r"C:\TupiLingoNode2\weights") / subdir,
            Path("/app/weights") / subdir,
            Path.home() / "tupilingo_weights" / subdir,
        ]
    )
    for cand in candidates:
        if cand.exists() and cand.is_dir():
            return cand
    return None


@dataclass(frozen=True)
class Gate1Result:
    """Outcome and DSP diagnostics from Gate 1."""

    passed: bool
    reason: str
    peak: float
    dc_offset: float
    rms: float
    active_rms: float
    lufs: float
    active_speech_sec: float
    phonemes_per_sec: float
    sample_rate: int
    duration_sec: float


def decode_wav_bytes(audio_bytes: bytes) -> DecodedAudio:
    """Decode lossless RIFF/WAVE or FLAC audio bytes into normalized mono float64 samples."""
    return decode_audio_bytes(audio_bytes)


def compute_active_speech_mask(
    samples: np.ndarray,
    sample_rate: int,
    frame_ms: float = 10.0,
    bridge_gap_frames: int = 7,
) -> tuple[np.ndarray, int, float]:
    """Return boolean active-frame mask, frame sample length, and active speech seconds."""
    frame_len = max(1, int(round(sample_rate * (frame_ms / 1000.0))))
    n_frames = len(samples) // frame_len
    if n_frames == 0:
        return np.zeros(0, dtype=bool), frame_len, 0.0

    framed = samples[: n_frames * frame_len].reshape(n_frames, frame_len)
    frame_rms = np.sqrt(np.mean(framed**2, axis=1))
    ref_rms = float(np.percentile(frame_rms, 95))
    silence_thresh = max(0.003, 0.04 * ref_rms)
    active = frame_rms > silence_thresh

    if not np.any(active):
        return active, frame_len, 0.0

    # Bridge brief interior consonant/glottal closures (<= ~70 ms) without including edge margins.
    indices = np.flatnonzero(active)
    first_idx, last_idx = int(indices[0]), int(indices[-1])
    bridged = active.copy()
    if bridge_gap_frames > 0 and last_idx > first_idx:
        gap_start: Optional[int] = None
        for idx in range(first_idx, last_idx + 1):
            if not bridged[idx]:
                if gap_start is None:
                    gap_start = idx
            elif gap_start is not None:
                if (idx - gap_start) <= bridge_gap_frames:
                    bridged[gap_start:idx] = True
                gap_start = None

    active_sec = float(np.sum(bridged)) * (frame_len / float(sample_rate))
    return bridged, frame_len, active_sec


class Gate1DSPValidator:
    """Gate 1: Validates waveform peak, DC offset, active RMS, LUFS, active duration, and speech rate."""

    def validate(
        self,
        audio_bytes: bytes,
        expected_ipa: str,
        decoded: Optional[DecodedAudio] = None,
    ) -> Gate1Result:
        """Run DSP sanity checks, LUFS plausibility, and speech-rate bounds against decoded audio."""
        try:
            audio = decoded if decoded is not None else decode_audio_bytes(audio_bytes)
        except (ValueError, RuntimeError) as exc:
            return Gate1Result(
                passed=False,
                reason=f"Invalid audio payload: {exc}",
                peak=0.0,
                dc_offset=0.0,
                rms=0.0,
                active_rms=0.0,
                lufs=-120.0,
                active_speech_sec=0.0,
                phonemes_per_sec=0.0,
                sample_rate=0,
                duration_sec=0.0,
            )

        x = audio.samples
        peak = max(audio.raw_peak, float(np.max(np.abs(x))))
        dc_offset = float(np.abs(np.mean(x)))
        rms = float(np.sqrt(np.mean(x**2)))
        mask, frame_len, active_speech_sec = compute_active_speech_mask(x, audio.sample_rate)

        if np.any(mask):
            usable = len(mask) * frame_len
            framed = x[:usable].reshape(len(mask), frame_len)
            active_rms = float(np.sqrt(np.mean(framed[mask] ** 2)))
        else:
            active_rms = 0.0

        lufs = measure_integrated_lufs(x, audio.sample_rate)
        tokens = tokenize_ipa(expected_ipa)
        num_phonemes = len(tokens)
        phonemes_per_sec = (
            float(num_phonemes / active_speech_sec) if active_speech_sec > 1e-6 else 0.0
        )

        def _fail(reason: str) -> Gate1Result:
            return Gate1Result(
                passed=False,
                reason=reason,
                peak=peak,
                dc_offset=dc_offset,
                rms=rms,
                active_rms=active_rms,
                lufs=lufs,
                active_speech_sec=active_speech_sec,
                phonemes_per_sec=phonemes_per_sec,
                sample_rate=audio.sample_rate,
                duration_sec=audio.duration_sec,
            )

        if peak >= settings.bunker_max_peak:
            return _fail(f"Peak clipping detected ({peak:.4f} >= {settings.bunker_max_peak})")

        if dc_offset > settings.bunker_max_dc_offset:
            return _fail(f"Excessive DC offset ({dc_offset:.4f} > {settings.bunker_max_dc_offset})")

        if active_rms < settings.bunker_min_rms or active_speech_sec <= 0.0:
            return _fail(
                f"Active signal RMS below floor ({active_rms:.5f} < {settings.bunker_min_rms})"
            )

        if active_speech_sec < MIN_ACTIVE_SPEECH_SEC:
            return _fail(
                f"Active speech too short ({active_speech_sec:.3f}s < {MIN_ACTIVE_SPEECH_SEC:.2f}s)"
            )

        if not (MIN_PLAUSIBLE_LUFS <= lufs <= MAX_PLAUSIBLE_LUFS):
            return _fail(
                f"Integrated loudness {lufs:.2f} LUFS outside plausible speech range "
                f"[{MIN_PLAUSIBLE_LUFS}, {MAX_PLAUSIBLE_LUFS}]"
            )

        if num_phonemes > 0 and not (
            settings.bunker_min_phonemes_per_sec
            <= phonemes_per_sec
            <= settings.bunker_max_phonemes_per_sec
        ):
            return _fail(
                f"Anomalous speech rate {phonemes_per_sec:.2f} ph/s "
                f"(allowed [{settings.bunker_min_phonemes_per_sec}, "
                f"{settings.bunker_max_phonemes_per_sec}])"
            )

        return Gate1Result(
            passed=True,
            reason="DSP, LUFS, and speech rate within bounds",
            peak=peak,
            dc_offset=dc_offset,
            rms=rms,
            active_rms=active_rms,
            lufs=lufs,
            active_speech_sec=active_speech_sec,
            phonemes_per_sec=phonemes_per_sec,
            sample_rate=audio.sample_rate,
            duration_sec=audio.duration_sec,
        )

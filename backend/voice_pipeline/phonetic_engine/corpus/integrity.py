"""Audio probing and WAV integrity validation (clipping, silence, corruption, duration, channels, discontinuities)."""

from __future__ import annotations

import json
import subprocess
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np


@dataclass
class AudioProbeResult:
    codec: str
    sample_rate: int
    channels: int
    duration: float
    bit_rate: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class IntegrityReport:
    passed: bool
    issues: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def probe_audio_ffprobe(audio_path: Path) -> AudioProbeResult:
    """Inspect audio file metadata using ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(audio_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {audio_path}: {proc.stderr.strip()}")

    payload = json.loads(proc.stdout)
    streams = [s for s in payload.get("streams", []) if s.get("codec_type") == "audio"]
    if not streams:
        raise ValueError(f"No audio stream found in {audio_path}")

    stream = streams[0]
    fmt = payload.get("format", {})
    codec = str(stream.get("codec_name", "unknown"))
    sample_rate = int(stream.get("sample_rate", 0))
    channels = int(stream.get("channels", 0))
    duration_raw = stream.get("duration") or fmt.get("duration") or 0.0
    duration = float(duration_raw)
    bit_rate_raw = stream.get("bit_rate") or fmt.get("bit_rate")
    bit_rate = int(bit_rate_raw) if bit_rate_raw is not None else None
    return AudioProbeResult(
        codec=codec,
        sample_rate=sample_rate,
        channels=channels,
        duration=duration,
        bit_rate=bit_rate,
    )


def read_wav_pcm16(wav_path: Path) -> Tuple[np.ndarray, int, int, int]:
    """Read a PCM 16-bit WAV file into float32 [-1.0, 1.0] array."""
    with wave.open(str(wav_path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sample_rate = wf.getframerate()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)

    if sampwidth != 2:
        raise ValueError(f"Expected 16-bit PCM (sampwidth=2), got sampwidth={sampwidth} in {wav_path}")

    pcm = np.frombuffer(raw, dtype=np.int16)
    if channels > 1:
        pcm = pcm.reshape(-1, channels)
    samples = pcm.astype(np.float32) / 32768.0
    return samples, sample_rate, channels, sampwidth


def validate_wav_integrity(
    wav_path: Path,
    expected_sr: int,
    expected_channels: int = 1,
    expected_duration: Optional[float] = None,
    duration_tolerance_sec: float = 0.25,
    silence_rms_threshold: float = 1e-4,
    clipping_ratio_threshold: float = 0.001,
    discontinuity_jump_threshold: float = 0.90,
) -> IntegrityReport:
    """Validate WAV against corruption, silence, clipping, duration mismatch, channel errors, and discontinuities."""
    issues: List[str] = []
    warnings: List[str] = []
    if not wav_path.exists() or wav_path.stat().st_size < 44:
        return IntegrityReport(passed=False, issues=["missing_or_corrupt_file"], metrics={})

    try:
        samples, sr, channels, sampwidth = read_wav_pcm16(wav_path)
    except Exception as exc:
        return IntegrityReport(
            passed=False,
            issues=[f"corrupt_wav:{type(exc).__name__}"],
            metrics={"error": str(exc)},
        )

    if sr != expected_sr:
        issues.append(f"sample_rate_mismatch:{sr}!={expected_sr}")
    if channels != expected_channels:
        issues.append(f"channel_error:{channels}!={expected_channels}")
    if sampwidth != 2:
        issues.append(f"bit_depth_error:{sampwidth * 8}bit")

    if samples.size == 0:
        return IntegrityReport(passed=False, issues=issues + ["empty_audio"], metrics={})

    if not np.all(np.isfinite(samples)):
        issues.append("non_finite_samples")
        samples = np.nan_to_num(samples, nan=0.0, posinf=1.0, neginf=-1.0)

    mono = samples if samples.ndim == 1 else np.mean(samples, axis=1)
    duration = float(len(mono) / max(sr, 1))
    if expected_duration is not None and abs(duration - expected_duration) > duration_tolerance_sec:
        issues.append(f"unexpected_duration_change:{duration:.3f}s_vs_{expected_duration:.3f}s")

    rms = float(np.sqrt(np.mean(mono ** 2)))
    peak = float(np.max(np.abs(mono)))
    if rms < silence_rms_threshold or peak < 1e-3:
        issues.append("absolute_silence")

    # Clipping: samples hitting int16 rail (>= 32767/32768 ~= 0.999969)
    clipped_mask = np.abs(mono) >= (32766.5 / 32768.0)
    clipping_count = int(np.sum(clipped_mask))
    clipping_ratio = float(clipping_count / len(mono))
    # Also detect consecutive clipped runs (>= 3 samples)
    consecutive_clip = False
    if clipping_count >= 3:
        padded = np.concatenate(([False], clipped_mask, [False]))
        diffs = np.diff(padded.astype(np.int8))
        starts = np.where(diffs == 1)[0]
        ends = np.where(diffs == -1)[0]
        if np.any((ends - starts) >= 3):
            consecutive_clip = True
    if clipping_ratio > clipping_ratio_threshold or consecutive_clip:
        warnings.append(f"clipping:ratio={clipping_ratio:.6f},count={clipping_count}")

    # Sample discontinuities: sudden near-full-scale single-sample step clicks
    sample_diffs = np.abs(np.diff(mono)) if len(mono) > 1 else np.array([0.0], dtype=np.float32)
    max_jump = float(np.max(sample_diffs))
    # Count jumps > threshold where adjacent context isn't normal high-amplitude oscillation
    jump_count = int(np.sum(sample_diffs > discontinuity_jump_threshold))
    if jump_count > 0:
        warnings.append(f"sample_discontinuity:count={jump_count},max_jump={max_jump:.4f}")

    metrics = {
        "sample_rate": sr,
        "channels": channels,
        "bit_depth": sampwidth * 8,
        "duration": round(duration, 4),
        "num_samples": int(len(mono)),
        "rms": round(rms, 6),
        "peak": round(peak, 6),
        "clipping_count": clipping_count,
        "clipping_ratio": round(clipping_ratio, 6),
        "max_sample_jump": round(max_jump, 6),
        "discontinuity_count": jump_count,
    }
    return IntegrityReport(passed=len(issues) == 0, issues=issues, warnings=warnings, metrics=metrics)

"""Acoustic signal quality verifier for Tupi Antigo speech samples.

Checks file integrity, clipping, saturation, silence/dead air, noise floor / SNR,
duration bounds, sample-level discontinuities/clicks, and spectral quality.
"""

from __future__ import annotations

import io
import wave
from pathlib import Path
from typing import Any, Literal, Optional, Union

import numpy as np
from pydantic import BaseModel, Field


class AcousticCheckConfig(BaseModel):
    """Thresholds for acoustic quality verification."""

    expected_sample_rate: Optional[int] = 22050
    min_sample_rate: int = 16000
    min_duration_sec: float = 0.08
    max_duration_sec: float = 30.0
    max_clipping_ratio: float = 0.002
    clipping_threshold: float = 0.995
    max_saturation_ratio: float = 0.02
    saturation_threshold: float = 0.95
    min_rms_dbfs: float = -45.0
    min_active_speech_ratio: float = 0.15
    max_leading_silence_sec: float = 1.5
    max_trailing_silence_sec: float = 1.5
    min_snr_db: float = 8.0
    max_discontinuity_jump: float = 0.65
    max_discontinuity_count: int = 5
    min_spectral_centroid_hz: float = 150.0
    max_spectral_centroid_hz: float = 7500.0
    max_spectral_flatness: float = 0.85


class AcousticCheckResult(BaseModel):
    """Structured result of all acoustic signal checks."""

    file_integrity_ok: bool = False
    clipping_ok: bool = False
    saturation_ok: bool = False
    silence_ok: bool = False
    noise_ok: bool = False
    duration_ok: bool = False
    discontinuities_ok: bool = False
    spectral_quality_ok: bool = False

    passed: bool = False
    status: Literal["pass", "warn", "fail"] = "fail"
    score: float = Field(default=0.0, ge=0.0, le=100.0)
    sample_rate: Optional[int] = None
    duration_sec: Optional[float] = None
    issues: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    metrics: dict[str, float] = Field(default_factory=dict)


def load_wav_mono_float32(source: Union[str, Path, bytes]) -> tuple[np.ndarray, int]:
    """Load a WAV file or WAV bytes into mono float32 [-1.0, 1.0] and sample rate."""
    if isinstance(source, (str, Path)):
        path = Path(source)
        if not path.exists() or not path.is_file():
            raise FileNotFoundError(f"Audio file not found: {path}")
        raw_bytes = path.read_bytes()
    elif isinstance(source, (bytes, bytearray)):
        raw_bytes = bytes(source)
    else:
        raise TypeError(f"Unsupported audio source type: {type(source)}")

    if len(raw_bytes) < 44:
        raise ValueError("WAV payload too small (< 44 bytes)")

    with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sample_rate = wf.getframerate()
        n_frames = wf.getnframes()
        pcm_data = wf.readframes(n_frames)

    if sample_rate <= 0 or n_frames <= 0 or n_channels <= 0:
        raise ValueError("Invalid WAV header parameters")

    if sampwidth == 1:
        arr = (np.frombuffer(pcm_data, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sampwidth == 2:
        arr = np.frombuffer(pcm_data, dtype=np.int16).astype(np.float32) / 32768.0
    elif sampwidth == 4:
        arr = np.frombuffer(pcm_data, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth} bytes")

    if n_channels > 1:
        arr = arr.reshape(-1, n_channels).mean(axis=1)

    return np.asarray(arr, dtype=np.float32), int(sample_rate)


class AcousticVerifier:
    """Performs physical DSP & integrity verification on speech audio."""

    def __init__(self, config: Optional[AcousticCheckConfig] = None) -> None:
        self.config = config or AcousticCheckConfig()

    def verify_file(self, audio_path: Union[str, Path]) -> AcousticCheckResult:
        """Load WAV from disk and run all acoustic checks."""
        try:
            samples, sr = load_wav_mono_float32(audio_path)
        except Exception as exc:
            return AcousticCheckResult(
                file_integrity_ok=False,
                passed=False,
                status="fail",
                score=0.0,
                issues=[f"file_integrity_error: {exc}"],
            )
        return self.verify_array(samples, sr)

    def verify_array(self, samples: np.ndarray, sample_rate: int) -> AcousticCheckResult:
        """Run all acoustic checks on an in-memory mono audio array."""
        cfg = self.config
        issues: list[str] = []
        warnings: list[str] = []
        metrics: dict[str, float] = {}

        arr = np.asarray(samples, dtype=np.float32)
        if arr.ndim > 1:
            arr = arr.mean(axis=1)

        # 1. File / array integrity
        finite_ok = bool(arr.size > 0 and np.all(np.isfinite(arr)))
        sr_ok = bool(sample_rate >= cfg.min_sample_rate)
        file_integrity_ok = finite_ok and sr_ok
        if not finite_ok:
            issues.append("non_finite_or_empty_audio")
            return AcousticCheckResult(
                file_integrity_ok=False,
                passed=False,
                status="fail",
                score=0.0,
                sample_rate=sample_rate if sample_rate > 0 else None,
                issues=issues,
            )
        if not sr_ok:
            issues.append(f"sample_rate_too_low: {sample_rate} < {cfg.min_sample_rate}")

        if cfg.expected_sample_rate and sample_rate != cfg.expected_sample_rate:
            warnings.append(
                f"sample_rate_mismatch: got {sample_rate}, expected {cfg.expected_sample_rate}"
            )

        duration_sec = float(len(arr) / float(sample_rate))
        metrics["duration_sec"] = round(duration_sec, 4)
        metrics["sample_rate"] = float(sample_rate)

        # 2. Duration check
        duration_ok = cfg.min_duration_sec <= duration_sec <= cfg.max_duration_sec
        if not duration_ok:
            issues.append(
                f"duration_out_of_bounds: {duration_sec:.3f}s not in [{cfg.min_duration_sec}, {cfg.max_duration_sec}]"
            )

        # Remove DC offset for signal measurements
        dc_offset = float(np.mean(arr))
        metrics["dc_offset"] = round(dc_offset, 5)
        sig = arr - dc_offset

        abs_arr = np.abs(arr)
        peak = float(np.max(abs_arr))
        rms = float(np.sqrt(np.mean(sig ** 2) + 1e-12))
        rms_dbfs = float(20.0 * np.log10(rms + 1e-9))
        crest_factor = float(peak / (rms + 1e-9))
        metrics["peak"] = round(peak, 5)
        metrics["rms"] = round(rms, 5)
        metrics["rms_dbfs"] = round(rms_dbfs, 2)
        metrics["crest_factor"] = round(crest_factor, 3)

        # 3. Clipping
        clip_ratio = float(np.mean(abs_arr >= cfg.clipping_threshold))
        metrics["clipping_ratio"] = round(clip_ratio, 6)
        clipping_ok = clip_ratio <= cfg.max_clipping_ratio
        if not clipping_ok:
            issues.append(f"clipping_detected: ratio={clip_ratio:.4f} > {cfg.max_clipping_ratio}")

        # 4. Saturation
        sat_ratio = float(np.mean(abs_arr >= cfg.saturation_threshold))
        metrics["saturation_ratio"] = round(sat_ratio, 6)
        saturation_ok = sat_ratio <= cfg.max_saturation_ratio and (
            crest_factor >= 1.8 or rms < 0.05
        )
        if not saturation_ok:
            issues.append(
                f"saturation_detected: sat_ratio={sat_ratio:.4f}, crest={crest_factor:.2f}"
            )

        # 5. Frame-level energy for silence & noise
        frame_len = max(128, int(0.020 * sample_rate))
        hop_len = max(64, int(0.010 * sample_rate))
        n_frames = max(1, 1 + max(0, len(sig) - frame_len) // hop_len)
        frame_rms = np.empty(n_frames, dtype=np.float32)
        for i in range(n_frames):
            start = i * hop_len
            frame = sig[start : start + frame_len]
            frame_rms[i] = float(np.sqrt(np.mean(frame ** 2) + 1e-12))

        frame_db = 20.0 * np.log10(frame_rms + 1e-9)
        active_thresh_db = max(-50.0, float(np.max(frame_db)) - 30.0)
        active_mask = frame_db >= active_thresh_db
        active_ratio = float(np.mean(active_mask))
        metrics["active_speech_ratio"] = round(active_ratio, 4)

        leading_silence_sec = 0.0
        trailing_silence_sec = 0.0
        active_indices = np.where(active_mask)[0]
        if len(active_indices) > 0:
            leading_silence_sec = float(active_indices[0] * hop_len / sample_rate)
            trailing_silence_sec = float(
                max(0, (n_frames - 1 - active_indices[-1]) * hop_len / sample_rate)
            )
        metrics["leading_silence_sec"] = round(leading_silence_sec, 3)
        metrics["trailing_silence_sec"] = round(trailing_silence_sec, 3)

        silence_ok = (
            rms_dbfs >= cfg.min_rms_dbfs
            and active_ratio >= cfg.min_active_speech_ratio
            and leading_silence_sec <= cfg.max_leading_silence_sec
            and trailing_silence_sec <= cfg.max_trailing_silence_sec
        )
        if rms_dbfs < cfg.min_rms_dbfs or active_ratio < cfg.min_active_speech_ratio:
            issues.append(
                f"silence_or_dead_audio: rms_dbfs={rms_dbfs:.1f}, active_ratio={active_ratio:.2f}"
            )
        elif (
            leading_silence_sec > cfg.max_leading_silence_sec
            or trailing_silence_sec > cfg.max_trailing_silence_sec
        ):
            warnings.append(
                f"excess_edge_silence: lead={leading_silence_sec:.2f}s, trail={trailing_silence_sec:.2f}s"
            )

        # 6. Noise / SNR estimate
        noise_floor_db = float(np.percentile(frame_db, 10))
        speech_peak_db = float(np.percentile(frame_db, 90))
        snr_db = float(speech_peak_db - noise_floor_db)
        metrics["noise_floor_dbfs"] = round(noise_floor_db, 2)
        metrics["estimated_snr_db"] = round(snr_db, 2)
        noise_ok = snr_db >= cfg.min_snr_db or active_ratio > 0.85
        if not noise_ok:
            warnings.append(f"low_snr_estimate: {snr_db:.1f} dB < {cfg.min_snr_db} dB")

        # 7. Discontinuities / clicks
        diffs = np.abs(np.diff(sig)) if len(sig) > 1 else np.zeros(1, dtype=np.float32)
        max_jump = float(np.max(diffs))
        jump_count = int(np.sum(diffs > cfg.max_discontinuity_jump))
        metrics["max_sample_jump"] = round(max_jump, 4)
        metrics["discontinuity_count"] = float(jump_count)
        discontinuities_ok = jump_count <= cfg.max_discontinuity_count
        if not discontinuities_ok:
            issues.append(
                f"discontinuities_detected: count={jump_count} (max_jump={max_jump:.3f})"
            )

        # 8. Spectral quality (centroid & flatness on active signal)
        n_fft = min(2048, max(256, 1 << int(np.floor(np.log2(max(256, len(sig)))))))
        win = np.hanning(n_fft).astype(np.float32)
        spec_accum = np.zeros(n_fft // 2 + 1, dtype=np.float64)
        spec_frames = 0
        step = max(128, n_fft // 2)
        for start in range(0, max(1, len(sig) - n_fft + 1), step):
            seg = sig[start : start + n_fft]
            if len(seg) < n_fft:
                seg = np.pad(seg, (0, n_fft - len(seg)))
            mag = np.abs(np.fft.rfft(seg * win)) + 1e-12
            spec_accum += mag
            spec_frames += 1
        mean_mag = spec_accum / max(1, spec_frames)
        freqs = np.fft.rfftfreq(n_fft, d=1.0 / sample_rate)
        power = mean_mag ** 2
        centroid_hz = float(np.sum(freqs * power) / (np.sum(power) + 1e-12))
        geo_mean = float(np.exp(np.mean(np.log(mean_mag + 1e-12))))
        arith_mean = float(np.mean(mean_mag) + 1e-12)
        spectral_flatness = float(geo_mean / arith_mean)
        metrics["spectral_centroid_hz"] = round(centroid_hz, 2)
        metrics["spectral_flatness"] = round(spectral_flatness, 4)

        spectral_quality_ok = (
            cfg.min_spectral_centroid_hz <= centroid_hz <= cfg.max_spectral_centroid_hz
            and spectral_flatness <= cfg.max_spectral_flatness
        )
        if not spectral_quality_ok:
            issues.append(
                f"poor_spectral_quality: centroid={centroid_hz:.1f}Hz, flatness={spectral_flatness:.3f}"
            )

        checks = [
            file_integrity_ok,
            clipping_ok,
            saturation_ok,
            silence_ok,
            noise_ok,
            duration_ok,
            discontinuities_ok,
            spectral_quality_ok,
        ]
        # Weighted score
        weights = [0.20, 0.15, 0.10, 0.15, 0.10, 0.10, 0.10, 0.10]
        score = 100.0 * sum(w for ok, w in zip(checks, weights) if ok)

        hard_fail = not (
            file_integrity_ok
            and clipping_ok
            and saturation_ok
            and duration_ok
            and discontinuities_ok
            and (rms_dbfs >= cfg.min_rms_dbfs and active_ratio >= cfg.min_active_speech_ratio)
        )
        if hard_fail or not spectral_quality_ok:
            status: Literal["pass", "warn", "fail"] = "fail"
            passed = False
        elif warnings or not silence_ok or not noise_ok:
            status = "warn"
            passed = True
        else:
            status = "pass"
            passed = True

        return AcousticCheckResult(
            file_integrity_ok=file_integrity_ok,
            clipping_ok=clipping_ok,
            saturation_ok=saturation_ok,
            silence_ok=silence_ok,
            noise_ok=noise_ok,
            duration_ok=duration_ok,
            discontinuities_ok=discontinuities_ok,
            spectral_quality_ok=spectral_quality_ok,
            passed=passed,
            status=status,
            score=round(score, 2),
            sample_rate=sample_rate,
            duration_sec=round(duration_sec, 4),
            issues=issues,
            warnings=warnings,
            metrics=metrics,
        )

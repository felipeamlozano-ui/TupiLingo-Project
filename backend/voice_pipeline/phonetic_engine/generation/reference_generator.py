"""Strategy A: Controlled reference processing of real Navarro segments.

Outputs 22050 Hz mono PCM 16-bit WAV with no clipping and full provenance.
Explicitly tags `source_type="real"` and `is_independent_recording=False` so
processed segments are never misrepresented as new independent recordings.
"""

from __future__ import annotations

import io
from math import gcd
from pathlib import Path
from typing import Any, Literal, Optional, Union
import wave

import numpy as np
from pydantic import BaseModel, Field
from scipy.signal import resample_poly

from voice_pipeline.phonetic_engine.acoustic.feature_extraction import load_audio_mono

TARGET_SAMPLE_RATE = 22050


class GeneratedAudioArtifact(BaseModel):
    """Full provenance metadata for any generated or processed WAV output."""

    sample_id: str
    source_type: Literal["real", "augmented", "synthetic_articulatory", "synthetic_neural"]
    is_independent_recording: bool = False
    source_recording_id: Optional[str] = None
    parent_sample_id: Optional[str] = None
    word: str = ""
    ipa: str = ""
    generation_method: str
    generation_parameters: dict[str, Any] = Field(default_factory=dict)
    parameter_provenance: dict[str, str] = Field(default_factory=dict)
    sample_rate: int = TARGET_SAMPLE_RATE
    channels: int = 1
    bit_depth: int = 16
    duration_sec: float = 0.0
    peak_dbfs: float = -70.0
    lufs_approx: float = -70.0
    clipped: bool = False
    output_path: Optional[str] = None
    provenance_note: str = ""


def resample_to_target(samples: np.ndarray, orig_sr: int, target_sr: int = TARGET_SAMPLE_RATE) -> np.ndarray:
    """Resample mono float32 audio cleanly to `target_sr`."""
    arr = np.asarray(samples, dtype=np.float32)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=1).astype(np.float32)
    if orig_sr == target_sr or len(arr) == 0:
        return arr
    g = gcd(int(orig_sr), int(target_sr))
    up = int(target_sr) // g
    down = int(orig_sr) // g
    resampled = resample_poly(arr.astype(np.float64), up, down)
    return np.asarray(resampled, dtype=np.float32)


def trim_silence_preserving_transitions(
    samples: np.ndarray,
    sr: int,
    threshold_db: float = -40.0,
    pre_margin_ms: float = 35.0,
    post_margin_ms: float = 45.0,
    fade_ms: float = 8.0,
) -> np.ndarray:
    """Trim excess leading/trailing silence while preserving onset/offset transitions."""
    arr = np.asarray(samples, dtype=np.float32)
    if len(arr) == 0:
        return arr

    peak = float(np.max(np.abs(arr)))
    if peak < 1e-6:
        return arr

    hop_len = max(16, int(sr * 0.005))
    win_len = max(32, int(sr * 0.015))
    thresh_amp = peak * (10.0 ** (threshold_db / 20.0))

    active_starts: list[int] = []
    for start in range(0, max(1, len(arr) - win_len + 1), hop_len):
        seg = arr[start : start + win_len]
        if float(np.sqrt(np.mean(seg * seg))) >= thresh_amp:
            active_starts.append(start)

    if not active_starts:
        return arr

    pre_samples = int(sr * pre_margin_ms / 1000.0)
    post_samples = int(sr * post_margin_ms / 1000.0)
    trim_start = max(0, active_starts[0] - pre_samples)
    trim_end = min(len(arr), active_starts[-1] + win_len + post_samples)
    trimmed = arr[trim_start:trim_end].copy()

    # Gentle edge fade to prevent clicks
    fade_n = min(len(trimmed) // 4, int(sr * fade_ms / 1000.0))
    if fade_n >= 4:
        fade_in = 0.5 * (1.0 - np.cos(np.pi * np.arange(fade_n) / fade_n))
        fade_out = fade_in[::-1]
        trimmed[:fade_n] *= fade_in.astype(np.float32)
        trimmed[-fade_n:] *= fade_out.astype(np.float32)

    return trimmed


def normalize_audio_safe(
    samples: np.ndarray,
    target_lufs: float = -18.0,
    peak_ceiling_dbfs: float = -1.0,
) -> tuple[np.ndarray, float, float, bool]:
    """Normalize toward `target_lufs` with strict peak ceiling to guarantee zero clipping."""
    arr = np.nan_to_num(np.asarray(samples, dtype=np.float32), nan=0.0, posinf=0.0, neginf=0.0)
    if len(arr) == 0:
        return (arr, -70.0, -70.0, False)

    rms = float(np.sqrt(np.mean(arr * arr)))
    peak = float(np.max(np.abs(arr)))
    if rms < 1e-7 or peak < 1e-7:
        return (arr, -70.0, -70.0, False)

    current_lufs = 20.0 * float(np.log10(rms)) - 0.691
    gain = 10.0 ** ((target_lufs - current_lufs) / 20.0)
    ceiling_amp = 10.0 ** (peak_ceiling_dbfs / 20.0)
    if peak * gain > ceiling_amp:
        gain = ceiling_amp / peak

    out = np.clip(arr * float(gain), -0.999, 0.999).astype(np.float32)
    out_rms = float(np.sqrt(np.mean(out * out)))
    out_peak = float(np.max(np.abs(out)))
    peak_dbfs = round(20.0 * float(np.log10(max(out_peak, 1e-7))), 2)
    lufs_approx = round(20.0 * float(np.log10(max(out_rms, 1e-7))) - 0.691, 2)
    clipped = bool(out_peak >= 0.9995)
    return (out, peak_dbfs, lufs_approx, clipped)


def encode_wav_22050_mono_pcm16(
    samples: np.ndarray,
    sr: int = TARGET_SAMPLE_RATE,
    output_path: Optional[Union[str, Path]] = None,
) -> tuple[bytes, np.ndarray, float, float, bool]:
    """Standardize to 22050 Hz mono PCM 16-bit WAV with zero clipping."""
    resampled = resample_to_target(samples, sr, TARGET_SAMPLE_RATE)
    # Safety peak guard even if caller didn't normalize
    peak = float(np.max(np.abs(resampled))) if len(resampled) > 0 else 0.0
    if peak > 0.98:
        resampled = (resampled * (0.891 / peak)).astype(np.float32)

    pcm16 = np.clip(np.round(resampled * 32767.0), -32768, 32767).astype(np.int16)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(TARGET_SAMPLE_RATE)
        wf.writeframes(pcm16.tobytes())
    wav_bytes = buf.getvalue()

    if output_path is not None:
        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes(wav_bytes)

    out_rms = float(np.sqrt(np.mean(resampled * resampled))) if len(resampled) > 0 else 0.0
    out_peak = float(np.max(np.abs(resampled))) if len(resampled) > 0 else 0.0
    peak_dbfs = round(20.0 * float(np.log10(max(out_peak, 1e-7))), 2)
    lufs_approx = round(20.0 * float(np.log10(max(out_rms, 1e-7))) - 0.691, 2)
    clipped = bool(out_peak >= 0.9995)
    return (wav_bytes, resampled, peak_dbfs, lufs_approx, clipped)


def process_reference_segment(
    audio_input: Union[str, Path, bytes, np.ndarray],
    sample_id: str,
    source_recording_id: str,
    sr: Optional[int] = None,
    word: str = "",
    ipa: str = "",
    output_path: Optional[Union[str, Path]] = None,
    threshold_db: float = -40.0,
    pre_margin_ms: float = 35.0,
    post_margin_ms: float = 45.0,
    target_lufs: float = -18.0,
    peak_ceiling_dbfs: float = -1.0,
) -> tuple[GeneratedAudioArtifact, bytes]:
    """Strategy A: Process a real Navarro segment into a standardized 22050 Hz reference WAV."""
    samples, orig_sr = load_audio_mono(audio_input, sr=sr)
    resampled = resample_to_target(samples, orig_sr, TARGET_SAMPLE_RATE)
    trimmed = trim_silence_preserving_transitions(
        resampled,
        TARGET_SAMPLE_RATE,
        threshold_db=threshold_db,
        pre_margin_ms=pre_margin_ms,
        post_margin_ms=post_margin_ms,
    )
    normed, _, _, _ = normalize_audio_safe(
        trimmed,
        target_lufs=target_lufs,
        peak_ceiling_dbfs=peak_ceiling_dbfs,
    )
    wav_bytes, final_samples, peak_dbfs, lufs_approx, clipped = encode_wav_22050_mono_pcm16(
        normed,
        TARGET_SAMPLE_RATE,
        output_path=output_path,
    )

    artifact = GeneratedAudioArtifact(
        sample_id=sample_id,
        source_type="real",
        is_independent_recording=False,
        source_recording_id=source_recording_id,
        parent_sample_id=source_recording_id,
        word=word,
        ipa=ipa,
        generation_method="strategy_a_reference_trim_normalize",
        generation_parameters={
            "orig_sample_rate": orig_sr,
            "threshold_db": threshold_db,
            "pre_margin_ms": pre_margin_ms,
            "post_margin_ms": post_margin_ms,
            "target_lufs": target_lufs,
            "peak_ceiling_dbfs": peak_ceiling_dbfs,
        },
        parameter_provenance={"waveform": "measured", "trim_and_gain": "rule_derived"},
        duration_sec=round(len(final_samples) / float(TARGET_SAMPLE_RATE), 4),
        peak_dbfs=peak_dbfs,
        lufs_approx=lufs_approx,
        clipped=clipped,
        output_path=str(output_path) if output_path is not None else None,
        provenance_note="Controlled reference processing of real Navarro segment; not a new independent recording.",
    )
    return (artifact, wav_bytes)

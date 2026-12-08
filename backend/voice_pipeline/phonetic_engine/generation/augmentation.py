"""Strategy B: Reproducible parameterized acoustic augmentation.

Applies mild, phonetically-safe perturbations (pitch-preserving WSOLA time-stretch,
mild gain, subtle seeded noise, mild channel tilt EQ) that preserve /ʔ/,
fricatives, nasalization, and lexical stress. Outputs 22050 Hz mono PCM 16-bit WAV
tagged with `source_type="augmented"`, `parent_sample_id`, and exact parameters.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Union

import numpy as np
from pydantic import BaseModel, Field
from scipy.signal import lfilter

from voice_pipeline.phonetic_engine.acoustic.feature_extraction import load_audio_mono
from voice_pipeline.phonetic_engine.generation.reference_generator import (
    TARGET_SAMPLE_RATE,
    GeneratedAudioArtifact,
    encode_wav_22050_mono_pcm16,
    normalize_audio_safe,
    resample_to_target,
)


class AugmentationParams(BaseModel):
    """Validated, reproducible augmentation parameters."""

    speed_factor: float = Field(default=1.0, ge=0.90, le=1.10)
    gain_db: float = Field(default=0.0, ge=-4.0, le=4.0)
    noise_snr_db: Optional[float] = Field(default=34.0, ge=24.0, le=60.0)
    eq_tilt_db: float = Field(default=0.0, ge=-3.0, le=3.0)
    seed: int = 42


def wsola_time_stretch(samples: np.ndarray, sr: int, speed_factor: float) -> np.ndarray:
    """Pitch-preserving WSOLA time-stretch.

    `speed_factor > 1.0` speeds up (shorter duration); `< 1.0` slows down.
    """
    arr = np.asarray(samples, dtype=np.float32)
    if abs(speed_factor - 1.0) < 1e-4 or len(arr) < 512:
        return arr

    win_len = max(256, int(sr * 0.024))  # 24 ms analysis window
    if win_len % 2 == 1:
        win_len += 1
    syn_hop = win_len // 2
    ana_hop = max(16, int(round(syn_hop * speed_factor)))
    tolerance = max(8, win_len // 6)

    hann = np.hanning(win_len).astype(np.float32)
    out_len = max(win_len, int(round(len(arr) / speed_factor)) + win_len)
    out = np.zeros(out_len, dtype=np.float32)
    norm_win = np.zeros(out_len, dtype=np.float32)

    # First frame
    first_seg = arr[:win_len] if len(arr) >= win_len else np.pad(arr, (0, win_len - len(arr)))
    out[:win_len] += first_seg * hann
    norm_win[:win_len] += hann

    ana_pos = ana_hop
    syn_pos = syn_hop

    while syn_pos + win_len <= out_len and ana_pos + win_len <= len(arr):
        # Reference overlap region from already synthesized tail
        ref = out[syn_pos : syn_pos + syn_hop]
        search_start = max(0, ana_pos - tolerance)
        search_end = min(len(arr) - win_len, ana_pos + tolerance)

        best_offset = ana_pos
        best_corr = -1e18
        if search_end > search_start:
            for cand in range(search_start, search_end + 1, 2):
                cand_head = arr[cand : cand + syn_hop]
                corr = float(np.dot(ref, cand_head))
                if corr > best_corr:
                    best_corr = corr
                    best_offset = cand

        seg = arr[best_offset : best_offset + win_len]
        out[syn_pos : syn_pos + win_len] += seg * hann
        norm_win[syn_pos : syn_pos + win_len] += hann

        ana_pos = best_offset + ana_hop
        syn_pos += syn_hop

    valid = norm_win > 1e-5
    out[valid] /= norm_win[valid]
    target_len = max(1, int(round(len(arr) / speed_factor)))
    return out[:target_len].astype(np.float32)


def apply_mild_channel_eq(samples: np.ndarray, sr: int, eq_tilt_db: float) -> np.ndarray:
    """Apply a gentle 1st-order high-shelf tilt filter that preserves formants."""
    if abs(eq_tilt_db) < 0.05 or len(samples) < 16:
        return samples
    # Gentle pre-emphasis / de-emphasis mix
    alpha = float(np.clip(eq_tilt_db / 12.0, -0.35, 0.35))
    b = np.array([1.0, -alpha], dtype=np.float64)
    a = np.array([1.0, 0.0], dtype=np.float64)
    filtered = lfilter(b, a, samples.astype(np.float64))
    # Preserve RMS
    in_rms = float(np.sqrt(np.mean(samples * samples)))
    out_rms = float(np.sqrt(np.mean(filtered * filtered)))
    if out_rms > 1e-7 and in_rms > 1e-7:
        filtered *= in_rms / out_rms
    return np.asarray(filtered, dtype=np.float32)


def add_seeded_subtle_noise(
    samples: np.ndarray,
    snr_db: Optional[float],
    seed: int,
) -> np.ndarray:
    """Add deterministic low-level noise calibrated to `snr_db` relative to active speech RMS."""
    if snr_db is None or len(samples) == 0:
        return samples
    rng = np.random.default_rng(seed)
    rms_sig = float(np.sqrt(np.mean(samples * samples)))
    if rms_sig < 1e-7:
        return samples
    white = rng.standard_normal(len(samples)).astype(np.float64)
    # Mild 1-pole lowpass for natural room-like noise floor
    pinkish = lfilter([0.25], [1.0, -0.75], white)
    noise_rms = float(np.sqrt(np.mean(pinkish * pinkish)))
    if noise_rms < 1e-9:
        return samples
    target_noise_rms = rms_sig * (10.0 ** (-snr_db / 20.0))
    scaled_noise = pinkish * (target_noise_rms / noise_rms)
    return (samples + scaled_noise.astype(np.float32)).astype(np.float32)


def augment_audio(
    audio_input: Union[str, Path, bytes, np.ndarray],
    sample_id: str,
    parent_sample_id: str,
    source_recording_id: str,
    params: Optional[AugmentationParams] = None,
    sr: Optional[int] = None,
    word: str = "",
    ipa: str = "",
    output_path: Optional[Union[str, Path]] = None,
) -> tuple[GeneratedAudioArtifact, bytes]:
    """Strategy B: Produce a reproducible augmented 22050 Hz mono PCM 16-bit WAV."""
    cfg = params or AugmentationParams()
    samples, orig_sr = load_audio_mono(audio_input, sr=sr)
    arr = resample_to_target(samples, orig_sr, TARGET_SAMPLE_RATE)

    if abs(cfg.speed_factor - 1.0) >= 1e-4:
        arr = wsola_time_stretch(arr, TARGET_SAMPLE_RATE, cfg.speed_factor)
    if abs(cfg.eq_tilt_db) >= 0.05:
        arr = apply_mild_channel_eq(arr, TARGET_SAMPLE_RATE, cfg.eq_tilt_db)
    if abs(cfg.gain_db) >= 0.05:
        arr = (arr * (10.0 ** (cfg.gain_db / 20.0))).astype(np.float32)
    if cfg.noise_snr_db is not None:
        arr = add_seeded_subtle_noise(arr, cfg.noise_snr_db, cfg.seed)

    # Guard against clipping while preserving relative mild gain intent
    peak = float(np.max(np.abs(arr))) if len(arr) > 0 else 0.0
    if peak > 0.891:
        arr, _, _, _ = normalize_audio_safe(arr, target_lufs=-18.0, peak_ceiling_dbfs=-1.0)

    wav_bytes, final_samples, peak_dbfs, lufs_approx, clipped = encode_wav_22050_mono_pcm16(
        arr,
        TARGET_SAMPLE_RATE,
        output_path=output_path,
    )

    artifact = GeneratedAudioArtifact(
        sample_id=sample_id,
        source_type="augmented",
        is_independent_recording=False,
        source_recording_id=source_recording_id,
        parent_sample_id=parent_sample_id,
        word=word,
        ipa=ipa,
        generation_method="strategy_b_wsola_eq_noise_gain",
        generation_parameters=cfg.model_dump(),
        parameter_provenance={
            "speed_factor": "rule_derived",
            "gain_db": "rule_derived",
            "noise_snr_db": "experimental",
            "eq_tilt_db": "experimental",
        },
        duration_sec=round(len(final_samples) / float(TARGET_SAMPLE_RATE), 4),
        peak_dbfs=peak_dbfs,
        lufs_approx=lufs_approx,
        clipped=clipped,
        output_path=str(output_path) if output_path is not None else None,
        provenance_note=f"Deterministic augmentation of {parent_sample_id} (seed={cfg.seed}).",
    )
    return (artifact, wav_bytes)

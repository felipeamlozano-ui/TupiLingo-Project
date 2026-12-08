"""Stage 2 studio conditioning (resampling, DC removal, -18 LUFS, 120 ms edges) without vocoder cascade."""

from __future__ import annotations

import asyncio
from math import gcd
from typing import Optional

import numpy as np
from scipy.signal import resample_poly

from voice_pipeline.config import settings
from voice_pipeline.data_plane.audio_packager import (
    decode_audio_bytes,
    encode_wav_pcm,
    normalize_studio_audio,
)


class Stage2AcousticEnhancer:
    """Conditions raw neural or mock waveforms for 24 kHz studio dataset packaging."""

    def __init__(
        self,
        mode: Optional[str] = None,
        target_sample_rate: Optional[int] = None,
    ) -> None:
        self._mode_override = mode
        self.target_sample_rate = int(target_sample_rate or settings.target_sample_rate)

    @property
    def mode(self) -> str:
        return self._mode_override or settings.execution_mode

    def condition_waveform(
        self,
        samples: np.ndarray,
        orig_sample_rate: int,
        *,
        target_sample_rate: Optional[int] = None,
    ) -> tuple[np.ndarray, float, int]:
        """Resample to target rate and apply studio conditioning (-18 LUFS, <0.98 peak, 120 ms edges)."""
        arr = np.asarray(samples, dtype=np.float64)
        if arr.ndim > 1:
            arr = arr.mean(axis=1)
        arr = arr.reshape(-1)
        if arr.size == 0:
            raise ValueError("Stage 2 received empty audio waveform.")

        target_sr = int(target_sample_rate or self.target_sample_rate)
        if int(orig_sample_rate) != target_sr:
            common = gcd(target_sr, int(orig_sample_rate))
            arr = resample_poly(
                arr, target_sr // common, int(orig_sample_rate) // common
            ).astype(np.float64)

        if arr.size > 32:
            from scipy.signal import butter, sosfiltfilt

            sos = butter(4, 70.0 / (target_sr / 2.0), btype="highpass", output="sos")
            arr = sosfiltfilt(sos, arr)

        if arr.size > 4:
            diff = np.abs(np.diff(arr))
            sigma = float(np.std(diff))
            if sigma > 1e-6:
                spikes = np.where(diff > 6.0 * sigma)[0]
                for idx in spikes:
                    pos = int(idx) + 1
                    if 0 < pos < arr.size - 1:
                        arr[pos] = 0.5 * (arr[pos - 1] + arr[pos + 1])

        fade_n = min(int(0.010 * target_sr), arr.size // 4)
        if fade_n > 1:
            ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float64)
            arr[:fade_n] *= ramp
            arr[-fade_n:] *= ramp[::-1]

        conditioned, lufs = normalize_studio_audio(
            arr,
            target_sr,
            target_lufs=settings.target_lufs,
            pad_ms=settings.studio_pad_ms,
            peak_limit=0.891,
            trim_excess_silence=True,
        )
        return conditioned, lufs, target_sr

    def enhance(self, raw_audio_bytes: bytes, variant: Optional[str] = None) -> bytes:
        """Condition raw WAV/FLAC bytes to studio 24 kHz PCM WAV (zero 'TUPI' chunks)."""
        _ = variant
        decoded = decode_audio_bytes(raw_audio_bytes)
        conditioned, _, target_sr = self.condition_waveform(
            decoded.samples, decoded.sample_rate
        )
        return encode_wav_pcm(conditioned, target_sr, bits_per_sample=16)

    async def enhance_async(self, raw_audio_bytes: bytes, variant: Optional[str] = None) -> bytes:
        """Async wrapper executing Stage 2 studio conditioning off the event loop."""
        return await asyncio.to_thread(self.enhance, raw_audio_bytes, variant)

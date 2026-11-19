"""Lossless FLAC / PCM WAV packager and ITU-R BS.1770-4 studio loudness normalizer."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import io
import logging
import math
import os
import shutil
import struct
import subprocess
from pathlib import Path
from typing import Optional
import wave

import numpy as np
from scipy.signal import lfilter

from voice_pipeline.config import settings

logger = logging.getLogger(__name__)

_WINGET_FFMPEG_PATH = Path(r"C:\Users\Felipe\AppData\Local\Microsoft\WinGet\Links\ffmpeg.exe")


@dataclass(frozen=True)
class DecodedAudio:
    """Decoded mono waveform and container metadata (FLAC or RIFF/WAVE)."""

    samples: np.ndarray
    sample_rate: int
    num_channels: int
    bits_per_sample: int
    raw_peak: float
    audio_format: str = "wav"

    @property
    def duration_sec(self) -> float:
        if self.sample_rate <= 0:
            return 0.0
        return float(len(self.samples) / self.sample_rate)


@dataclass(frozen=True)
class PackagedAudio:
    """Result of studio normalization and lossless FLAC/WAV packaging."""

    audio_bytes: bytes
    audio_format: str
    sample_rate: int
    duration_sec: float
    lufs: float
    peak: float
    samples: np.ndarray


def resolve_ffmpeg(explicit_path: Optional[str | Path] = None) -> Optional[str]:
    """Locate a working ffmpeg executable without guessing broken binaries."""
    if explicit_path is not None:
        candidate = Path(explicit_path)
        return str(candidate) if candidate.is_file() else None
    found = shutil.which("ffmpeg")
    if found:
        return found
    if _WINGET_FFMPEG_PATH.is_file():
        return str(_WINGET_FFMPEG_PATH)
    return None


def _bs1770_k_weight_coeffs(sample_rate: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Compute ITU-R BS.1770-4 Stage 1 (pre-filter) and Stage 2 (RLB high-pass) IIR coefficients."""
    fs = float(sample_rate)
    if fs <= 0.0:
        raise ValueError(f"Invalid sample rate for K-weighting: {sample_rate}")

    # Stage 1: acoustic head-related high-shelf (+4 dB above ~1.68 kHz)
    f0_pre = min(1681.974450955533, 0.45 * fs)
    gain_db = 3.999843853973347
    q_pre = 0.7071752369554196
    k_pre = math.tan(math.pi * f0_pre / fs)
    vh = 10.0 ** (gain_db / 20.0)
    vb = vh ** 0.4996667741545416
    a0_pre = 1.0 + k_pre / q_pre + k_pre * k_pre
    b1 = np.array(
        [
            (vh + vb * k_pre / q_pre + k_pre * k_pre) / a0_pre,
            2.0 * (k_pre * k_pre - vh) / a0_pre,
            (vh - vb * k_pre / q_pre + k_pre * k_pre) / a0_pre,
        ],
        dtype=np.float64,
    )
    a1 = np.array(
        [
            1.0,
            2.0 * (k_pre * k_pre - 1.0) / a0_pre,
            (1.0 - k_pre / q_pre + k_pre * k_pre) / a0_pre,
        ],
        dtype=np.float64,
    )

    # Stage 2: Revised Low-frequency B-weighting (RLB) high-pass (~38.1 Hz)
    f0_rlb = min(38.13547087602444, 0.40 * fs)
    q_rlb = 0.5003270373238773
    k_rlb = math.tan(math.pi * f0_rlb / fs)
    a0_rlb = 1.0 + k_rlb / q_rlb + k_rlb * k_rlb
    b2 = np.array([1.0 / a0_rlb, -2.0 / a0_rlb, 1.0 / a0_rlb], dtype=np.float64)
    a2 = np.array(
        [
            1.0,
            2.0 * (k_rlb * k_rlb - 1.0) / a0_rlb,
            (1.0 - k_rlb / q_rlb + k_rlb * k_rlb) / a0_rlb,
        ],
        dtype=np.float64,
    )
    return b1, a1, b2, a2


def measure_integrated_lufs(samples: np.ndarray, sample_rate: int) -> float:
    """Measure ITU-R BS.1770-4 K-weighted integrated loudness (dB LUFS) for mono audio."""
    x = np.asarray(samples, dtype=np.float64).reshape(-1)
    if x.size == 0 or sample_rate <= 0:
        return -120.0
    if not np.all(np.isfinite(x)):
        raise ValueError("Audio waveform contains NaN or Inf values.")

    rms_raw = float(np.sqrt(np.mean(x * x)))
    if rms_raw <= 1e-10:
        return -120.0

    b1, a1, b2, a2 = _bs1770_k_weight_coeffs(sample_rate)
    y = lfilter(b1, a1, x)
    y = lfilter(b2, a2, y)

    block_len = max(1, int(round(0.400 * sample_rate)))
    step_len = max(1, int(round(0.100 * sample_rate)))

    if len(y) < block_len:
        mean_sq = float(np.mean(y * y))
        return float(max(-120.0, -0.691 + 10.0 * math.log10(max(mean_sq, 1e-12))))

    starts = range(0, len(y) - block_len + 1, step_len)
    block_energies = np.array(
        [float(np.mean(y[s : s + block_len] ** 2)) for s in starts],
        dtype=np.float64,
    )
    if block_energies.size == 0:
        mean_sq = float(np.mean(y * y))
        return float(max(-120.0, -0.691 + 10.0 * math.log10(max(mean_sq, 1e-12))))

    block_lufs = -0.691 + 10.0 * np.log10(np.maximum(block_energies, 1e-12))
    abs_mask = block_lufs > -70.0
    if not np.any(abs_mask):
        mean_sq = float(np.mean(y * y))
        return float(max(-120.0, -0.691 + 10.0 * math.log10(max(mean_sq, 1e-12))))

    abs_mean_energy = float(np.mean(block_energies[abs_mask]))
    rel_thresh = -0.691 + 10.0 * math.log10(max(abs_mean_energy, 1e-12)) - 10.0
    rel_mask = abs_mask & (block_lufs > rel_thresh)
    if not np.any(rel_mask):
        return float(max(-120.0, -0.691 + 10.0 * math.log10(max(abs_mean_energy, 1e-12))))

    gated_energy = float(np.mean(block_energies[rel_mask]))
    return float(max(-120.0, -0.691 + 10.0 * math.log10(max(gated_energy, 1e-12))))


def normalize_studio_audio(
    samples: np.ndarray,
    sample_rate: int,
    *,
    target_lufs: Optional[float] = None,
    pad_ms: Optional[int] = None,
    peak_limit: float = 0.98,
    trim_excess_silence: bool = True,
) -> tuple[np.ndarray, float]:
    """Apply studio conditioning: DC removal, gentle edge trim/fade, -18 LUFS gain (<0.98 peak), 120ms pad."""
    x = np.asarray(samples, dtype=np.float64)
    if x.ndim > 1:
        x = x.mean(axis=1)
    x = x.reshape(-1)
    if x.size == 0:
        raise ValueError("Cannot normalize empty waveform.")
    if not np.all(np.isfinite(x)):
        raise ValueError("Cannot normalize waveform containing NaN or Inf values.")

    target = float(settings.target_lufs if target_lufs is None else target_lufs)
    pad_dur_ms = int(settings.studio_pad_ms if pad_ms is None else pad_ms)
    peak_cap = float(min(0.979, peak_limit))

    # 1. Remove DC offset across the raw waveform.
    work = x - float(np.mean(x))
    raw_peak = float(np.max(np.abs(work)))
    if raw_peak <= 1e-9:
        pad_n = max(0, int(round(sample_rate * (pad_dur_ms / 1000.0))))
        if pad_n > 0 and len(work) < 2 * pad_n:
            work = np.zeros(len(work) + 2 * pad_n, dtype=np.float64)
        return work, -120.0

    # 2. Trim only excessive outer silence at -60 dB while protecting a 35 ms consonant/breath collar.
    if trim_excess_silence:
        amp_thresh = max(1e-4, 0.001 * raw_peak)
        active_idx = np.flatnonzero(np.abs(work) >= amp_thresh)
        if active_idx.size > 0:
            collar_n = int(round(sample_rate * 0.035))
            start_i = max(0, int(active_idx[0]) - collar_n)
            end_i = min(len(work), int(active_idx[-1]) + 1 + collar_n)
            work = work[start_i:end_i].copy()

    # Re-center DC on trimmed active body and apply smooth 8 ms cosine edge fades.
    work = work - float(np.mean(work))
    fade_n = min(len(work) // 6, int(round(sample_rate * 0.008)))
    if fade_n > 1:
        fade_in = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, fade_n)))
        fade_out = 0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, fade_n)))
        work[:fade_n] *= fade_in
        work[-fade_n:] *= fade_out

    # 3. Integrated LUFS normalization with strict < peak_limit protection and noise-boost cap.
    active_rms = float(np.sqrt(np.mean(work * work)))
    active_lufs = measure_integrated_lufs(work, sample_rate)
    if active_rms >= 1e-4 and active_lufs > -65.0:
        desired_gain = 10.0 ** ((target - active_lufs) / 20.0)
        cur_peak = float(np.max(np.abs(work)))
        max_safe_gain = peak_cap / max(cur_peak, 1e-9)
        gain = min(desired_gain, max_safe_gain, 25.0)
        work = work * gain

    # Final safety DC check and soft edge fade before studio silence pad.
    work = work - float(np.mean(work))
    if fade_n > 1:
        work[:fade_n] *= fade_in
        work[-fade_n:] *= fade_out

    cur_peak = float(np.max(np.abs(work)))
    if cur_peak >= peak_cap:
        work = work * (peak_cap / cur_peak)

    # 4. Prepend and append standardized clean silent borders (default 120 ms).
    pad_n = max(0, int(round(sample_rate * (pad_dur_ms / 1000.0))))
    if pad_n > 0:
        zeros = np.zeros(pad_n, dtype=np.float64)
        out = np.concatenate([zeros, work, zeros])
    else:
        out = work

    final_lufs = measure_integrated_lufs(out, sample_rate)
    return out, round(final_lufs, 3)


def _decode_pcm_samples(
    raw_pcm: bytes, audio_format: int, bits_per_sample: int, num_channels: int
) -> np.ndarray:
    """Convert raw PCM or IEEE float bytes into normalized float64 samples in [-1, 1]."""
    bytes_per_sample = max(1, bits_per_sample // 8)
    frame_stride = bytes_per_sample * num_channels
    usable = (len(raw_pcm) // frame_stride) * frame_stride
    buf = raw_pcm[:usable]
    if not buf:
        return np.empty(0, dtype=np.float64)

    if audio_format == 1:
        if bits_per_sample == 8:
            arr = (np.frombuffer(buf, dtype=np.uint8).astype(np.float64) - 128.0) / 128.0
        elif bits_per_sample == 16:
            arr = np.frombuffer(buf, dtype="<i2").astype(np.float64) / 32768.0
        elif bits_per_sample == 24:
            raw_u8 = np.frombuffer(buf, dtype=np.uint8).reshape(-1, 3)
            padded = np.zeros((raw_u8.shape[0], 4), dtype=np.uint8)
            padded[:, 1:] = raw_u8
            signed = padded.view("<i4").reshape(-1) >> 8
            arr = signed.astype(np.float64) / 8388608.0
        elif bits_per_sample == 32:
            arr = np.frombuffer(buf, dtype="<i4").astype(np.float64) / 2147483648.0
        else:
            raise ValueError(f"Unsupported PCM bit depth: {bits_per_sample}")
    elif audio_format == 3:
        if bits_per_sample == 32:
            arr = np.frombuffer(buf, dtype="<f4").astype(np.float64)
        elif bits_per_sample == 64:
            arr = np.frombuffer(buf, dtype="<f8").astype(np.float64)
        else:
            raise ValueError(f"Unsupported IEEE float bit depth: {bits_per_sample}")
    else:
        raise ValueError(f"Unsupported WAV audio format tag: {audio_format}")

    return arr.reshape(-1, num_channels)


def decode_wav_bytes(wav_bytes: bytes) -> DecodedAudio:
    """Decode a RIFF/WAVE payload (PCM 8/16/24/32 or IEEE float, mono/stereo)."""
    if len(wav_bytes) < 12 or wav_bytes[:4] != b"RIFF" or wav_bytes[8:12] != b"WAVE":
        raise ValueError("Invalid RIFF/WAVE header")

    audio_format = 0
    num_channels = 0
    sample_rate = 0
    bits_per_sample = 0
    raw_pcm = b""

    offset = 12
    total_len = len(wav_bytes)
    while offset + 8 <= total_len:
        chunk_id = wav_bytes[offset : offset + 4]
        chunk_size = struct.unpack_from("<I", wav_bytes, offset + 4)[0]
        data_start = offset + 8
        data_end = min(data_start + chunk_size, total_len)
        payload = wav_bytes[data_start:data_end]

        if chunk_id == b"fmt " and len(payload) >= 16:
            audio_format, num_channels, sample_rate, _, _, bits_per_sample = struct.unpack_from(
                "<HHIIHH", payload, 0
            )
            if audio_format == 0xFFFE and len(payload) >= 40:
                audio_format = struct.unpack_from("<H", payload, 24)[0]
        elif chunk_id == b"data":
            raw_pcm = payload

        offset = data_start + chunk_size + (chunk_size & 1)

    if num_channels <= 0 or sample_rate <= 0 or bits_per_sample <= 0:
        raise ValueError("Missing or invalid WAV fmt chunk")

    channels = _decode_pcm_samples(raw_pcm, audio_format, bits_per_sample, num_channels)
    if channels.size == 0:
        raise ValueError("WAV data chunk contains zero samples")
    if not np.all(np.isfinite(channels)):
        raise ValueError("WAV waveform contains NaN or Inf values")

    raw_peak = float(np.max(np.abs(channels)))
    mono = channels.mean(axis=1) if num_channels > 1 else channels[:, 0]
    return DecodedAudio(
        samples=mono,
        sample_rate=int(sample_rate),
        num_channels=int(num_channels),
        bits_per_sample=int(bits_per_sample),
        raw_peak=raw_peak,
        audio_format="wav",
    )


def encode_wav_pcm(
    samples: np.ndarray,
    sample_rate: int,
    *,
    bits_per_sample: int = 16,
) -> bytes:
    """Encode mono float64 samples in [-1, 1] into a clean 16-bit or 24-bit PCM RIFF/WAVE payload."""
    arr = np.asarray(samples, dtype=np.float64)
    if arr.ndim > 1:
        arr = arr.mean(axis=1)
    arr = arr.reshape(-1)
    if arr.size == 0:
        raise ValueError("Cannot encode empty waveform as WAV.")
    if sample_rate <= 0:
        raise ValueError(f"Invalid WAV sample_rate: {sample_rate}")
    if not np.all(np.isfinite(arr)):
        raise ValueError("Waveform contains NaN or Inf values.")
    if bits_per_sample not in (16, 24):
        raise ValueError(f"Unsupported PCM bit depth {bits_per_sample}; expected 16 or 24.")

    clipped = np.clip(arr, -1.0, 1.0)
    if bits_per_sample == 16:
        pcm_bytes = np.round(clipped * 32767.0).astype("<i2").tobytes()
        sampwidth = 2
    else:
        int32 = np.clip(np.round(clipped * 8388607.0), -8388608, 8388607).astype("<i4")
        raw_u8 = int32.view(np.uint8).reshape(-1, 4)[:, :3]
        pcm_bytes = np.ascontiguousarray(raw_u8).tobytes()
        sampwidth = 3

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav_out:
        wav_out.setnchannels(1)
        wav_out.setsampwidth(sampwidth)
        wav_out.setframerate(int(sample_rate))
        wav_out.writeframes(pcm_bytes)
    return buf.getvalue()


def encode_flac(
    samples: np.ndarray,
    sample_rate: int,
    *,
    bits_per_sample: int = 16,
    ffmpeg_path: Optional[str | Path] = None,
) -> bytes:
    """Encode mono float64 samples into lossless FLAC bytes via soundfile or ffmpeg pipe."""
    arr = np.asarray(samples, dtype=np.float64)
    if arr.ndim > 1:
        arr = arr.mean(axis=1)
    arr = arr.reshape(-1)
    if arr.size == 0:
        raise ValueError("Cannot encode empty waveform as FLAC.")
    if sample_rate <= 0:
        raise ValueError(f"Invalid FLAC sample_rate: {sample_rate}")
    if not np.all(np.isfinite(arr)):
        raise ValueError("Waveform contains NaN or Inf values.")
    if bits_per_sample not in (16, 24):
        raise ValueError(f"Unsupported FLAC bit depth {bits_per_sample}; expected 16 or 24.")

    sf_error: Optional[Exception] = None
    try:
        import soundfile as sf  # type: ignore[import-not-found]

        subtype = "PCM_24" if bits_per_sample == 24 else "PCM_16"
        buf = io.BytesIO()
        sf.write(buf, np.clip(arr, -1.0, 1.0), int(sample_rate), format="FLAC", subtype=subtype)
        data = buf.getvalue()
        if data.startswith(b"fLaC"):
            return data
        raise RuntimeError("soundfile wrote FLAC stream without 'fLaC' magic header.")
    except Exception as exc:
        sf_error = exc

    ffmpeg_bin = resolve_ffmpeg(ffmpeg_path)
    if not ffmpeg_bin or not os.path.isfile(ffmpeg_bin):
        raise RuntimeError(
            "Lossless FLAC encoding failed: neither 'soundfile' nor 'ffmpeg' is available "
            f"(soundfile error: {sf_error})."
        ) from sf_error

    wav_bytes = encode_wav_pcm(arr, sample_rate, bits_per_sample=bits_per_sample)
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "wav",
        "-i",
        "pipe:0",
        "-c:a",
        "flac",
        "-compression_level",
        "8",
        "-f",
        "flac",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, input=wav_bytes, capture_output=True, timeout=30.0, check=False)
    if proc.returncode != 0 or not proc.stdout.startswith(b"fLaC"):
        stderr_msg = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"ffmpeg lossless FLAC encoding failed (exit={proc.returncode}): {stderr_msg or 'invalid output'}"
        )
    return proc.stdout


def decode_flac_bytes(
    flac_bytes: bytes,
    *,
    ffmpeg_path: Optional[str | Path] = None,
) -> DecodedAudio:
    """Decode lossless FLAC bytes into mono float64 waveform via soundfile or ffmpeg pipe."""
    if len(flac_bytes) < 4 or not flac_bytes.startswith(b"fLaC"):
        raise ValueError("Invalid FLAC header (missing 'fLaC' magic bytes).")

    sf_error: Optional[Exception] = None
    try:
        import soundfile as sf  # type: ignore[import-not-found]

        with sf.SoundFile(io.BytesIO(flac_bytes)) as sf_in:
            data = sf_in.read(dtype="float64", always_2d=True)
            sample_rate = int(sf_in.samplerate)
            num_channels = int(sf_in.channels)
            subtype = str(sf_in.subtype or "")
        if data.size == 0:
            raise ValueError("FLAC stream contains zero samples.")
        if not np.all(np.isfinite(data)):
            raise ValueError("FLAC waveform contains NaN or Inf values.")
        bits_per_sample = 24 if "24" in subtype else 16
        raw_peak = float(np.max(np.abs(data)))
        mono = data.mean(axis=1) if num_channels > 1 else data[:, 0]
        return DecodedAudio(
            samples=mono,
            sample_rate=sample_rate,
            num_channels=num_channels,
            bits_per_sample=bits_per_sample,
            raw_peak=raw_peak,
            audio_format="flac",
        )
    except ValueError:
        raise
    except Exception as exc:
        sf_error = exc

    ffmpeg_bin = resolve_ffmpeg(ffmpeg_path)
    if not ffmpeg_bin or not os.path.isfile(ffmpeg_bin):
        raise RuntimeError(
            "FLAC decoding failed: neither 'soundfile' nor 'ffmpeg' is available "
            f"(soundfile error: {sf_error})."
        ) from sf_error

    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "flac",
        "-i",
        "pipe:0",
        "-f",
        "wav",
        "-c:a",
        "pcm_s24le",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, input=flac_bytes, capture_output=True, timeout=30.0, check=False)
    if proc.returncode != 0 or not proc.stdout.startswith(b"RIFF"):
        stderr_msg = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(
            f"Corrupt or invalid FLAC stream (ffmpeg exit={proc.returncode}): {stderr_msg}"
        )
    decoded = decode_wav_bytes(proc.stdout)
    return DecodedAudio(
        samples=decoded.samples,
        sample_rate=decoded.sample_rate,
        num_channels=decoded.num_channels,
        bits_per_sample=decoded.bits_per_sample,
        raw_peak=decoded.raw_peak,
        audio_format="flac",
    )


def decode_audio_bytes(
    audio_bytes: bytes,
    *,
    ffmpeg_path: Optional[str | Path] = None,
) -> DecodedAudio:
    """Decode either FLAC (`fLaC`) or RIFF/WAVE (`RIFF....WAVE`) lossless audio bytes."""
    if not audio_bytes or len(audio_bytes) < 12:
        raise ValueError("Empty or truncated audio payload.")
    if audio_bytes.startswith(b"fLaC"):
        return decode_flac_bytes(audio_bytes, ffmpeg_path=ffmpeg_path)
    if audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        return decode_wav_bytes(audio_bytes)
    raise ValueError("Unsupported audio container (expected 'fLaC' or 'RIFF/WAVE').")


class LosslessAudioPackager:
    """Packages studio-normalized mono audio into lossless FLAC or PCM WAV."""

    def __init__(
        self,
        ffmpeg_path: Optional[str | Path] = None,
        sample_rate: Optional[int] = None,
        default_format: Optional[str] = None,
        target_lufs: Optional[float] = None,
        studio_pad_ms: Optional[int] = None,
        bits_per_sample: int = 16,
    ) -> None:
        self._explicit_ffmpeg = ffmpeg_path
        self.ffmpeg_bin = resolve_ffmpeg(ffmpeg_path)
        self.sample_rate = int(sample_rate or settings.target_sample_rate)
        self.default_format = (default_format or settings.audio_output_format).lower()
        self.target_lufs = float(settings.target_lufs if target_lufs is None else target_lufs)
        self.studio_pad_ms = int(settings.studio_pad_ms if studio_pad_ms is None else studio_pad_ms)
        self.bits_per_sample = int(bits_per_sample)

    def normalize(
        self,
        samples: np.ndarray,
        sample_rate: Optional[int] = None,
        *,
        trim_excess_silence: bool = True,
    ) -> tuple[np.ndarray, float]:
        """Run studio conditioning (-18 LUFS, DC removal, peak < 0.98, 120 ms edges)."""
        sr = int(sample_rate or self.sample_rate)
        return normalize_studio_audio(
            samples,
            sr,
            target_lufs=self.target_lufs,
            pad_ms=self.studio_pad_ms,
            trim_excess_silence=trim_excess_silence,
        )

    def encode(
        self,
        samples: np.ndarray,
        sample_rate: Optional[int] = None,
        *,
        audio_format: Optional[str] = None,
        bits_per_sample: Optional[int] = None,
    ) -> bytes:
        """Encode samples directly to FLAC or PCM WAV with zero silent fallbacks."""
        sr = int(sample_rate or self.sample_rate)
        fmt = (audio_format or self.default_format).lower()
        bps = int(bits_per_sample or self.bits_per_sample)
        if fmt == "flac":
            return encode_flac(samples, sr, bits_per_sample=bps, ffmpeg_path=self.ffmpeg_bin)
        if fmt == "wav":
            return encode_wav_pcm(samples, sr, bits_per_sample=bps)
        raise ValueError(f"Unsupported lossless audio format: {fmt!r} (expected 'flac' or 'wav').")

    def decode(self, audio_bytes: bytes) -> DecodedAudio:
        """Decode FLAC or WAV payload into mono float64 waveform."""
        return decode_audio_bytes(audio_bytes, ffmpeg_path=self.ffmpeg_bin)

    def normalize_and_package(
        self,
        samples: np.ndarray,
        sample_rate: Optional[int] = None,
        *,
        audio_format: Optional[str] = None,
        normalize: bool = True,
        bits_per_sample: Optional[int] = None,
        trim_excess_silence: bool = True,
    ) -> PackagedAudio:
        """Studio-normalize waveform (optional) and encode to lossless FLAC/WAV."""
        sr = int(sample_rate or self.sample_rate)
        fmt = (audio_format or self.default_format).lower()
        if normalize:
            norm_samples, lufs = self.normalize(
                samples, sr, trim_excess_silence=trim_excess_silence
            )
        else:
            norm_samples = np.asarray(samples, dtype=np.float64).reshape(-1)
            lufs = round(measure_integrated_lufs(norm_samples, sr), 3)

        encoded = self.encode(
            norm_samples,
            sr,
            audio_format=fmt,
            bits_per_sample=bits_per_sample,
        )
        peak = float(np.max(np.abs(norm_samples))) if norm_samples.size > 0 else 0.0
        dur = float(len(norm_samples) / sr) if sr > 0 else 0.0
        return PackagedAudio(
            audio_bytes=encoded,
            audio_format=fmt,
            sample_rate=sr,
            duration_sec=dur,
            lufs=lufs,
            peak=peak,
            samples=norm_samples,
        )

    def compress(
        self,
        wav_bytes: bytes,
        *,
        audio_format: Optional[str] = None,
        normalize: bool = False,
    ) -> bytes:
        """Encode WAV/FLAC input bytes into configured lossless format (default FLAC)."""
        decoded = self.decode(wav_bytes)
        return self.normalize_and_package(
            decoded.samples,
            decoded.sample_rate,
            audio_format=audio_format,
            normalize=normalize,
        ).audio_bytes

    async def compress_async(
        self,
        wav_bytes: bytes,
        *,
        audio_format: Optional[str] = None,
        normalize: bool = False,
    ) -> bytes:
        """Async wrapper running lossless encoding off the FastAPI event loop."""
        return await asyncio.to_thread(
            self.compress, wav_bytes, audio_format=audio_format, normalize=normalize
        )

    async def package_async(
        self,
        samples: np.ndarray,
        sample_rate: Optional[int] = None,
        *,
        audio_format: Optional[str] = None,
        normalize: bool = True,
        bits_per_sample: Optional[int] = None,
    ) -> PackagedAudio:
        """Async wrapper running studio normalization and lossless encoding off the event loop."""
        return await asyncio.to_thread(
            self.normalize_and_package,
            samples,
            sample_rate,
            audio_format=audio_format,
            normalize=normalize,
            bits_per_sample=bits_per_sample,
        )


AudioPackager = LosslessAudioPackager
OpusCompressor = LosslessAudioPackager

__all__ = [
    "AudioPackager",
    "DecodedAudio",
    "LosslessAudioPackager",
    "OpusCompressor",
    "PackagedAudio",
    "decode_audio_bytes",
    "decode_flac_bytes",
    "decode_wav_bytes",
    "encode_flac",
    "encode_wav_pcm",
    "measure_integrated_lufs",
    "normalize_studio_audio",
    "resolve_ffmpeg",
]

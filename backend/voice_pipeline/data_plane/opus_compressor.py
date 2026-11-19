"""Compatibility alias redirecting legacy OpusCompressor imports to lossless FLAC/WAV AudioPackager."""

from __future__ import annotations

from voice_pipeline.data_plane.audio_packager import (
    AudioPackager,
    DecodedAudio,
    LosslessAudioPackager,
    OpusCompressor,
    PackagedAudio,
    decode_audio_bytes,
    decode_flac_bytes,
    decode_wav_bytes,
    encode_flac,
    encode_wav_pcm,
    measure_integrated_lufs,
    normalize_studio_audio,
    resolve_ffmpeg,
)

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

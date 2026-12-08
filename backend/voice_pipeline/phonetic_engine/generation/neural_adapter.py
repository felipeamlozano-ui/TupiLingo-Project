"""Strategy D: Clean neural TTS & vocoder adapter interface (VITS, FastSpeech 2, YourTTS, HiFi-GAN).

Provides documented compatibility, license, and hardware metadata.
NEVER fakes neural weights: if a real backend/checkpoint is not loaded,
`is_available()` returns False and `synthesize()` raises `NeuralBackendUnavailableError`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Callable, Optional, Union

import numpy as np
from pydantic import BaseModel, Field

from voice_pipeline.phonetic_engine.generation.reference_generator import (
    TARGET_SAMPLE_RATE,
    GeneratedAudioArtifact,
    encode_wav_22050_mono_pcm16,
    normalize_audio_safe,
)
from voice_pipeline.phonetic_engine.phonetic_compiler import PhoneticIR


class NeuralBackendUnavailableError(RuntimeError):
    """Raised when a neural TTS/vocoder adapter has no loaded weights or runtime."""


class NeuralModelMetadata(BaseModel):
    """Compatibility, license, and hardware requirements for a neural backend."""

    model_id: str
    architecture: str
    license: str
    min_vram_gb: float
    cpu_supported: bool
    native_sample_rate: int
    supported_inputs: list[str] = Field(default_factory=list)
    requires_checkpoint: bool = True
    notes: str = ""


InferenceCallable = Callable[[PhoneticIR], tuple[np.ndarray, int]]


class NeuralTTSAdapter(ABC):
    """Abstract base class for neural TTS and vocoder adapters."""

    def __init__(
        self,
        checkpoint_path: Optional[Union[str, Path]] = None,
        inference_fn: Optional[InferenceCallable] = None,
    ) -> None:
        self.checkpoint_path = Path(checkpoint_path) if checkpoint_path is not None else None
        self._inference_fn = inference_fn

    @property
    @abstractmethod
    def metadata(self) -> NeuralModelMetadata:
        """Return model compatibility, license, and hardware metadata."""

    def is_available(self) -> bool:
        """True only if a real inference callable or existing checkpoint is configured."""
        if self._inference_fn is not None:
            return True
        if self.checkpoint_path is not None and self.checkpoint_path.exists():
            return True
        return False

    def synthesize(
        self,
        ir: PhoneticIR,
        sample_id: str,
        output_path: Optional[Union[str, Path]] = None,
    ) -> tuple[GeneratedAudioArtifact, bytes]:
        """Synthesize via the configured real neural backend and standardize to 22050 Hz WAV."""
        if not self.is_available():
            raise NeuralBackendUnavailableError(
                f"{self.metadata.model_id} is unavailable: no real checkpoint or inference backend loaded "
                "(faked neural weights are strictly prohibited)."
            )
        if self._inference_fn is None:
            raise NeuralBackendUnavailableError(
                f"Checkpoint {self.checkpoint_path} found, but no runtime `inference_fn` is attached."
            )

        raw_samples, native_sr = self._inference_fn(ir)
        normed, _, _, _ = normalize_audio_safe(raw_samples, target_lufs=-18.0, peak_ceiling_dbfs=-1.0)
        wav_bytes, final_samples, peak_dbfs, lufs_approx, clipped = encode_wav_22050_mono_pcm16(
            normed,
            native_sr,
            output_path=output_path,
        )

        artifact = GeneratedAudioArtifact(
            sample_id=sample_id,
            source_type="synthetic_neural",
            is_independent_recording=False,
            source_recording_id=ir.record_id,
            word=ir.grafia_original,
            ipa=ir.ipa_canonica,
            generation_method=f"strategy_d_neural_{self.metadata.architecture.lower()}",
            generation_parameters={
                "model_id": self.metadata.model_id,
                "native_sample_rate": native_sr,
                "checkpoint_path": str(self.checkpoint_path) if self.checkpoint_path else None,
            },
            parameter_provenance={"neural_acoustic_model": "experimental"},
            duration_sec=round(len(final_samples) / float(TARGET_SAMPLE_RATE), 4),
            peak_dbfs=peak_dbfs,
            lufs_approx=lufs_approx,
            clipped=clipped,
            output_path=str(output_path) if output_path is not None else None,
            provenance_note=f"Neural synthesis via {self.metadata.model_id} ({self.metadata.license}).",
        )
        return (artifact, wav_bytes)


class VITSAdapter(NeuralTTSAdapter):
    """Adapter for VITS / MMS-TTS end-to-end variational TTS models."""

    @property
    def metadata(self) -> NeuralModelMetadata:
        return NeuralModelMetadata(
            model_id="vits-tupi-adapter",
            architecture="VITS",
            license="MPL-2.0 / CC-BY-NC-4.0 (MMS weights)",
            min_vram_gb=4.0,
            cpu_supported=True,
            native_sample_rate=22050,
            supported_inputs=["PhoneticIR.espeak_ipa_sequence", "PhoneticIR.guarani_bridge_sequence"],
            notes="Supports end-to-end phoneme-to-waveform synthesis; requires fine-tuned checkpoint for /ɨ/ and /ʔ/.",
        )


class FastSpeech2Adapter(NeuralTTSAdapter):
    """Adapter for FastSpeech 2 with explicit duration/pitch/energy predictors."""

    @property
    def metadata(self) -> NeuralModelMetadata:
        return NeuralModelMetadata(
            model_id="fastspeech2-tupi-adapter",
            architecture="FastSpeech2",
            license="Apache-2.0",
            min_vram_gb=4.0,
            cpu_supported=True,
            native_sample_rate=22050,
            supported_inputs=["PhoneticIR.segments", "PhoneticIR.prosody"],
            notes="Ideal for explicit PhoneticIR segment duration and F0 contour conditioning.",
        )


class YourTTSAdapter(NeuralTTSAdapter):
    """Adapter for YourTTS multilingual zero-shot speaker-conditioned VITS."""

    @property
    def metadata(self) -> NeuralModelMetadata:
        return NeuralModelMetadata(
            model_id="yourtts-tupi-adapter",
            architecture="YourTTS",
            license="MPL-2.0",
            min_vram_gb=6.0,
            cpu_supported=True,
            native_sample_rate=16000,
            supported_inputs=["PhoneticIR.espeak_ipa_sequence", "speaker_embedding"],
            notes="Native 16 kHz output is resampled to 22050 Hz mono PCM 16-bit.",
        )


class HiFiGANVocoderAdapter(NeuralTTSAdapter):
    """Adapter for HiFi-GAN neural vocoder (mel-spectrogram / acoustic features -> waveform)."""

    @property
    def metadata(self) -> NeuralModelMetadata:
        return NeuralModelMetadata(
            model_id="hifigan-vocoder-adapter",
            architecture="HiFi-GAN",
            license="MIT",
            min_vram_gb=2.0,
            cpu_supported=True,
            native_sample_rate=22050,
            supported_inputs=["mel_spectrogram", "ArticulatoryParameterSequence"],
            notes="Lightweight neural vocoder compatible with FastSpeech 2 or articulatory mel-specs.",
        )


class NeuralAdapterRegistry:
    """Registry of documented neural TTS/vocoder adapters."""

    def __init__(self) -> None:
        self._adapters: dict[str, NeuralTTSAdapter] = {
            "vits": VITSAdapter(),
            "fastspeech2": FastSpeech2Adapter(),
            "yourtts": YourTTSAdapter(),
            "hifigan": HiFiGANVocoderAdapter(),
        }

    def list_metadata(self) -> dict[str, NeuralModelMetadata]:
        return {k: v.metadata for k, v in self._adapters.items()}

    def get(self, name: str) -> NeuralTTSAdapter:
        if name not in self._adapters:
            raise KeyError(f"Unknown neural adapter: {name}")
        return self._adapters[name]

    def available_adapters(self) -> list[str]:
        return [k for k, v in self._adapters.items() if v.is_available()]

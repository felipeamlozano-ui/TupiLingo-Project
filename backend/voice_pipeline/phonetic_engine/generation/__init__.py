"""Modular audio generation & processing strategies for Tupi Antigo (Fase 5)."""

from voice_pipeline.phonetic_engine.generation.articulatory_generator import (
    ArticulatoryFrame,
    ArticulatoryParameterSequence,
    generate_articulatory_audio,
    ir_to_articulatory_sequence,
    synthesize_articulatory_waveform,
)
from voice_pipeline.phonetic_engine.generation.augmentation import (
    AugmentationParams,
    add_seeded_subtle_noise,
    apply_mild_channel_eq,
    augment_audio,
    wsola_time_stretch,
)
from voice_pipeline.phonetic_engine.generation.neural_adapter import (
    FastSpeech2Adapter,
    HiFiGANVocoderAdapter,
    NeuralAdapterRegistry,
    NeuralBackendUnavailableError,
    NeuralModelMetadata,
    NeuralTTSAdapter,
    VITSAdapter,
    YourTTSAdapter,
)
from voice_pipeline.phonetic_engine.generation.reference_generator import (
    TARGET_SAMPLE_RATE,
    GeneratedAudioArtifact,
    encode_wav_22050_mono_pcm16,
    normalize_audio_safe,
    process_reference_segment,
    resample_to_target,
    trim_silence_preserving_transitions,
)

__all__ = [
    "ArticulatoryFrame",
    "ArticulatoryParameterSequence",
    "AugmentationParams",
    "FastSpeech2Adapter",
    "GeneratedAudioArtifact",
    "HiFiGANVocoderAdapter",
    "NeuralAdapterRegistry",
    "NeuralBackendUnavailableError",
    "NeuralModelMetadata",
    "NeuralTTSAdapter",
    "TARGET_SAMPLE_RATE",
    "VITSAdapter",
    "YourTTSAdapter",
    "add_seeded_subtle_noise",
    "apply_mild_channel_eq",
    "augment_audio",
    "encode_wav_22050_mono_pcm16",
    "generate_articulatory_audio",
    "ir_to_articulatory_sequence",
    "normalize_audio_safe",
    "process_reference_segment",
    "resample_to_target",
    "synthesize_articulatory_waveform",
    "trim_silence_preserving_transitions",
    "wsola_time_stretch",
]

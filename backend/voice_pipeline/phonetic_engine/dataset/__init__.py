"""Dataset Factory, Splitting, Validation, Export & TTS Integration package (Fase 7)."""

from voice_pipeline.phonetic_engine.dataset.builder import (
    DATASET_SUBDIRS,
    DEFAULT_DATASET_ROOT,
    DatasetFactory,
    DatasetSampleMetadata,
)
from voice_pipeline.phonetic_engine.dataset.exporter import (
    export_all_formats,
    export_csv,
    export_fastspeech2_manifest,
    export_jsonl,
    export_torchaudio_manifest,
    export_vits_filelist,
)
from voice_pipeline.phonetic_engine.dataset.split import (
    EXPANSION_POLICY,
    SMALL_CORPUS_LIMITATION_NOTE,
    SplitResult,
    split_grouped_by_recording,
    verify_no_group_leakage,
)
from voice_pipeline.phonetic_engine.dataset.tts_integration import (
    TTSDatasetAdapter,
    TTSTrainingRecord,
)
from voice_pipeline.phonetic_engine.dataset.validation import (
    DatasetValidationReport,
    WavIntegrityResult,
    check_wav_integrity,
    validate_dataset,
)

__all__ = [
    "DATASET_SUBDIRS",
    "DEFAULT_DATASET_ROOT",
    "DatasetFactory",
    "DatasetSampleMetadata",
    "DatasetValidationReport",
    "EXPANSION_POLICY",
    "SMALL_CORPUS_LIMITATION_NOTE",
    "SplitResult",
    "TTSDatasetAdapter",
    "TTSTrainingRecord",
    "WavIntegrityResult",
    "check_wav_integrity",
    "export_all_formats",
    "export_csv",
    "export_fastspeech2_manifest",
    "export_jsonl",
    "export_torchaudio_manifest",
    "export_vits_filelist",
    "split_grouped_by_recording",
    "validate_dataset",
    "verify_no_group_leakage",
]

"""Corpus ingestion, manifest, and integrity validation package."""

from voice_pipeline.phonetic_engine.corpus.ingestion import (
    compute_sha256,
    convert_ogg_to_wav,
    extract_timestamp_from_filename,
    ingest_tupi_zip,
)
from voice_pipeline.phonetic_engine.corpus.integrity import (
    AudioProbeResult,
    IntegrityReport,
    probe_audio_ffprobe,
    read_wav_pcm16,
    validate_wav_integrity,
)
from voice_pipeline.phonetic_engine.corpus.manifest import (
    NAVARRO_22_WORDS,
    NAVARRO_BY_TIMESTAMP,
    NAVARRO_BY_WORD_ID,
    CorpusEntry,
    CorpusManifest,
    NavarroWordSpec,
    load_manifest,
    save_manifest,
)

__all__ = [
    "AudioProbeResult",
    "CorpusEntry",
    "CorpusManifest",
    "IntegrityReport",
    "NAVARRO_22_WORDS",
    "NAVARRO_BY_TIMESTAMP",
    "NAVARRO_BY_WORD_ID",
    "NavarroWordSpec",
    "compute_sha256",
    "convert_ogg_to_wav",
    "extract_timestamp_from_filename",
    "ingest_tupi_zip",
    "load_manifest",
    "probe_audio_ffprobe",
    "read_wav_pcm16",
    "save_manifest",
    "validate_wav_integrity",
]

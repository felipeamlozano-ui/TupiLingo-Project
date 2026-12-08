"""TTS Training Integration Layer for Tupi Antigo (VITS / FastSpeech2 / Torchaudio)."""

from __future__ import annotations

from typing import Any, Optional, Sequence

from pydantic import BaseModel, Field

from voice_pipeline.phonetic_engine.dataset.builder import DatasetSampleMetadata


class TTSAudioRef(BaseModel):
    path: Optional[str] = None
    sample_rate: Optional[int] = None
    duration: Optional[float] = None


class TTSProvenance(BaseModel):
    sample_id: str
    source_type: str
    source_recording_id: Optional[str] = None
    parent_sample_id: Optional[str] = None
    generation_method: str
    corpus_version: str


class TTSTrainingRecord(BaseModel):
    """Unified TTS training item: audio + text + ipa + phonemes + duration/alignment + speaker + provenance."""

    audio: TTSAudioRef
    text: str
    ipa: str
    phonemes: list[str]
    duration: Optional[float] = None
    alignment: Optional[list[dict[str, Any]]] = None
    speaker: Optional[str] = None
    provenance: TTSProvenance


class TTSDatasetAdapter:
    """Converts validated DatasetSampleMetadata records into TTS-ready training records."""

    def __init__(self, approved_only: bool = True) -> None:
        self.approved_only = approved_only

    def build_records(
        self,
        samples: Sequence[DatasetSampleMetadata],
        alignments: Optional[dict[str, list[dict[str, Any]]]] = None,
    ) -> list[TTSTrainingRecord]:
        records: list[TTSTrainingRecord] = []
        for s in samples:
            if self.approved_only and s.phonetic_quality_status != "approved":
                continue
            records.append(
                TTSTrainingRecord(
                    audio=TTSAudioRef(
                        path=s.audio_path,
                        sample_rate=s.sample_rate,
                        duration=s.duration,
                    ),
                    text=s.word,
                    ipa=s.ipa,
                    phonemes=list(s.phonemes),
                    duration=s.duration,
                    alignment=(alignments or {}).get(s.sample_id),
                    speaker=s.speaker_id,
                    provenance=TTSProvenance(
                        sample_id=s.sample_id,
                        source_type=s.source_type,
                        source_recording_id=s.source_recording_id,
                        parent_sample_id=s.parent_sample_id,
                        generation_method=s.generation_method,
                        corpus_version=s.corpus_version,
                    ),
                )
            )
        return records

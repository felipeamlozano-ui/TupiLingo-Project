"""Dataset integrity, WAV validation, and provenance checks."""

from __future__ import annotations

import wave
from pathlib import Path
from typing import Sequence

import numpy as np
from pydantic import BaseModel, Field

from voice_pipeline.phonetic_engine.dataset.builder import DatasetSampleMetadata
from voice_pipeline.phonetic_engine.dataset.split import SplitResult, verify_no_group_leakage


class WavIntegrityResult(BaseModel):
    """Result of checking a WAV file on disk."""

    path: str
    valid: bool
    sample_rate: int | None = None
    channels: int | None = None
    sample_width_bytes: int | None = None
    duration_sec: float | None = None
    error: str | None = None


class DatasetValidationReport(BaseModel):
    """Aggregate dataset validation report."""

    valid: bool
    total_samples: int
    wav_checked: int
    wav_failed: int
    metadata_errors: list[str] = Field(default_factory=list)
    wav_errors: list[str] = Field(default_factory=list)
    leakage_errors: list[str] = Field(default_factory=list)


def check_wav_integrity(wav_path: str | Path) -> WavIntegrityResult:
    """Verify that a WAV file exists, has a valid header, non-zero frames, and finite PCM."""
    path = Path(wav_path)
    if not path.exists() or not path.is_file():
        return WavIntegrityResult(path=str(path), valid=False, error="file_not_found")
    if path.stat().st_size < 44:
        return WavIntegrityResult(path=str(path), valid=False, error="file_too_small")

    try:
        with wave.open(str(path), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sr = wf.getframerate()
            n_frames = wf.getnframes()
            raw = wf.readframes(n_frames)
    except Exception as exc:
        return WavIntegrityResult(path=str(path), valid=False, error=f"wave_error: {exc}")

    if sr <= 0 or channels <= 0 or n_frames <= 0:
        return WavIntegrityResult(
            path=str(path),
            valid=False,
            sample_rate=sr,
            channels=channels,
            sample_width_bytes=sampwidth,
            error="empty_or_invalid_header",
        )

    if sampwidth == 2:
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
        if not np.all(np.isfinite(arr)):
            return WavIntegrityResult(path=str(path), valid=False, error="non_finite_samples")

    return WavIntegrityResult(
        path=str(path),
        valid=True,
        sample_rate=sr,
        channels=channels,
        sample_width_bytes=sampwidth,
        duration_sec=round(float(n_frames) / float(sr), 4),
    )


def validate_dataset(
    samples: Sequence[DatasetSampleMetadata],
    split_result: SplitResult | None = None,
    require_audio_files: bool = False,
) -> DatasetValidationReport:
    """Validate metadata provenance, WAV file integrity, and split leakage."""
    metadata_errors: list[str] = []
    wav_errors: list[str] = []
    wav_checked = 0
    wav_failed = 0

    seen_ids: set[str] = set()
    for s in samples:
        if s.sample_id in seen_ids:
            metadata_errors.append(f"Duplicate sample_id: {s.sample_id}")
        seen_ids.add(s.sample_id)

        if not s.corpus_version:
            metadata_errors.append(f"{s.sample_id}: missing corpus_version")
        if s.source_type == "augmented" and not s.parent_sample_id:
            metadata_errors.append(f"{s.sample_id}: augmented sample missing parent_sample_id")
        if s.source_type in ("real", "augmented") and not s.source_recording_id:
            metadata_errors.append(
                f"{s.sample_id}: {s.source_type} sample missing source_recording_id"
            )

        if s.audio_path:
            wav_checked += 1
            res = check_wav_integrity(s.audio_path)
            if not res.valid:
                wav_failed += 1
                wav_errors.append(f"{s.sample_id}: {res.error}")
        elif require_audio_files:
            wav_failed += 1
            wav_errors.append(f"{s.sample_id}: missing audio_path")

    leakage_errors: list[str] = []
    if split_result is not None:
        _, leakage_errors = verify_no_group_leakage(split_result)

    valid = not metadata_errors and not wav_errors and not leakage_errors
    return DatasetValidationReport(
        valid=valid,
        total_samples=len(samples),
        wav_checked=wav_checked,
        wav_failed=wav_failed,
        metadata_errors=metadata_errors,
        wav_errors=wav_errors,
        leakage_errors=leakage_errors,
    )

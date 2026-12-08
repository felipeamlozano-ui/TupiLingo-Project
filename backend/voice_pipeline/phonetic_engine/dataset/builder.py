"""DatasetFactory & canonical metadata schema for Tupi Antigo speech dataset (Fase 7)."""

from __future__ import annotations

import json
import shutil
import wave
from pathlib import Path
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, Field

DEFAULT_DATASET_ROOT = Path(__file__).resolve().parents[2] / "data" / "dataset"

DATASET_SUBDIRS: tuple[str, ...] = (
    "real/navarro",
    "augmented/navarro",
    "synthetic/articulatory",
    "synthetic/neural",
    "rejected",
    "pending_review",
    "metadata",
    "manifests",
    "exports",
)

SourceType = Literal["real", "augmented", "synthetic_articulatory", "synthetic_neural"]
QualityStatus = Literal["approved", "rejected", "pending_review", "unverified"]
ReviewStatus = Literal["pending_review", "approved", "rejected", "auto_approved"]
QualityTier = Literal["gold", "platinum", "silver", "rejected"]


class DatasetSampleMetadata(BaseModel):
    """Complete provenance & quality metadata schema for one dataset sample.

    Missing values MUST remain None (null in JSON) — never invent defaults.
    """

    sample_id: str
    source_type: SourceType
    source_recording_id: Optional[str] = None
    parent_sample_id: Optional[str] = None
    word: str
    ipa: str
    phonemes: list[str]
    language: str = "tpw"
    historical_stage: str = "Tupi Antigo clássico"
    speaker_id: Optional[str] = None
    generation_method: str
    generation_parameters: Optional[dict[str, Any]] = None
    sample_rate: Optional[int] = None
    duration: Optional[float] = None
    segmentation_status: Optional[str] = None
    phonetic_quality_status: QualityStatus = "unverified"
    quality_score: Optional[float] = None
    review_status: ReviewStatus = "pending_review"
    corpus_version: str
    audio_path: Optional[str] = None
    quality_tier: Optional[QualityTier] = None
    curriculum_run_id: Optional[str] = None
    phoneme_accuracy_pct: Optional[float] = None


def _probe_wav_header(wav_path: Path) -> tuple[Optional[int], Optional[float]]:
    """Read actual sample_rate and duration from a WAV file without inventing values."""
    if not wav_path.exists() or not wav_path.is_file():
        return None, None
    try:
        with wave.open(str(wav_path), "rb") as wf:
            sr = wf.getframerate()
            n_frames = wf.getnframes()
            if sr > 0 and n_frames >= 0:
                return int(sr), round(float(n_frames) / float(sr), 4)
    except Exception:
        return None, None
    return None, None


class DatasetFactory:
    """Manages directory layout, sample ingestion, and metadata persistence."""

    def __init__(self, root_dir: Union[str, Path] = DEFAULT_DATASET_ROOT) -> None:
        self.root_dir = Path(root_dir)
        self._records: dict[str, DatasetSampleMetadata] = {}

    def ensure_layout(self) -> dict[str, Path]:
        """Create the canonical dataset directory layout and return paths."""
        paths: dict[str, Path] = {}
        for rel in DATASET_SUBDIRS:
            p = self.root_dir / rel
            p.mkdir(parents=True, exist_ok=True)
            paths[rel] = p
        return paths

    def _target_bucket(self, meta: DatasetSampleMetadata) -> str:
        if meta.phonetic_quality_status == "rejected" or meta.review_status == "rejected":
            return "rejected"
        if meta.phonetic_quality_status == "pending_review" or meta.review_status == "pending_review":
            return "pending_review"
        mapping = {
            "real": "real/navarro",
            "augmented": "augmented/navarro",
            "synthetic_articulatory": "synthetic/articulatory",
            "synthetic_neural": "synthetic/neural",
        }
        return mapping[meta.source_type]

    def ingest_sample(
        self,
        metadata: DatasetSampleMetadata,
        audio_source_path: Optional[Union[str, Path]] = None,
        copy_audio: bool = True,
    ) -> DatasetSampleMetadata:
        """Ingest a sample into the dataset directory layout and persist its metadata."""
        self.ensure_layout()
        bucket = self._target_bucket(metadata)
        dest_dir = self.root_dir / bucket

        data = metadata.model_dump()
        if audio_source_path is not None:
            src = Path(audio_source_path)
            if src.exists():
                dest_audio = dest_dir / f"{metadata.sample_id}.wav"
                if copy_audio and src.resolve() != dest_audio.resolve():
                    shutil.copy2(src, dest_audio)
                elif not copy_audio:
                    dest_audio = src
                sr, dur = _probe_wav_header(dest_audio)
                if data["sample_rate"] is None and sr is not None:
                    data["sample_rate"] = sr
                if data["duration"] is None and dur is not None:
                    data["duration"] = dur
                data["audio_path"] = str(dest_audio)

        record = DatasetSampleMetadata(**data)
        self._records[record.sample_id] = record

        meta_file = self.root_dir / "metadata" / f"{record.sample_id}.json"
        meta_file.write_text(
            json.dumps(record.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return record

    def write_catalog_jsonl(self, filename: str = "catalog.jsonl") -> Path:
        """Persist all ingested records to metadata/<filename>."""
        self.ensure_layout()
        out_path = self.root_dir / "metadata" / filename
        lines = [
            json.dumps(rec.model_dump(), ensure_ascii=False)
            for rec in self._records.values()
        ]
        out_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return out_path

    def load_catalog(self) -> list[DatasetSampleMetadata]:
        """Load all sample metadata JSON files from metadata/."""
        meta_dir = self.root_dir / "metadata"
        if not meta_dir.exists():
            return []
        loaded: list[DatasetSampleMetadata] = []
        for p in sorted(meta_dir.glob("*.json")):
            raw = json.loads(p.read_text(encoding="utf-8"))
            rec = DatasetSampleMetadata(**raw)
            self._records[rec.sample_id] = rec
            loaded.append(rec)
        return loaded

    @property
    def records(self) -> list[DatasetSampleMetadata]:
        return list(self._records.values())

    def export_gold_subset(
        self,
        output_dir: Optional[Union[str, Path]] = None,
        filename: str = "gold_subset.jsonl",
    ) -> Path:
        """Export approved gold-tier samples to exports/<filename> (or custom output_dir)."""
        self.ensure_layout()
        if not self._records:
            self.load_catalog()

        target_dir = Path(output_dir) if output_dir is not None else (self.root_dir / "exports")
        target_dir.mkdir(parents=True, exist_ok=True)
        out_path = target_dir / filename

        gold_records = [
            rec
            for rec in self._records.values()
            if rec.quality_tier == "gold"
            and rec.phonetic_quality_status != "rejected"
            and rec.review_status != "rejected"
        ]
        lines = [json.dumps(rec.model_dump(), ensure_ascii=False) for rec in gold_records]
        out_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return out_path

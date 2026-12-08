"""Dataset exporters: JSONL, CSV, PyTorch/Torchaudio manifest, VITS, and FastSpeech2."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Sequence

from voice_pipeline.phonetic_engine.dataset.builder import DatasetSampleMetadata
from voice_pipeline.phonetic_engine.dataset.split import SplitResult
from voice_pipeline.phonetic_engine.dataset.validation import check_wav_integrity


def export_jsonl(samples: Sequence[DatasetSampleMetadata], output_path: str | Path) -> Path:
    """Export samples to JSONL preserving null (None) for missing fields."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(s.model_dump(), ensure_ascii=False) for s in samples]
    out.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return out


def export_csv(samples: Sequence[DatasetSampleMetadata], output_path: str | Path) -> Path:
    """Export samples to CSV with canonical schema columns."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(DatasetSampleMetadata.model_fields.keys())
    with out.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for s in samples:
            row = s.model_dump()
            row["phonemes"] = " ".join(s.phonemes)
            row["generation_parameters"] = (
                json.dumps(s.generation_parameters, ensure_ascii=False)
                if s.generation_parameters is not None
                else ""
            )
            writer.writerow(row)
    return out


def export_torchaudio_manifest(
    split_result: SplitResult,
    output_dir: str | Path,
) -> dict[str, Path]:
    """Export PyTorch/Torchaudio-compatible JSONL manifests per split."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    outputs: dict[str, Path] = {}
    for split_name, items in (
        ("train", split_result.train),
        ("val", split_result.val),
        ("test", split_result.test),
    ):
        path = out_dir / f"torchaudio_{split_name}.jsonl"
        lines: list[str] = []
        for s in items:
            entry = {
                "audio_filepath": s.audio_path,
                "text": s.word,
                "ipa": s.ipa,
                "phonemes": s.phonemes,
                "duration": s.duration,
                "sample_rate": s.sample_rate,
                "speaker_id": s.speaker_id,
                "source_type": s.source_type,
                "source_recording_id": s.source_recording_id,
                "split": split_name,
            }
            lines.append(json.dumps(entry, ensure_ascii=False))
        path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        outputs[split_name] = path
    return outputs


def export_vits_filelist(
    samples: Sequence[DatasetSampleMetadata],
    output_path: str | Path,
) -> Path:
    """Export VITS pipe-delimited filelist: audio_path|speaker_id|ipa|phonemes."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for s in samples:
        spk = s.speaker_id or "unknown"
        ph = " ".join(s.phonemes)
        lines.append(f"{s.audio_path or ''}|{spk}|{s.ipa}|{ph}")
    out.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return out


def export_fastspeech2_manifest(
    samples: Sequence[DatasetSampleMetadata],
    output_path: str | Path,
    alignments: dict[str, list[dict[str, Any]]] | None = None,
) -> Path:
    """Export FastSpeech2 JSON manifest with phoneme sequences and optional alignments."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    for s in samples:
        records.append(
            {
                "sample_id": s.sample_id,
                "audio_path": s.audio_path,
                "text": s.word,
                "ipa": s.ipa,
                "phonemes": s.phonemes,
                "speaker_id": s.speaker_id,
                "duration": s.duration,
                "sample_rate": s.sample_rate,
                "alignment": (alignments or {}).get(s.sample_id),
                "provenance": {
                    "source_type": s.source_type,
                    "source_recording_id": s.source_recording_id,
                    "parent_sample_id": s.parent_sample_id,
                    "corpus_version": s.corpus_version,
                },
            }
        )
    out.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def export_all_formats(
    dataset_root: str | Path,
    samples: Sequence[DatasetSampleMetadata],
    split_result: SplitResult,
    verify_wavs: bool = True,
) -> dict[str, Any]:
    """Run WAV integrity checks (if enabled) and export JSONL, CSV, Torchaudio, VITS, FastSpeech2."""
    root = Path(dataset_root)
    exports_dir = root / "exports"
    manifests_dir = root / "manifests"
    exports_dir.mkdir(parents=True, exist_ok=True)
    manifests_dir.mkdir(parents=True, exist_ok=True)

    wav_failures: list[str] = []
    if verify_wavs:
        for s in samples:
            if s.audio_path:
                res = check_wav_integrity(s.audio_path)
                if not res.valid:
                    wav_failures.append(f"{s.sample_id}: {res.error}")

    jsonl_path = export_jsonl(samples, exports_dir / "dataset.jsonl")
    csv_path = export_csv(samples, exports_dir / "dataset.csv")
    torchaudio_paths = export_torchaudio_manifest(split_result, manifests_dir)
    vits_path = export_vits_filelist(samples, exports_dir / "vits_filelist.txt")
    fs2_path = export_fastspeech2_manifest(samples, exports_dir / "fastspeech2_manifest.json")

    return {
        "jsonl": str(jsonl_path),
        "csv": str(csv_path),
        "torchaudio": {k: str(v) for k, v in torchaudio_paths.items()},
        "vits": str(vits_path),
        "fastspeech2": str(fs2_path),
        "wav_failures": wav_failures,
    }

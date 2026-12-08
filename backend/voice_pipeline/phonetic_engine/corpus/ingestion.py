"""Idempotent ingestion of Prof. Navarro's 22 OGG Opus recordings from Tupi.zip."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from voice_pipeline.phonetic_engine.corpus.integrity import (
    probe_audio_ffprobe,
    validate_wav_integrity,
)
from voice_pipeline.phonetic_engine.corpus.manifest import (
    NAVARRO_BY_TIMESTAMP,
    CorpusEntry,
    CorpusManifest,
    load_manifest,
    save_manifest,
)

TIMESTAMP_RE = re.compile(r"(\d{2}\.\d{2}\.\d{2})")


def compute_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_timestamp_from_filename(filename: str) -> str:
    match = TIMESTAMP_RE.search(filename)
    if not match:
        raise ValueError(f"Could not extract HH.MM.SS timestamp from filename: {filename}")
    return match.group(1)


def convert_ogg_to_wav(ogg_path: Path, wav_path: Path, sample_rate: int) -> Path:
    """Convert an OGG Opus file to mono 16-bit PCM WAV at target sample rate via ffmpeg."""
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-i",
        str(ogg_path),
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-c:a",
        "pcm_s16le",
        str(wav_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed converting {ogg_path} -> {wav_path}: {proc.stderr.strip()}")
    return wav_path


def ingest_tupi_zip(
    zip_path: Path,
    corpus_root: Path,
    overwrite_processed: bool = False,
) -> CorpusManifest:
    """Ingest Tupi.zip: preserve original .ogg immutably, transcode 48k/22.05k WAVs, validate, and update manifest."""
    if not zip_path.exists():
        raise FileNotFoundError(f"Corpus zip not found: {zip_path}")

    original_dir = corpus_root / "original" / "navarro"
    processed_48k_dir = corpus_root / "processed" / "navarro" / "48000"
    processed_22k_dir = corpus_root / "processed" / "navarro" / "22050"
    metadata_dir = corpus_root / "metadata" / "navarro"
    manifest_path = corpus_root / "manifests" / "corpus_manifest.json"

    for d in (original_dir, processed_48k_dir, processed_22k_dir, metadata_dir, manifest_path.parent):
        d.mkdir(parents=True, exist_ok=True)

    manifest = load_manifest(manifest_path)

    with zipfile.ZipFile(zip_path, "r") as zf:
        ogg_infos = [
            info for info in zf.infolist()
            if not info.is_dir() and info.filename.lower().endswith(".ogg")
        ]
        # Sort chronologically by HH.MM.SS in filename
        ogg_infos.sort(key=lambda info: extract_timestamp_from_filename(Path(info.filename).name))

        for info in ogg_infos:
            orig_name = Path(info.filename).name
            ts = extract_timestamp_from_filename(orig_name)
            if ts not in NAVARRO_BY_TIMESTAMP:
                raise KeyError(f"Timestamp {ts} from {orig_name} not in official 22-word Navarro table")

            spec = NAVARRO_BY_TIMESTAMP[ts]
            ts_compact = ts.replace(".", "")
            recording_id = f"navarro_{spec.word_id}_{ts_compact}"

            # Preserve original .ogg immutably
            orig_dest = original_dir / orig_name
            raw_bytes = zf.read(info.filename)
            zip_sha256 = hashlib.sha256(raw_bytes).hexdigest()
            if orig_dest.exists():
                existing_sha = compute_sha256(orig_dest)
                if existing_sha != zip_sha256:
                    raise RuntimeError(
                        f"Immutable original mismatch for {orig_dest}: "
                        f"existing={existing_sha} != zip={zip_sha256}"
                    )
            else:
                orig_dest.write_bytes(raw_bytes)

            existing_entry = manifest.get_by_recording_id(recording_id)
            wav_48k = processed_48k_dir / f"{recording_id}.wav"
            wav_22k = processed_22k_dir / f"{recording_id}.wav"

            # Probe original
            probe = probe_audio_ffprobe(orig_dest)

            # Transcode 48kHz & 22050Hz if missing or overwrite requested
            if overwrite_processed or not wav_48k.exists():
                convert_ogg_to_wav(orig_dest, wav_48k, 48000)
            if overwrite_processed or not wav_22k.exists():
                convert_ogg_to_wav(orig_dest, wav_22k, 22050)

            rep_48k = validate_wav_integrity(
                wav_48k, expected_sr=48000, expected_channels=1, expected_duration=probe.duration
            )
            rep_22k = validate_wav_integrity(
                wav_22k, expected_sr=22050, expected_channels=1, expected_duration=probe.duration
            )

            all_passed = rep_48k.passed and rep_22k.passed
            has_warnings = bool(rep_48k.warnings or rep_22k.warnings)
            if not all_passed:
                processing_status = "failed"
            elif has_warnings:
                processing_status = "validated_with_warnings"
            else:
                processing_status = "validated"

            # Preserve manual review decisions on idempotent re-runs
            if existing_entry and existing_entry.sha256 == zip_sha256 and existing_entry.review_status in ("approved", "rejected"):
                review_status = existing_entry.review_status
                ingestion_date = existing_entry.ingestion_date
            else:
                review_status = "priority_manual_review" if spec.priority_review else "pending"
                ingestion_date = (
                    existing_entry.ingestion_date
                    if existing_entry
                    else datetime.now(timezone.utc).isoformat()
                )

            entry = CorpusEntry(
                recording_id=recording_id,
                word_id=spec.word_id,
                word=spec.word,
                ipa=spec.ipa,
                timestamp=spec.timestamp,
                original_filename=orig_name,
                original_path=str(orig_dest),
                sha256=zip_sha256,
                codec=probe.codec,
                sample_rate=probe.sample_rate,
                channels=probe.channels,
                duration=round(probe.duration, 4),
                ingestion_date=ingestion_date,
                processing_status=processing_status,
                review_status=review_status,
                priority_review=spec.priority_review,
                processed_48k_path=str(wav_48k),
                processed_22k_path=str(wav_22k),
                integrity_48k=rep_48k.to_dict(),
                integrity_22k=rep_22k.to_dict(),
            )
            manifest.upsert_entry(entry)

            meta_path = metadata_dir / f"{recording_id}.json"
            meta_path.write_text(
                json.dumps(entry.to_dict(), indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

    save_manifest(manifest, manifest_path)
    return manifest

"""Hybrid word-realization segmenter for Navarro's 22-word Tupi corpus."""

from __future__ import annotations

import json
import re
import unicodedata
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from voice_pipeline.phonetic_engine.corpus.integrity import read_wav_pcm16
from voice_pipeline.phonetic_engine.corpus.manifest import (
    CorpusEntry,
    CorpusManifest,
    load_manifest,
)
from voice_pipeline.phonetic_engine.segmentation.alignment import align_segment_to_word
from voice_pipeline.phonetic_engine.segmentation.vad import (
    SpeechRegion,
    detect_speech_regions,
)


def _slugify_word(word: str) -> str:
    nfkd = unicodedata.normalize("NFKD", word)
    ascii_only = "".join(c for c in nfkd if not unicodedata.combining(c))
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", ascii_only).strip("_").lower()
    return slug or "word"


def write_wav_pcm16(wav_path: Path, samples: np.ndarray, sample_rate: int) -> Path:
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return wav_path


@dataclass
class SegmentRecord:
    recording_id: str
    segment_id: str
    word_id: str
    word: str
    ipa: str
    start_time: float
    end_time: float
    duration: float
    segmentation_confidence: float
    review_status: str
    segment_wav_path: str
    source_wav_path: str
    priority_review: bool = False
    manually_adjusted: bool = False
    reviewer_note: Optional[str] = None
    acoustic_metrics: Dict[str, Any] = field(default_factory=dict)
    alignment: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SegmentRecord":
        return cls(**data)


def _compute_confidence(
    region: SpeechRegion,
    noise_floor_db: float,
    all_durations: List[float],
    duration_plausible: bool,
) -> float:
    snr = max(0.0, region.peak_db - noise_floor_db)
    snr_score = min(1.0, snr / 28.0)

    dur = region.end_time - region.start_time
    dur_score = 1.0 if duration_plausible else 0.55

    if len(all_durations) >= 2:
        med = float(np.median(all_durations))
        rel_diff = abs(dur - med) / max(med, 0.1)
        consistency_score = max(0.3, 1.0 - 0.5 * rel_diff)
    else:
        consistency_score = 0.7

    conf = 0.45 * snr_score + 0.30 * dur_score + 0.25 * consistency_score
    return round(float(np.clip(conf, 0.0, 1.0)), 4)


def segment_recording(
    entry: CorpusEntry,
    corpus_root: Path,
    min_pause_ms: float = 220.0,
    min_segment_ms: float = 160.0,
    confidence_threshold: float = 0.78,
) -> List[SegmentRecord]:
    """Segment a single 48kHz recording into realized word tokens without blind 1/3 splits."""
    if not entry.processed_48k_path:
        raise ValueError(f"Missing processed_48k_path for {entry.recording_id}")

    source_wav = Path(entry.processed_48k_path)
    samples, sr, _, _ = read_wav_pcm16(source_wav)
    regions, _, noise_floor_db = detect_speech_regions(
        samples, sr, min_pause_ms=min_pause_ms, min_segment_ms=min_segment_ms
    )

    word_slug = _slugify_word(entry.word)
    seg_dir = corpus_root / "segments" / "navarro" / f"{entry.word_id}_{word_slug}"
    seg_dir.mkdir(parents=True, exist_ok=True)

    durations = [r.end_time - r.start_time for r in regions]
    records: List[SegmentRecord] = []

    for idx, region in enumerate(regions, start=1):
        seg_id = f"{entry.recording_id}_seg{idx:02d}"
        s_idx = max(0, int(round(region.start_time * sr)))
        e_idx = min(len(samples), int(round(region.end_time * sr)))
        seg_samples = samples[s_idx:e_idx]
        seg_dur = round((e_idx - s_idx) / float(sr), 4)

        seg_wav_path = seg_dir / f"{seg_id}.wav"
        write_wav_pcm16(seg_wav_path, seg_samples, sr)

        align = align_segment_to_word(entry.word_id, entry.word, entry.ipa, seg_dur)
        conf = _compute_confidence(region, noise_floor_db, durations, align.duration_plausible)

        # Review status rules:
        # 1) e'yma & tatã -> priority_manual_review
        # 2) uncertain cuts (low confidence or unusual count/duration) -> pending
        # 3) clear high-confidence cuts -> auto_approved
        if entry.priority_review:
            rev_status = "priority_manual_review"
        elif conf < confidence_threshold or not align.duration_plausible or len(regions) < 2:
            rev_status = "pending"
        else:
            rev_status = "auto_approved"

        records.append(
            SegmentRecord(
                recording_id=entry.recording_id,
                segment_id=seg_id,
                word_id=entry.word_id,
                word=entry.word,
                ipa=entry.ipa,
                start_time=region.start_time,
                end_time=region.end_time,
                duration=seg_dur,
                segmentation_confidence=conf,
                review_status=rev_status,
                segment_wav_path=str(seg_wav_path),
                source_wav_path=str(source_wav),
                priority_review=entry.priority_review,
                acoustic_metrics={
                    "peak_db": region.peak_db,
                    "mean_db": region.mean_db,
                    "noise_floor_db": round(noise_floor_db, 2),
                    "mean_zcr": region.mean_zcr,
                    "peak_flux": region.peak_flux,
                    "onset_transient_strength": region.onset_transient_strength,
                    "offset_transient_strength": region.offset_transient_strength,
                },
                alignment=align.to_dict(),
            )
        )

    # Save per-recording segmentation metadata
    meta_path = corpus_root / "metadata" / "navarro" / f"{entry.recording_id}_segments.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(
        json.dumps([r.to_dict() for r in records], indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return records


def segment_corpus(
    corpus_root: Path,
    manifest_path: Optional[Path] = None,
    min_pause_ms: float = 220.0,
    min_segment_ms: float = 160.0,
) -> Dict[str, Any]:
    """Segment all recordings in corpus_manifest.json and write segmentation_report.json."""
    m_path = manifest_path or (corpus_root / "manifests" / "corpus_manifest.json")
    manifest: CorpusManifest = load_manifest(m_path)

    all_segments: List[SegmentRecord] = []
    per_recording_counts: Dict[str, int] = {}

    for entry in sorted(manifest.entries, key=lambda e: e.word_id):
        segs = segment_recording(
            entry,
            corpus_root=corpus_root,
            min_pause_ms=min_pause_ms,
            min_segment_ms=min_segment_ms,
        )
        all_segments.extend(segs)
        per_recording_counts[entry.recording_id] = len(segs)

    report = {
        "corpus_name": manifest.corpus_name,
        "total_recordings": len(manifest.entries),
        "total_segments": len(all_segments),
        "per_recording_counts": per_recording_counts,
        "segments": [s.to_dict() for s in all_segments],
    }

    report_path = corpus_root / "manifests" / "segmentation_report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return report

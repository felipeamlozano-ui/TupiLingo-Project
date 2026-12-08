"""Manual review helper for adjusting segment bounds and approving/rejecting segments."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from voice_pipeline.phonetic_engine.corpus.integrity import read_wav_pcm16
from voice_pipeline.phonetic_engine.segmentation.segmenter import write_wav_pcm16


def load_segmentation_report(report_path: Path) -> Dict[str, Any]:
    return json.loads(report_path.read_text(encoding="utf-8"))


def save_segmentation_report(report: Dict[str, Any], report_path: Path) -> Path:
    report_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return report_path


def _find_segment(report: Dict[str, Any], segment_id: str) -> Dict[str, Any]:
    for seg in report.get("segments", []):
        if seg.get("segment_id") == segment_id:
            return seg
    raise KeyError(f"Segment not found: {segment_id}")


def update_segment_bounds(
    report_path: Path,
    segment_id: str,
    start_time: float,
    end_time: float,
    reextract_wav: bool = True,
) -> Dict[str, Any]:
    """Update segment start/end times and optionally re-slice its 48kHz WAV."""
    if start_time < 0.0 or end_time <= start_time:
        raise ValueError(f"Invalid bounds: start_time={start_time}, end_time={end_time}")

    report = load_segmentation_report(report_path)
    seg = _find_segment(report, segment_id)

    if reextract_wav:
        source_wav = Path(seg["source_wav_path"])
        samples, sr, _, _ = read_wav_pcm16(source_wav)
        max_dur = len(samples) / float(sr)
        if end_time > max_dur + 1e-4:
            raise ValueError(f"end_time={end_time} exceeds recording duration {max_dur:.4f}s")
        s_idx = max(0, int(round(start_time * sr)))
        e_idx = min(len(samples), int(round(end_time * sr)))
        write_wav_pcm16(Path(seg["segment_wav_path"]), samples[s_idx:e_idx], sr)
        seg["duration"] = round((e_idx - s_idx) / float(sr), 4)
    else:
        seg["duration"] = round(end_time - start_time, 4)

    seg["start_time"] = round(start_time, 4)
    seg["end_time"] = round(end_time, 4)
    seg["manually_adjusted"] = True
    save_segmentation_report(report, report_path)
    return seg


def approve_segment(
    report_path: Path,
    segment_id: str,
    reviewer_note: Optional[str] = None,
) -> Dict[str, Any]:
    report = load_segmentation_report(report_path)
    seg = _find_segment(report, segment_id)
    seg["review_status"] = "approved"
    if reviewer_note is not None:
        seg["reviewer_note"] = reviewer_note
    save_segmentation_report(report, report_path)
    return seg


def reject_segment(
    report_path: Path,
    segment_id: str,
    reviewer_note: Optional[str] = None,
) -> Dict[str, Any]:
    report = load_segmentation_report(report_path)
    seg = _find_segment(report, segment_id)
    seg["review_status"] = "rejected"
    if reviewer_note is not None:
        seg["reviewer_note"] = reviewer_note
    save_segmentation_report(report, report_path)
    return seg


def list_pending_reviews(
    report_path: Path,
    priority_first: bool = True,
) -> List[Dict[str, Any]]:
    report = load_segmentation_report(report_path)
    pending = [
        s for s in report.get("segments", [])
        if s.get("review_status") in ("priority_manual_review", "pending")
    ]
    if priority_first:
        pending.sort(key=lambda s: (0 if s.get("review_status") == "priority_manual_review" else 1, s.get("segment_id", "")))
    return pending

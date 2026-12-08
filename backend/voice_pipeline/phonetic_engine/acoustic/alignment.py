"""Acoustic landmark alignment with calibrated confidence scores and manual correction hooks.

Never treats low-confidence auto-alignment as ground truth: segments below
`confidence_threshold` are flagged `is_low_confidence=True` and set
`requires_manual_review=True`.
"""

from __future__ import annotations

from typing import Any, Optional
import numpy as np
from pydantic import BaseModel, Field

from voice_pipeline.phonetic_engine.acoustic.feature_extraction import (
    _detect_transition_flux_peaks,
)
from voice_pipeline.phonetic_engine.acoustic.formants import _frame_periodicity


class AlignedSegment(BaseModel):
    """Single phoneme/segment boundary alignment with confidence and manual-edit provenance."""

    index: int
    ipa_symbol: str
    phoneme_class: str = "unknown"
    start_sec: float
    end_sec: float
    duration_sec: float
    confidence: float
    is_low_confidence: bool = False
    landmark_type: str = "proportional_interpolated"
    is_manually_corrected: bool = False
    original_start_sec: Optional[float] = None
    original_end_sec: Optional[float] = None
    reviewer: Optional[str] = None
    correction_note: str = ""


class AlignmentResult(BaseModel):
    """Full utterance acoustic-phonetic alignment with review status."""

    record_id: str = ""
    total_duration_sec: float = 0.0
    active_start_sec: float = 0.0
    active_end_sec: float = 0.0
    segments: list[AlignedSegment] = Field(default_factory=list)
    overall_confidence: float = 0.0
    low_confidence_indices: list[int] = Field(default_factory=list)
    requires_manual_review: bool = True
    confidence_threshold: float = 0.55
    alignment_method: str = "acoustic_landmark_dp"


def _seg_attr(seg: Any, key: str, default: Any = None) -> Any:
    if isinstance(seg, dict):
        return seg.get(key, default)
    return getattr(seg, key, default)


def _score_segment_acoustic_match(
    seg_slice: np.ndarray,
    sr: int,
    phoneme_class: str,
) -> float:
    """Compute acoustic consistency score [0, 1] for an aligned audio slice."""
    if len(seg_slice) < max(32, int(sr * 0.008)):
        return 0.25

    rms = float(np.sqrt(np.mean(seg_slice * seg_slice)))
    zcr = float(np.mean(np.abs(np.diff(np.signbit(seg_slice)))))
    periodicity = _frame_periodicity(seg_slice, sr) if len(seg_slice) >= int(sr * 0.015) else 0.0

    pclass = phoneme_class.lower()
    if "vowel" in pclass or "semivowel" in pclass or "nasal_consonant" in pclass or "tap" in pclass:
        score = 0.55 * min(1.0, periodicity / 0.65) + 0.45 * min(1.0, rms / 0.12)
    elif "fricative" in pclass:
        score = 0.6 * min(1.0, zcr / 0.28) + 0.4 * min(1.0, rms / 0.08)
    elif "glottal" in pclass or "plosive" in pclass:
        # Expect lower mean energy (closure) or transient
        closure_cue = 1.0 - min(1.0, rms / 0.35)
        score = 0.55 * closure_cue + 0.45 * 0.65
    else:
        score = 0.5 * min(1.0, rms / 0.1) + 0.5 * periodicity

    return float(np.clip(score, 0.05, 0.98))


def align_phonemes_to_audio(
    samples: np.ndarray,
    sr: int,
    ir_or_segments: Any,
    confidence_threshold: float = 0.55,
    record_id: str = "",
) -> AlignmentResult:
    """Align PhoneticIR (or segment list) to audio using acoustic landmarks.

    Snap-aligns proportional segment boundaries to nearby spectral flux / energy
    landmarks while preserving strict monotonic ordering.
    """
    arr = np.asarray(samples, dtype=np.float32)
    total_dur = len(arr) / float(sr) if sr > 0 else 0.0

    if hasattr(ir_or_segments, "segments"):
        raw_segments = list(ir_or_segments.segments)
        if not record_id:
            record_id = str(getattr(ir_or_segments, "record_id", ""))
    elif isinstance(ir_or_segments, list):
        raw_segments = ir_or_segments
    else:
        raise ValueError("ir_or_segments must be a PhoneticIR or a list of segments.")

    if not raw_segments or len(arr) == 0 or sr <= 0:
        return AlignmentResult(
            record_id=record_id,
            total_duration_sec=round(total_dur, 4),
            confidence_threshold=confidence_threshold,
            requires_manual_review=True,
        )

    peak = float(np.max(np.abs(arr)))
    if peak < 1e-6:
        return AlignmentResult(
            record_id=record_id,
            total_duration_sec=round(total_dur, 4),
            confidence_threshold=confidence_threshold,
            requires_manual_review=True,
        )
    norm = arr / peak

    # Active speech bounds
    hop_len = max(16, int(sr * 0.005))
    rms_env = np.asarray(
        [float(np.sqrt(np.mean(norm[i : min(len(norm), i + hop_len * 2)] ** 2))) for i in range(0, len(norm), hop_len)],
        dtype=np.float32,
    )
    active_idx = np.where(rms_env >= 0.05)[0]
    if len(active_idx) == 0:
        act_start = 0.0
        act_end = total_dur
    else:
        act_start = max(0.0, (int(active_idx[0]) * hop_len) / float(sr) - 0.01)
        act_end = min(total_dur, ((int(active_idx[-1]) + 2) * hop_len) / float(sr) + 0.01)

    active_span = max(0.02, act_end - act_start)

    # Expected relative durations from PhoneticIR
    target_durs = [max(15.0, float(_seg_attr(s, "target_duration_ms", 70.0))) for s in raw_segments]
    total_target = sum(target_durs)

    # Extract spectral flux landmarks inside active span
    landmarks = [t for t in _detect_transition_flux_peaks(norm, sr) if act_start < t < act_end]

    # Initial proportional boundaries, snapped to nearest unused landmark within tolerance
    raw_bounds: list[float] = [act_start]
    cum = 0.0
    used_landmarks: set[int] = set()
    landmark_types: list[str] = []

    for i in range(len(raw_segments) - 1):
        cum += target_durs[i]
        prop_t = act_start + active_span * (cum / total_target)
        max_snap = max(0.015, active_span * 0.12)
        best_lm_idx: Optional[int] = None
        best_dist = max_snap
        for lm_i, lm_t in enumerate(landmarks):
            if lm_i in used_landmarks:
                continue
            if lm_t <= raw_bounds[-1] + 0.012:
                continue
            remaining_min = 0.012 * (len(raw_segments) - 1 - i)
            if lm_t >= act_end - remaining_min:
                continue
            dist = abs(lm_t - prop_t)
            if dist < best_dist:
                best_dist = dist
                best_lm_idx = lm_i

        if best_lm_idx is not None:
            used_landmarks.add(best_lm_idx)
            raw_bounds.append(landmarks[best_lm_idx])
            landmark_types.append("spectral_flux_landmark")
        else:
            clamped = max(raw_bounds[-1] + 0.01, min(act_end - 0.01 * (len(raw_segments) - 1 - i), prop_t))
            raw_bounds.append(clamped)
            landmark_types.append("proportional_interpolated")

    raw_bounds.append(act_end)
    landmark_types.append("utterance_offset")

    aligned_segs: list[AlignedSegment] = []
    low_conf_indices: list[int] = []

    for i, seg in enumerate(raw_segments):
        s_t = round(raw_bounds[i], 4)
        e_t = round(raw_bounds[i + 1], 4)
        dur_t = round(max(0.0, e_t - s_t), 4)
        s_idx = int(s_t * sr)
        e_idx = min(len(norm), int(e_t * sr))
        pclass = str(_seg_attr(seg, "phoneme_class", "unknown"))
        ipa = str(_seg_attr(seg, "ipa_symbol", "?"))

        acoustic_conf = _score_segment_acoustic_match(norm[s_idx:e_idx], sr, pclass)
        lm_bonus = 0.12 if landmark_types[i] == "spectral_flux_landmark" else -0.05
        conf = round(float(np.clip(acoustic_conf + lm_bonus, 0.05, 0.99)), 3)
        is_low = conf < confidence_threshold
        if is_low:
            low_conf_indices.append(i)

        aligned_segs.append(
            AlignedSegment(
                index=i,
                ipa_symbol=ipa,
                phoneme_class=pclass,
                start_sec=s_t,
                end_sec=e_t,
                duration_sec=dur_t,
                confidence=conf,
                is_low_confidence=is_low,
                landmark_type=landmark_types[i],
            )
        )

    overall_conf = round(float(np.mean([s.confidence for s in aligned_segs])), 3) if aligned_segs else 0.0
    requires_review = bool(low_conf_indices) or (overall_conf < confidence_threshold)

    return AlignmentResult(
        record_id=record_id,
        total_duration_sec=round(total_dur, 4),
        active_start_sec=round(act_start, 4),
        active_end_sec=round(act_end, 4),
        segments=aligned_segs,
        overall_confidence=overall_conf,
        low_confidence_indices=low_conf_indices,
        requires_manual_review=requires_review,
        confidence_threshold=confidence_threshold,
    )


def apply_manual_correction(
    alignment: AlignmentResult,
    segment_index: int,
    new_start_sec: float,
    new_end_sec: float,
    reviewer: str = "human",
    note: str = "",
) -> AlignmentResult:
    """Apply a manual boundary correction to one segment and adjust neighbors cleanly."""
    if segment_index < 0 or segment_index >= len(alignment.segments):
        raise IndexError(f"segment_index {segment_index} out of range [0, {len(alignment.segments)})")
    if new_end_sec <= new_start_sec:
        raise ValueError("new_end_sec must be strictly greater than new_start_sec.")
    if new_start_sec < 0.0 or (alignment.total_duration_sec > 0 and new_end_sec > alignment.total_duration_sec + 1e-4):
        raise ValueError("Corrected bounds exceed audio duration.")

    updated = alignment.model_copy(deep=True)
    seg = updated.segments[segment_index]
    if seg.original_start_sec is None:
        seg.original_start_sec = seg.start_sec
    if seg.original_end_sec is None:
        seg.original_end_sec = seg.end_sec

    seg.start_sec = round(new_start_sec, 4)
    seg.end_sec = round(new_end_sec, 4)
    seg.duration_sec = round(new_end_sec - new_start_sec, 4)
    seg.confidence = 1.0
    seg.is_low_confidence = False
    seg.is_manually_corrected = True
    seg.landmark_type = "manual_correction"
    seg.reviewer = reviewer
    seg.correction_note = note

    # Keep adjacent segments contiguous without negative durations
    if segment_index > 0:
        prev_seg = updated.segments[segment_index - 1]
        if prev_seg.end_sec > seg.start_sec or prev_seg.end_sec < seg.start_sec:
            if prev_seg.original_end_sec is None:
                prev_seg.original_end_sec = prev_seg.end_sec
            prev_seg.end_sec = seg.start_sec
            if prev_seg.start_sec >= prev_seg.end_sec:
                prev_seg.start_sec = max(0.0, round(prev_seg.end_sec - 0.01, 4))
            prev_seg.duration_sec = round(max(0.0, prev_seg.end_sec - prev_seg.start_sec), 4)

    if segment_index + 1 < len(updated.segments):
        next_seg = updated.segments[segment_index + 1]
        if next_seg.start_sec != seg.end_sec:
            if next_seg.original_start_sec is None:
                next_seg.original_start_sec = next_seg.start_sec
            next_seg.start_sec = seg.end_sec
            if next_seg.end_sec <= next_seg.start_sec:
                next_seg.end_sec = round(next_seg.start_sec + 0.01, 4)
            next_seg.duration_sec = round(max(0.0, next_seg.end_sec - next_seg.start_sec), 4)

    updated.low_confidence_indices = [s.index for s in updated.segments if s.is_low_confidence]
    updated.overall_confidence = round(float(np.mean([s.confidence for s in updated.segments])), 3)
    updated.requires_manual_review = bool(updated.low_confidence_indices) or (
        updated.overall_confidence < updated.confidence_threshold
    )
    return updated


def approve_alignment(
    alignment: AlignmentResult,
    reviewer: str = "human",
    note: str = "Verified by reviewer",
) -> AlignmentResult:
    """Explicitly approve an alignment after human inspection."""
    updated = alignment.model_copy(deep=True)
    for seg in updated.segments:
        if seg.reviewer is None:
            seg.reviewer = reviewer
        if note and not seg.correction_note:
            seg.correction_note = note
        seg.is_low_confidence = False
    updated.low_confidence_indices = []
    updated.requires_manual_review = False
    return updated

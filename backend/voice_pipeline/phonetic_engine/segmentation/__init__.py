"""Hybrid acoustic segmentation, alignment, and manual review package."""

from voice_pipeline.phonetic_engine.segmentation.alignment import (
    AlignmentMetadata,
    align_segment_to_word,
    estimate_syllable_count,
)
from voice_pipeline.phonetic_engine.segmentation.review import (
    approve_segment,
    list_pending_reviews,
    load_segmentation_report,
    reject_segment,
    save_segmentation_report,
    update_segment_bounds,
)
from voice_pipeline.phonetic_engine.segmentation.segmenter import (
    SegmentRecord,
    segment_corpus,
    segment_recording,
    write_wav_pcm16,
)
from voice_pipeline.phonetic_engine.segmentation.vad import (
    FrameFeatures,
    SpeechRegion,
    detect_speech_regions,
    extract_frame_features,
)

__all__ = [
    "AlignmentMetadata",
    "FrameFeatures",
    "SegmentRecord",
    "SpeechRegion",
    "align_segment_to_word",
    "approve_segment",
    "detect_speech_regions",
    "estimate_syllable_count",
    "extract_frame_features",
    "list_pending_reviews",
    "load_segmentation_report",
    "reject_segment",
    "save_segmentation_report",
    "segment_corpus",
    "segment_recording",
    "update_segment_bounds",
    "write_wav_pcm16",
]

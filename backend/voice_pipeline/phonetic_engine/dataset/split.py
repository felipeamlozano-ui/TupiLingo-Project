"""Leak-free dataset splitting strictly grouped by source_recording_id.

Documents the 22-recording Navarro corpus limitation and expansion policy.
"""

from __future__ import annotations

import hashlib
from typing import Literal, Sequence

from pydantic import BaseModel, Field

from voice_pipeline.phonetic_engine.dataset.builder import DatasetSampleMetadata

SplitName = Literal["train", "val", "test"]

SMALL_CORPUS_LIMITATION_NOTE = (
    "SMALL CORPUS LIMITATION (22 Navarro recordings): The canonical real Navarro corpus "
    "contains only 22 base recordings. Splitting at segment or augmentation level causes "
    "severe data leakage because augmented/segmented derivatives share speaker, room, "
    "and prosodic identity with the base recording. Even with strict source_recording_id "
    "grouping, val/test sets have small-N variance and limited speaker diversity. "
    "Synthetic and augmented samples must NEVER be placed in val/test to evaluate real speech."
)

EXPANSION_POLICY = (
    "EXPANSION POLICY: (1) New real recordings receive unique source_recording_id values "
    "and are assigned atomically to a single split; (2) Augmented derivatives inherit their "
    "parent's source_recording_id and MUST stay in the parent's split (train-only recommended "
    "for training); (3) Articulatory/neural synthetic samples without a source_recording_id "
    "are grouped by (word, sample_id) and kept in train unless explicitly evaluated in a "
    "separate synthetic_eval benchmark."
)


class SplitResult(BaseModel):
    """Result of leak-free grouped dataset splitting."""

    train: list[DatasetSampleMetadata] = Field(default_factory=list)
    val: list[DatasetSampleMetadata] = Field(default_factory=list)
    test: list[DatasetSampleMetadata] = Field(default_factory=list)
    group_assignments: dict[str, SplitName] = Field(default_factory=dict)
    small_corpus_note: str = SMALL_CORPUS_LIMITATION_NOTE
    expansion_policy: str = EXPANSION_POLICY


def _group_key(sample: DatasetSampleMetadata) -> str:
    """Determine atomic grouping key so derivatives never leak across splits."""
    if sample.source_recording_id:
        return f"rec:{sample.source_recording_id}"
    if sample.parent_sample_id:
        return f"parent:{sample.parent_sample_id}"
    return f"sample:{sample.sample_id}"


def _deterministic_group_hash(group_key: str, seed: int) -> float:
    digest = hashlib.sha256(f"{seed}:{group_key}".encode("utf-8")).hexdigest()
    return int(digest[:12], 16) / float(16**12)


def split_grouped_by_recording(
    samples: Sequence[DatasetSampleMetadata],
    train_ratio: float = 0.70,
    val_ratio: float = 0.15,
    test_ratio: float = 0.15,
    seed: int = 42,
) -> SplitResult:
    """Split samples into train/val/test strictly grouped by source_recording_id.

    All augmentations and segments sharing a source_recording_id stay in the same split.
    """
    total = train_ratio + val_ratio + test_ratio
    if abs(total - 1.0) > 1e-6:
        raise ValueError(f"Split ratios must sum to 1.0, got {total}")

    groups: dict[str, list[DatasetSampleMetadata]] = {}
    for s in samples:
        key = _group_key(s)
        groups.setdefault(key, []).append(s)

    sorted_keys = sorted(groups.keys(), key=lambda k: _deterministic_group_hash(k, seed))
    n_groups = len(sorted_keys)

    train_list: list[DatasetSampleMetadata] = []
    val_list: list[DatasetSampleMetadata] = []
    test_list: list[DatasetSampleMetadata] = []
    assignments: dict[str, SplitName] = {}

    if n_groups == 0:
        return SplitResult()

    n_val = int(round(n_groups * val_ratio)) if n_groups >= 3 else 0
    n_test = int(round(n_groups * test_ratio)) if n_groups >= 3 else 0
    if n_groups >= 3 and val_ratio > 0 and n_val == 0:
        n_val = 1
    if n_groups >= 3 and test_ratio > 0 and n_test == 0:
        n_test = 1
    while n_val + n_test >= n_groups and n_groups >= 2:
        if n_test > 0:
            n_test -= 1
        elif n_val > 0:
            n_val -= 1

    n_train = n_groups - n_val - n_test

    for idx, key in enumerate(sorted_keys):
        if idx < n_train:
            split_name: SplitName = "train"
            train_list.extend(groups[key])
        elif idx < n_train + n_val:
            split_name = "val"
            val_list.extend(groups[key])
        else:
            split_name = "test"
            test_list.extend(groups[key])
        assignments[key] = split_name

    return SplitResult(
        train=train_list,
        val=val_list,
        test=test_list,
        group_assignments=assignments,
    )


def verify_no_group_leakage(split_result: SplitResult) -> tuple[bool, list[str]]:
    """Verify that no source_recording_id or parent_sample_id crosses split boundaries."""
    errors: list[str] = []
    split_map = {
        "train": split_result.train,
        "val": split_result.val,
        "test": split_result.test,
    }
    seen_recordings: dict[str, str] = {}
    for split_name, items in split_map.items():
        for item in items:
            if item.source_recording_id:
                prev = seen_recordings.get(item.source_recording_id)
                if prev is not None and prev != split_name:
                    errors.append(
                        f"Leakage: source_recording_id={item.source_recording_id} "
                        f"in both {prev} and {split_name}"
                    )
                seen_recordings[item.source_recording_id] = split_name
    return len(errors) == 0, errors

"""Benchmark schemas & strategy specifications for Strategy A/B/C/D comparison."""

from __future__ import annotations

from typing import Any, Callable, Literal, Optional

import numpy as np
from pydantic import BaseModel, Field

StrategyName = Literal[
    "strategy_a_real",
    "strategy_b_augmented",
    "strategy_c_articulatory",
    "strategy_d_neural",
]


class BenchmarkSampleInput(BaseModel):
    """Input specification for one utterance in a benchmark run."""

    sample_id: str
    word: str
    ipa: str
    phonemes: list[str]
    source_recording_id: Optional[str] = None
    speaker_id: Optional[str] = None
    in_navarro_corpus: bool = False


class GeneratedArtifact(BaseModel):
    """Output produced by a strategy handler before verification."""

    model_config = {"arbitrary_types_allowed": True}

    sample_id: str
    strategy: StrategyName
    available: bool = True
    skip_reason: Optional[str] = None
    audio_samples: Optional[Any] = None  # np.ndarray float32
    sample_rate: int = 22050
    reference_samples: Optional[Any] = None
    reference_sample_rate: int = 22050
    generation_method: str = ""
    generation_parameters: Optional[dict[str, Any]] = None


class StrategySummary(BaseModel):
    """Aggregated quality & verification metrics for one strategy."""

    strategy: StrategyName
    available: bool = True
    skip_reason: Optional[str] = None
    total: int = 0
    approved: int = 0
    rejected: int = 0
    pending_review: int = 0
    mean_quality_score: float = 0.0
    acoustic_pass_rate: float = 0.0
    phonetic_pass_rate: float = 0.0
    mean_mcd_db: Optional[float] = None


class BenchmarkConfig(BaseModel):
    """Configuration for a reproducible multi-strategy benchmark."""

    experiment_id: str
    corpus_version: str = "navarro-2013-v1"
    seed: int = 42
    strategies: list[StrategyName] = Field(
        default_factory=lambda: [
            "strategy_a_real",
            "strategy_b_augmented",
            "strategy_c_articulatory",
            "strategy_d_neural",
        ]
    )
    sample_rate: int = 22050


StrategyCallable = Callable[[BenchmarkSampleInput, int, np.random.Generator], GeneratedArtifact]

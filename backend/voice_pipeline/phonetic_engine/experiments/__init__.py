"""Reproducible Experiments & Benchmarking package (Fase 8 / 10)."""

from voice_pipeline.phonetic_engine.experiments.benchmark import (
    BenchmarkConfig,
    BenchmarkSampleInput,
    GeneratedArtifact,
    StrategyCallable,
    StrategyName,
    StrategySummary,
)
from voice_pipeline.phonetic_engine.experiments.registry import (
    DEFAULT_EXPERIMENTS_DIR,
    ExperimentRecord,
    ExperimentRegistry,
)
from voice_pipeline.phonetic_engine.experiments.runner import ReproducibleBenchmarkRunner

__all__ = [
    "BenchmarkConfig",
    "BenchmarkSampleInput",
    "DEFAULT_EXPERIMENTS_DIR",
    "ExperimentRecord",
    "ExperimentRegistry",
    "GeneratedArtifact",
    "ReproducibleBenchmarkRunner",
    "StrategyCallable",
    "StrategyName",
    "StrategySummary",
]

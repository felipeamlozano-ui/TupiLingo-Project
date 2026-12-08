"""Experiment Registry for reproducible Tupi Antigo speech benchmarks (Fase 8 / 10)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

DEFAULT_EXPERIMENTS_DIR = (
    Path(__file__).resolve().parents[2] / "data" / "experiments"
)


class ExperimentRecord(BaseModel):
    """Complete reproducible record of a benchmark experiment."""

    experiment_id: str
    code_version: str
    config: dict[str, Any]
    corpus_version: str
    seed: int
    hardware: dict[str, Any]
    duration_sec: float
    counts: dict[str, dict[str, int]] = Field(default_factory=dict)
    metrics: dict[str, Any] = Field(default_factory=dict)
    logs: list[str] = Field(default_factory=list)


class ExperimentRegistry:
    """Persists and retrieves ExperimentRecord artifacts on disk."""

    def __init__(self, root_dir: str | Path = DEFAULT_EXPERIMENTS_DIR) -> None:
        self.root_dir = Path(root_dir)

    def save(self, record: ExperimentRecord) -> Path:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        out_path = self.root_dir / f"{record.experiment_id}.json"
        out_path.write_text(
            json.dumps(record.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return out_path

    def load(self, experiment_id: str) -> ExperimentRecord:
        path = self.root_dir / f"{experiment_id}.json"
        if not path.exists():
            raise FileNotFoundError(f"Experiment not found: {path}")
        return ExperimentRecord(**json.loads(path.read_text(encoding="utf-8")))

    def list_experiments(self) -> list[str]:
        if not self.root_dir.exists():
            return []
        return sorted(p.stem for p in self.root_dir.glob("*.json"))

    def compare(self, exp_id_a: str, exp_id_b: str) -> dict[str, Any]:
        a = self.load(exp_id_a)
        b = self.load(exp_id_b)
        return {
            "experiment_a": a.experiment_id,
            "experiment_b": b.experiment_id,
            "seed_match": a.seed == b.seed,
            "corpus_version_match": a.corpus_version == b.corpus_version,
            "metrics_a": a.metrics,
            "metrics_b": b.metrics,
        }

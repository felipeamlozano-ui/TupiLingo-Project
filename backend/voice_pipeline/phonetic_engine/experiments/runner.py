"""Reproducible Benchmark Runner comparing Strategy A (real), B (augmented), C (articulatory), D (neural)."""

from __future__ import annotations

import os
import platform
import random
import subprocess
import time
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np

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
from voice_pipeline.phonetic_engine.verification.independent_auditor_v2 import (
    IndependentAuditorV2,
    reconcile_gate_and_audit,
)
from voice_pipeline.phonetic_engine.verification.quality_gate import PhoneticQualityGate


def _get_git_code_version(cwd: Optional[Path] = None) -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(cwd or Path(__file__).resolve().parents[2]),
            capture_output=True,
            text=True,
            timeout=3,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return "unknown"


def _collect_hardware_info() -> dict[str, Any]:
    gpu_available = False
    try:
        import torch  # type: ignore[import-not-found]
        gpu_available = bool(torch.cuda.is_available())
    except ImportError:
        gpu_available = False

    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python_version": platform.python_version(),
        "cpu_count": os.cpu_count() or 1,
        "gpu_available": gpu_available,
    }


def _default_neural_unavailable_handler(
    item: BenchmarkSampleInput,
    sample_rate: int,
    rng: np.random.Generator,
) -> GeneratedArtifact:
    """Default Strategy D handler when no neural checkpoint/GPU adapter is wired."""
    return GeneratedArtifact(
        sample_id=item.sample_id,
        strategy="strategy_d_neural",
        available=False,
        skip_reason="neural_adapter_unavailable_no_checkpoint",
        sample_rate=sample_rate,
        generation_method="neural_adapter",
    )


class ReproducibleBenchmarkRunner:
    """Runs Strategy A/B/C/D with fixed seed, quality gate + blind audit, and full provenance."""

    def __init__(
        self,
        registry: Optional[ExperimentRegistry] = None,
        quality_gate: Optional[PhoneticQualityGate] = None,
        blind_auditor: Optional[IndependentAuditorV2] = None,
    ) -> None:
        self.registry = registry or ExperimentRegistry(DEFAULT_EXPERIMENTS_DIR)
        self.quality_gate = quality_gate or PhoneticQualityGate()
        self.blind_auditor = blind_auditor or IndependentAuditorV2()

    def run(
        self,
        config: BenchmarkConfig,
        samples: Sequence[BenchmarkSampleInput],
        handlers: Optional[dict[StrategyName, StrategyCallable]] = None,
        persist: bool = True,
    ) -> ExperimentRecord:
        t0 = time.perf_counter()
        random.seed(config.seed)
        np.random.seed(config.seed)
        rng = np.random.default_rng(config.seed)

        active_handlers = dict(handlers or {})
        if "strategy_d_neural" not in active_handlers:
            active_handlers["strategy_d_neural"] = _default_neural_unavailable_handler

        logs: list[str] = [
            f"Starting benchmark {config.experiment_id} (seed={config.seed}, corpus={config.corpus_version})"
        ]
        counts: dict[str, dict[str, int]] = {}
        metrics: dict[str, Any] = {}

        for strategy in config.strategies:
            handler = active_handlers.get(strategy)
            if handler is None:
                logs.append(f"[{strategy}] skipped: no handler registered")
                summary = StrategySummary(
                    strategy=strategy,
                    available=False,
                    skip_reason="no_handler_registered",
                )
                counts[strategy] = {"total": 0, "approved": 0, "rejected": 0, "pending_review": 0}
                metrics[strategy] = summary.model_dump()
                continue

            total = 0
            approved = 0
            rejected = 0
            pending_review = 0
            scores: list[float] = []
            ac_passes = 0
            ph_passes = 0
            mcds: list[float] = []
            available = True
            skip_reason: Optional[str] = None

            for item in samples:
                artifact = handler(item, config.sample_rate, rng)
                if not artifact.available or artifact.audio_samples is None:
                    available = False
                    skip_reason = artifact.skip_reason or "strategy_unavailable"
                    logs.append(f"[{strategy}] unavailable: {skip_reason}")
                    break

                total += 1
                gate_dec = self.quality_gate.evaluate(
                    audio=np.asarray(artifact.audio_samples, dtype=np.float32),
                    sample_rate=artifact.sample_rate,
                    word=item.word,
                    ipa=item.ipa,
                    expected_phonemes=item.phonemes,
                    reference_audio=(
                        np.asarray(artifact.reference_samples, dtype=np.float32)
                        if artifact.reference_samples is not None
                        else None
                    ),
                    reference_sample_rate=artifact.reference_sample_rate,
                    reference_recording_id=item.source_recording_id,
                    in_navarro_corpus=item.in_navarro_corpus,
                )
                blind_rep = self.blind_auditor.audit_blind(
                    audio=np.asarray(artifact.audio_samples, dtype=np.float32),
                    sample_rate=artifact.sample_rate,
                    blind_metadata={
                        "sample_id": item.sample_id,
                        "word": item.word,
                        "ipa": item.ipa,
                        "phonemes": item.phonemes,
                        "source_recording_id": item.source_recording_id,
                    },
                    expected_phonemes=item.phonemes,
                    reference_audio=(
                        np.asarray(artifact.reference_samples, dtype=np.float32)
                        if artifact.reference_samples is not None
                        else None
                    ),
                    reference_sample_rate=artifact.reference_sample_rate,
                )
                final_status = reconcile_gate_and_audit(gate_dec, blind_rep)
                if final_status == "approved":
                    approved += 1
                elif final_status == "rejected":
                    rejected += 1
                else:
                    pending_review += 1

                scores.append(gate_dec.quality_score)
                if gate_dec.acoustic_result.passed:
                    ac_passes += 1
                if gate_dec.phonetic_result and gate_dec.phonetic_result.passed:
                    ph_passes += 1
                if gate_dec.reference_comparison is not None:
                    mcds.append(gate_dec.reference_comparison.mcd_db)

            counts[strategy] = {
                "total": total,
                "approved": approved,
                "rejected": rejected,
                "pending_review": pending_review,
            }
            summary = StrategySummary(
                strategy=strategy,
                available=available,
                skip_reason=skip_reason,
                total=total,
                approved=approved,
                rejected=rejected,
                pending_review=pending_review,
                mean_quality_score=round(float(np.mean(scores)), 2) if scores else 0.0,
                acoustic_pass_rate=round(ac_passes / float(max(1, total)), 4) if total else 0.0,
                phonetic_pass_rate=round(ph_passes / float(max(1, total)), 4) if total else 0.0,
                mean_mcd_db=round(float(np.mean(mcds)), 3) if mcds else None,
            )
            metrics[strategy] = summary.model_dump()
            logs.append(
                f"[{strategy}] total={total}, approved={approved}, pending={pending_review}, "
                f"rejected={rejected}, mean_score={summary.mean_quality_score}"
            )

        duration_sec = round(time.perf_counter() - t0, 4)
        record = ExperimentRecord(
            experiment_id=config.experiment_id,
            code_version=_get_git_code_version(),
            config=config.model_dump(),
            corpus_version=config.corpus_version,
            seed=config.seed,
            hardware=_collect_hardware_info(),
            duration_sec=duration_sec,
            counts=counts,
            metrics=metrics,
            logs=logs,
        )
        if persist:
            self.registry.save(record)
        return record

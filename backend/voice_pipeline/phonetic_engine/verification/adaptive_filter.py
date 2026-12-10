"""Adaptive Curriculum Filter & Best-of-K Reranker for Tupi Antigo speech synthesis."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping, Optional, Sequence, Union

import numpy as np
from pydantic import BaseModel, Field

DEFAULT_CURRICULUM_STATE_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "dataset" / "manifests" / "curriculum_state.json"
)

DEFAULT_MIN_PHONEME_ACC = 0.90
DEFAULT_MIN_SPEAKER_SIM = 0.44
DEFAULT_MIN_UTMOS = 3.50
TIER_PLATINUM_MIN_ACC = 0.98
TIER_GOLD_MIN_ACC = 0.95
TIER_SILVER_MIN_ACC = 0.90
MAX_PHONEME_ACC_CAP = 0.985
MAX_SPEAKER_SIM_CAP = 0.48
MAX_UTMOS_CAP = 3.65
DRIFT_DROP_THRESHOLD = 0.05

RARE_TUPI_MARKERS: tuple[str, ...] = (
    "/ɨ/",
    "/ʔ/",
    "/ɲ/",
    "/β/",
    "/ã/",
    "/ẽ/",
    "/ĩ/",
    "/õ/",
    "/ũ/",
    "/ɨ̃/",
)

CurriculumTier = Literal["gold", "platinum", "silver", "rejected"]


class CurriculumThresholds(BaseModel):
    """Monotonically tightening acceptance thresholds for the current curriculum run."""

    min_phoneme_acc: float = Field(default=DEFAULT_MIN_PHONEME_ACC, ge=0.0, le=1.0)
    min_speaker_sim: float = Field(default=DEFAULT_MIN_SPEAKER_SIM, ge=0.0, le=1.0)
    min_utmos: float = Field(default=DEFAULT_MIN_UTMOS, ge=0.0, le=5.0)


class CurriculumRunRecord(BaseModel):
    """Snapshot of metrics, drift flags, and resulting thresholds for one run."""

    run_index: int
    timestamp: str
    sample_count: int = 0
    p75_phoneme_acc: Optional[float] = None
    p75_speaker_sim: Optional[float] = None
    p75_utmos: Optional[float] = None
    thresholds_used: CurriculumThresholds
    thresholds_next: CurriculumThresholds
    marker_per: dict[str, float] = Field(default_factory=dict)
    drift_flags: list[str] = Field(default_factory=list)
    tier_counts: dict[str, int] = Field(default_factory=dict)


class CurriculumState(BaseModel):
    """Persisted state for AdaptiveCurriculumFilter."""

    run_index: int = 1
    thresholds: CurriculumThresholds = Field(default_factory=CurriculumThresholds)
    last_marker_per: dict[str, float] = Field(default_factory=dict)
    history: list[CurriculumRunRecord] = Field(default_factory=list)


def _get_field(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


class AdaptiveCurriculumFilter:
    """Curriculum-based quality filter with monotonic auto-tightening, drift detection, and Best-of-K."""

    def __init__(
        self,
        state_path: Optional[Union[str, Path]] = None,
        *,
        thresholds: Optional[CurriculumThresholds] = None,
    ) -> None:
        self.state_path = Path(state_path) if state_path is not None else DEFAULT_CURRICULUM_STATE_PATH
        if thresholds is not None:
            self.state = CurriculumState(thresholds=thresholds.model_copy())
        else:
            self.state = self._load_or_init_state()

    @property
    def run_index(self) -> int:
        return self.state.run_index

    @property
    def min_phoneme_acc(self) -> float:
        return self.state.thresholds.min_phoneme_acc

    @property
    def min_speaker_sim(self) -> float:
        return self.state.thresholds.min_speaker_sim

    @property
    def min_utmos(self) -> float:
        return self.state.thresholds.min_utmos

    def _load_or_init_state(self) -> CurriculumState:
        if self.state_path.is_file():
            try:
                raw = json.loads(self.state_path.read_text(encoding="utf-8"))
                return CurriculumState(**raw)
            except Exception:
                pass
        state = CurriculumState()
        self._write_state(state)
        return state

    def _write_state(self, state: CurriculumState) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(state.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def save(self) -> Path:
        """Persist current curriculum state to disk."""
        self._write_state(self.state)
        return self.state_path

    def detect_drift(
        self,
        marker_per: Mapping[str, float],
        max_drop: float = DRIFT_DROP_THRESHOLD,
    ) -> list[str]:
        """Return markers whose PER increased by > max_drop (>5% accuracy drop) vs previous run."""
        prev_map = self.state.last_marker_per
        if not prev_map or not marker_per:
            return []

        drifted: list[str] = []
        for marker, curr_per in marker_per.items():
            if marker not in prev_map:
                continue
            prev_per = float(prev_map[marker])
            if (float(curr_per) - prev_per) > max_drop:
                drifted.append(marker)
        return drifted

    def classify_tier(
        self,
        phoneme_acc: float,
        speaker_sim: Optional[float] = None,
        utmos: Optional[float] = None,
        *,
        acoustic_passed: bool = True,
        phonetic_passed: bool = True,
        drift_detected: bool = False,
        marker_per: Optional[Mapping[str, float]] = None,
    ) -> CurriculumTier:
        """Classify a sample into gold, platinum, silver, or rejected."""
        if not acoustic_passed or not phonetic_passed or drift_detected:
            return "rejected"
        if marker_per is not None and self.detect_drift(marker_per):
            return "rejected"
        if phoneme_acc < self.min_phoneme_acc:
            return "rejected"
        if speaker_sim is not None and speaker_sim < self.min_speaker_sim:
            return "rejected"
        if utmos is not None and utmos < self.min_utmos:
            return "rejected"

        if phoneme_acc >= TIER_PLATINUM_MIN_ACC:
            return "platinum"
        if phoneme_acc >= TIER_GOLD_MIN_ACC:
            return "gold"
        if phoneme_acc >= TIER_SILVER_MIN_ACC:
            return "silver"
        return "rejected"

    @staticmethod
    def compute_composite_score(
        phoneme_acc: float,
        speaker_sim: float,
        utmos: float,
    ) -> float:
        """Compute Best-of-K composite score: 0.55*phoneme_acc + 0.25*speaker_sim + 0.20*min(1, utmos/5)."""
        utmos_norm = min(1.0, max(0.0, float(utmos) / 5.0))
        score = (
            0.55 * float(phoneme_acc)
            + 0.25 * float(speaker_sim)
            + 0.20 * utmos_norm
        )
        return round(score, 6)

    def select_best_of_k(
        self,
        candidates: Sequence[Any],
        k: int = 5,
    ) -> Any:
        """Rerank up to K candidates by composite score and return the highest-scoring candidate."""
        pool = list(candidates[:k]) if k > 0 else list(candidates)
        if not pool:
            raise ValueError("candidates must not be empty")

        best_item = pool[0]
        best_score = -1.0
        for cand in pool:
            p_acc = float(_get_field(cand, "phoneme_acc", 0.0) or 0.0)
            s_sim = float(_get_field(cand, "speaker_sim", 0.0) or 0.0)
            utmos = float(_get_field(cand, "utmos", 0.0) or 0.0)
            score = self.compute_composite_score(p_acc, s_sim, utmos)
            if score > best_score:
                best_score = score
                best_item = cand
        return best_item

    def record_run(
        self,
        samples: Iterable[Any],
        marker_per: Optional[Mapping[str, float]] = None,
    ) -> CurriculumRunRecord:
        """Evaluate a run, detect rare-phoneme drift, tighten thresholds monotonically, and persist."""
        sample_list = list(samples)
        thresholds_used = self.state.thresholds.model_copy()

        marker_per_clean = {str(k): round(float(v), 6) for k, v in (marker_per or {}).items()}
        drift_flags = self.detect_drift(marker_per_clean)
        drift_detected = len(drift_flags) > 0

        phoneme_accs: list[float] = []
        speaker_sims: list[float] = []
        utmos_vals: list[float] = []
        tier_counts: dict[str, int] = {"gold": 0, "platinum": 0, "silver": 0, "rejected": 0}

        for item in sample_list:
            p_acc = float(_get_field(item, "phoneme_acc", 0.0) or 0.0)
            s_sim_raw = _get_field(item, "speaker_sim", None)
            utmos_raw = _get_field(item, "utmos", None)
            acoustic_ok = bool(_get_field(item, "acoustic_passed", True))
            phonetic_ok = bool(_get_field(item, "phonetic_passed", True))

            phoneme_accs.append(p_acc)
            if s_sim_raw is not None:
                speaker_sims.append(float(s_sim_raw))
            if utmos_raw is not None:
                utmos_vals.append(float(utmos_raw))

            tier = self.classify_tier(
                phoneme_acc=p_acc,
                speaker_sim=float(s_sim_raw) if s_sim_raw is not None else None,
                utmos=float(utmos_raw) if utmos_raw is not None else None,
                acoustic_passed=acoustic_ok,
                phonetic_passed=phonetic_ok,
                drift_detected=drift_detected,
            )
            tier_counts[tier] += 1

        p75_phoneme = round(float(np.percentile(phoneme_accs, 75)), 6) if phoneme_accs else None
        p75_speaker = round(float(np.percentile(speaker_sims, 75)), 6) if speaker_sims else None
        p75_utmos = round(float(np.percentile(utmos_vals, 75)), 6) if utmos_vals else None

        next_phoneme = (
            min(MAX_PHONEME_ACC_CAP, max(thresholds_used.min_phoneme_acc, p75_phoneme))
            if p75_phoneme is not None
            else thresholds_used.min_phoneme_acc
        )
        next_speaker = (
            min(MAX_SPEAKER_SIM_CAP, max(thresholds_used.min_speaker_sim, p75_speaker))
            if p75_speaker is not None
            else thresholds_used.min_speaker_sim
        )
        next_utmos = (
            min(MAX_UTMOS_CAP, max(thresholds_used.min_utmos, p75_utmos))
            if p75_utmos is not None
            else thresholds_used.min_utmos
        )

        thresholds_next = CurriculumThresholds(
            min_phoneme_acc=round(next_phoneme, 6),
            min_speaker_sim=round(next_speaker, 6),
            min_utmos=round(next_utmos, 6),
        )

        record = CurriculumRunRecord(
            run_index=self.state.run_index,
            timestamp=datetime.now(timezone.utc).isoformat(),
            sample_count=len(sample_list),
            p75_phoneme_acc=p75_phoneme,
            p75_speaker_sim=p75_speaker,
            p75_utmos=p75_utmos,
            thresholds_used=thresholds_used,
            thresholds_next=thresholds_next,
            marker_per=marker_per_clean,
            drift_flags=drift_flags,
            tier_counts=tier_counts,
        )

        self.state.history.append(record)
        self.state.thresholds = thresholds_next
        if marker_per_clean:
            self.state.last_marker_per = marker_per_clean
        self.state.run_index += 1
        self.save()
        return record

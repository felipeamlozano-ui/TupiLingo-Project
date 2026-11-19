"""Batch circuit breaker guarding against sustained Bunker gate rejections."""

from __future__ import annotations

from typing import Any, Optional


class CircuitBreakerOpenError(RuntimeError):
    """Raised when Bunker rejection rate exceeds the configured threshold."""

    def __init__(
        self,
        *,
        failure_rate: float,
        total: int,
        rejected: int,
        gate_counts: dict[str, int],
        threshold: float = 0.20,
        message: Optional[str] = None,
    ) -> None:
        self.failure_rate = failure_rate
        self.total = total
        self.rejected = rejected
        self.gate_counts = dict(gate_counts)
        self.threshold = threshold
        detail = message or (
            f"Bunker circuit breaker OPEN: failure_rate={failure_rate:.2%} "
            f"({rejected}/{total}) exceeded threshold {threshold:.2%}. "
            f"Gate breakdown: {self.gate_counts}"
        )
        super().__init__(detail)


class BunkerCircuitBreaker:
    """Tracks Stage 2 Bunker approvals vs rejections and trips if rejection rate > threshold."""

    def __init__(
        self,
        failure_threshold: float = 0.20,
        min_batch_size: int = 5,
    ) -> None:
        if not (0.0 <= failure_threshold <= 1.0):
            raise ValueError("failure_threshold must be within [0.0, 1.0].")
        if min_batch_size < 1:
            raise ValueError("min_batch_size must be >= 1.")
        self.failure_threshold = float(failure_threshold)
        self.min_batch_size = int(min_batch_size)
        self.approved: int = 0
        self.rejected: int = 0
        self.gate_counts: dict[str, int] = {}
        self.is_open: bool = False

    @property
    def total(self) -> int:
        return self.approved + self.rejected

    @property
    def failure_rate(self) -> float:
        return (self.rejected / self.total) if self.total > 0 else 0.0

    def _check_and_trip(self) -> None:
        total = self.total
        if total >= self.min_batch_size:
            rate = self.rejected / total
            if rate > self.failure_threshold:
                self.is_open = True
                raise CircuitBreakerOpenError(
                    failure_rate=rate,
                    total=total,
                    rejected=self.rejected,
                    gate_counts=self.gate_counts,
                    threshold=self.failure_threshold,
                )

    def record_success(self) -> None:
        """Record a 5-gate approved utterance and verify batch failure rate remains within budget."""
        self.approved += 1
        self._check_and_trip()

    def record_failure(self, failed_gate: str) -> None:
        """Record a Bunker rejection for a gate and trip if failure rate exceeds threshold."""
        gate = failed_gate or "UNKNOWN"
        self.rejected += 1
        self.gate_counts[gate] = self.gate_counts.get(gate, 0) + 1
        self._check_and_trip()

    def reset(self) -> None:
        """Reset all circuit breaker counters and close the circuit."""
        self.approved = 0
        self.rejected = 0
        self.gate_counts.clear()
        self.is_open = False

    def summary(self) -> dict[str, Any]:
        """Return a snapshot of current circuit breaker metrics."""
        return {
            "approved": self.approved,
            "rejected": self.rejected,
            "total": self.total,
            "failure_rate": self.failure_rate,
            "failure_threshold": self.failure_threshold,
            "min_batch_size": self.min_batch_size,
            "is_open": self.is_open,
            "gate_counts": dict(self.gate_counts),
        }

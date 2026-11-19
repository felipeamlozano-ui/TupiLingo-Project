"""Singleton VRAM pool, resident Node 2 neural registry, and CUDA telemetry for RTX 5060."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import threading
from typing import Any, Optional

from voice_pipeline.config import settings

_NEURAL_MODES = frozenset({"REMOTE_GPU", "NEURAL_LOCAL", "REAL"})


class RTX5060ModelPool:
    """Singleton managing resident GPU models, stage locks, and real CUDA telemetry on RTX 5060."""

    _instance: Optional[RTX5060ModelPool] = None
    _creation_lock = threading.Lock()

    def __new__(cls) -> RTX5060ModelPool:
        if cls._instance is None:
            with cls._creation_lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._bootstrapped = False
        return cls._instance

    def __init__(self) -> None:
        if getattr(self, "_bootstrapped", False):
            return
        self._init_lock = threading.Lock()
        self.execution_mode: str = settings.execution_mode
        self.vram_total_mb: float = float(settings.vram_total_mb)
        self.vram_safety_floor_mb: float = float(settings.vram_safety_floor_mb)
        self.vram_budget_mb: float = self.vram_total_mb - self.vram_safety_floor_mb
        self.temp_throttle_celsius: float = float(settings.temp_throttle_celsius)

        self.stage1_lock = asyncio.Lock()
        self.stage2_lock = asyncio.Lock()
        self.bunker_lock = asyncio.Lock()

        self.models_initialized: bool = False
        self.init_count: int = 0
        self.reload_count: int = 0

        # Lazy singleton handles populated on Node 2 GPU during lifespan warmup or first neural call.
        self.stage1_engine: Any = None
        self.stage2_enhancer: Any = None
        self.gate2_xlsr: Any = None
        self.gate3_dnsmos: Any = None
        self.gate4_ecapa: Any = None
        self.gate5_silero: Any = None

        self._model_slots: dict[str, dict[str, Any]] = {
            "stage1_engine": {
                "model": "mms-tts-grn / kokoro-82m / seed-vc",
                "precision": "FP32/FP16",
                "vram_mb": 1150.0,
                "loaded": False,
            },
            "stage2_enhancer": {
                "model": "studio-lufs-flac-packager",
                "precision": "CPU/DSP",
                "vram_mb": 0.0,
                "loaded": False,
            },
            "gate2_xlsr": {
                "model": settings.model_xlsr_ipa,
                "precision": "FP32",
                "vram_mb": 1220.0,
                "loaded": False,
            },
            "gate3_dnsmos": {
                "model": settings.model_dnsmos_repo,
                "precision": "ONNX",
                "vram_mb": 120.0,
                "loaded": False,
            },
            "gate4_ecapa": {
                "model": settings.model_ecapa_speaker,
                "precision": "FP32",
                "vram_mb": 280.0,
                "loaded": False,
            },
            "gate5_silero": {
                "model": "silero-vad-onnx",
                "precision": "ONNX",
                "vram_mb": 40.0,
                "loaded": False,
            },
        }
        self._bootstrapped = True

    def _refresh_closed_loop_locks(self) -> None:
        """Replace any asyncio.Lock bound to a previously closed event loop."""
        for attr in ("stage1_lock", "stage2_lock", "bunker_lock"):
            lock = getattr(self, attr)
            bound_loop = getattr(lock, "_loop", None)
            if bound_loop is not None and bound_loop.is_closed():
                setattr(self, attr, asyncio.Lock())

    def get_engine_registry(self) -> Any:
        """Lazily create and return the shared Node2EngineRegistry singleton."""
        with self._init_lock:
            if self.stage1_engine is None:
                from voice_pipeline.data_plane.node2_engines import Node2EngineRegistry

                self.stage1_engine = Node2EngineRegistry()
            return self.stage1_engine

    def ensure_initialized(self, mode: Optional[str] = None) -> None:
        """Initialize pool metadata and locks once without importing GPU packages on Node 1."""
        target_mode = mode or settings.execution_mode
        with self._init_lock:
            self._refresh_closed_loop_locks()
            if self.models_initialized and self.execution_mode == target_mode:
                return
            self.execution_mode = target_mode
            if not self.models_initialized:
                self.models_initialized = True
                self.init_count += 1
            if target_mode not in _NEURAL_MODES:
                for slot in self._model_slots.values():
                    slot["loaded"] = True

    def warmup_neural_models(
        self,
        *,
        bunker_runner: Any = None,
        engines: Optional[list[str]] = None,
    ) -> dict[str, bool]:
        """Load resident neural TTS & 5-Gate Bunker weights once on Node 2 RTX 5060."""
        self.ensure_initialized(mode=self.execution_mode)
        if self.execution_mode not in _NEURAL_MODES:
            return {k: True for k in self._model_slots}

        registry = self.get_engine_registry()
        target_engines = engines or [settings.synthesis_engine]
        registry.preload_available(target_engines)
        self._model_slots["stage1_engine"]["loaded"] = True
        self._model_slots["stage2_enhancer"]["loaded"] = True

        if bunker_runner is not None:
            self.gate2_xlsr = bunker_runner.gate2
            self.gate3_dnsmos = bunker_runner.gate3
            self.gate4_ecapa = bunker_runner.gate4
            self.gate5_silero = bunker_runner.gate5
            bunker_runner.warmup(engine_registry=registry)
            self._model_slots["gate2_xlsr"]["loaded"] = True
            self._model_slots["gate3_dnsmos"]["loaded"] = True
            self._model_slots["gate4_ecapa"]["loaded"] = True
            self._model_slots["gate5_silero"]["loaded"] = True

        return {k: bool(v["loaded"]) for k, v in self._model_slots.items()}

    def mark_slot_loaded(self, slot_name: str, loaded: bool = True) -> None:
        if slot_name in self._model_slots:
            self._model_slots[slot_name]["loaded"] = loaded

    def get_lock(self, stage: str) -> asyncio.Lock:
        """Return the per-stage asyncio.Lock (`stage1`, `stage2`, or `bunker`)."""
        mapping = {
            "stage1": self.stage1_lock,
            "stage2": self.stage2_lock,
            "bunker": self.bunker_lock,
        }
        if stage not in mapping:
            raise ValueError(f"Unknown pipeline stage lock: {stage!r}")
        return mapping[stage]

    def can_allocate(self, requested_mb: float) -> bool:
        """Verify an allocation stays within the 6,951 MiB budget (1,200 MiB floor)."""
        telemetry = self.get_telemetry()
        return (telemetry["vram_used_mb"] + requested_mb) <= self.vram_budget_mb

    def is_thermal_throttled(self) -> bool:
        """Return True if GPU temperature meets or exceeds the 82.0°C throttle limit."""
        return bool(self.get_telemetry()["thermal_throttled"])

    def _query_nvidia_smi(self) -> Optional[dict[str, float]]:
        nvidia_smi = shutil.which("nvidia-smi")
        if not nvidia_smi:
            return None
        try:
            proc = subprocess.run(
                [
                    nvidia_smi,
                    "--query-gpu=memory.used,memory.total,temperature.gpu,utilization.gpu",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return None
            first_line = proc.stdout.strip().splitlines()[0]
            parts = [float(item.strip()) for item in first_line.split(",")]
            if len(parts) < 4:
                return None
            return {
                "vram_used_mb": parts[0],
                "vram_total_mb": parts[1],
                "temperature_c": parts[2],
                "gpu_utilization_pct": parts[3],
            }
        except Exception:
            return None

    @staticmethod
    def _query_torch_cuda() -> Optional[dict[str, Any]]:
        try:
            import torch  # type: ignore[import-not-found]

            if not torch.cuda.is_available():
                return None
            free_bytes, total_bytes = torch.cuda.mem_get_info(0)
            used_mb = (total_bytes - free_bytes) / (1024.0 * 1024.0)
            total_mb = total_bytes / (1024.0 * 1024.0)
            alloc_mb = torch.cuda.memory_allocated(0) / (1024.0 * 1024.0)
            reserved_mb = torch.cuda.memory_reserved(0) / (1024.0 * 1024.0)
            return {
                "device_name": str(torch.cuda.get_device_name(0)),
                "vram_used_mb": round(used_mb, 2),
                "vram_total_mb": round(total_mb, 2),
                "torch_allocated_mb": round(alloc_mb, 2),
                "torch_reserved_mb": round(reserved_mb, 2),
            }
        except Exception:
            return None

    def get_telemetry(self) -> dict[str, Any]:
        """Return GPU VRAM and thermal telemetry for neural RTX 5060 or TEST_MOCK mode."""
        resident_mb = sum(
            float(slot["vram_mb"])
            for slot in self._model_slots.values()
            if slot["loaded"]
        )

        if self.execution_mode in _NEURAL_MODES:
            cuda_info = self._query_torch_cuda()
            smi = self._query_nvidia_smi()
            if cuda_info is not None or smi is not None:
                total_mb = (cuda_info or smi or {}).get("vram_total_mb", self.vram_total_mb)
                used_mb = (cuda_info or smi or {}).get("vram_used_mb", resident_mb)
                temp_c = (smi or {}).get("temperature_c", 60.0)
                util_pct = (smi or {}).get("gpu_utilization_pct", 0.0)
                budget_mb = max(0.0, float(total_mb) - self.vram_safety_floor_mb)
                return {
                    "device": (cuda_info or {}).get("device_name", "NVIDIA GeForce RTX 5060"),
                    "architecture": "Blackwell (sm_120)",
                    "precision": "FP32/FP16/ONNX",
                    "execution_mode": self.execution_mode,
                    "simulated": False,
                    "vram_total_mb": round(float(total_mb), 2),
                    "vram_safety_floor_mb": self.vram_safety_floor_mb,
                    "vram_budget_mb": round(budget_mb, 2),
                    "vram_used_mb": round(float(used_mb), 2),
                    "vram_free_mb": round(max(0.0, float(total_mb) - float(used_mb)), 2),
                    "torch_allocated_mb": (cuda_info or {}).get("torch_allocated_mb", 0.0),
                    "torch_reserved_mb": (cuda_info or {}).get("torch_reserved_mb", 0.0),
                    "gpu_utilization_pct": util_pct,
                    "temperature_c": temp_c,
                    "temp_throttle_celsius": self.temp_throttle_celsius,
                    "thermal_throttled": temp_c >= self.temp_throttle_celsius,
                    "models_initialized": self.models_initialized,
                    "init_count": self.init_count,
                    "reload_count": self.reload_count,
                    "models": {k: dict(v) for k, v in self._model_slots.items()},
                }

        used_mb = round(resident_mb, 2)
        return {
            "device": f"NVIDIA GeForce RTX 5060 ({self.execution_mode})",
            "architecture": "Blackwell (sm_120)",
            "precision": "FP32/FP16/ONNX",
            "execution_mode": self.execution_mode,
            "simulated": True,
            "vram_total_mb": self.vram_total_mb,
            "vram_safety_floor_mb": self.vram_safety_floor_mb,
            "vram_budget_mb": self.vram_budget_mb,
            "vram_used_mb": used_mb,
            "vram_free_mb": round(max(0.0, self.vram_total_mb - used_mb), 2),
            "torch_allocated_mb": 0.0,
            "torch_reserved_mb": 0.0,
            "temperature_c": 58.0,
            "temp_throttle_celsius": self.temp_throttle_celsius,
            "thermal_throttled": False,
            "models_initialized": self.models_initialized,
            "init_count": self.init_count,
            "reload_count": self.reload_count,
            "models": {k: dict(v) for k, v in self._model_slots.items()},
        }

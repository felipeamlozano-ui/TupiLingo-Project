"""Kokoro-82M PyTorch CUDA direct-IPA neural TTS engine for Node 2."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np
import torch

from voice_pipeline.config import settings
from voice_pipeline.control_plane.g2p.fst_compiler import TupiG2PCompiler
from voice_pipeline.data_plane.node2_engines.base import (
    EngineSynthesisResult,
    clean_studio_waveform,
    load_speaker_manifest,
    resample_mono_float32,
    resolve_device,
    resolve_weights_subdir,
)
from voice_pipeline.schemas import TupiVariant

_KOKORO_SAMPLE_RATE = 24000


class KokoroIPAEngine:
    """Synthesizes 24 kHz speech from NFD Tupi IPA phoneme strings using Kokoro-82M."""

    engine_name = "kokoro_ipa"

    def __init__(
        self,
        weights_dir: Optional[Path] = None,
        device: Optional[str] = None,
        default_speed: float = 0.92,
    ) -> None:
        self._explicit_weights_dir = weights_dir
        self._device = resolve_device(device)
        self.default_speed = float(default_speed)
        self._lock = threading.Lock()
        self._kmodel: Any = None
        self._kpipeline: Any = None
        self._voice_cache: dict[str, Any] = {}
        self._speaker_manifest: dict[str, dict[str, Any]] = {}
        self._g2p = TupiG2PCompiler()

    @property
    def is_loaded(self) -> bool:
        return self._kpipeline is not None

    def load(self) -> None:
        """Load Kokoro-82M checkpoint and PT-BR voice embeddings once into GPU/CPU memory."""
        if self._kpipeline is not None:
            return
        with self._lock:
            if self._kpipeline is not None:
                return
            import kokoro

            local_dir = resolve_weights_subdir("kokoro-82m", self._explicit_weights_dir)
            repo_id = settings.model_kokoro_repo
            pipe_device = "cuda" if self._device.startswith("cuda") else "cpu"

            if local_dir is not None and (local_dir / "kokoro-v1_0.pth").exists():
                self._kmodel = kokoro.KModel(
                    repo_id=repo_id,
                    config=str(local_dir / "config.json"),
                    model=str(local_dir / "kokoro-v1_0.pth"),
                ).to(self._device).eval()
                self._kpipeline = kokoro.KPipeline(
                    lang_code="p",
                    repo_id=repo_id,
                    model=self._kmodel,
                    device=pipe_device,
                )
            else:
                self._kpipeline = kokoro.KPipeline(
                    lang_code="p",
                    repo_id=repo_id,
                    device=pipe_device,
                )
                self._kmodel = getattr(self._kpipeline, "model", None)

            self._speaker_manifest = load_speaker_manifest()

    def _resolve_voice_name(self, speaker_id: str) -> str:
        if speaker_id in self._speaker_manifest:
            pair = self._speaker_manifest[speaker_id].get("kokoro_voice_pair")
            if pair:
                return str(pair)
        lowered = speaker_id.lower()
        if lowered in ("pf_dora", "pm_alex", "pm_santa"):
            return lowered
        if "_m_" in lowered or lowered.startswith(("m_", "male")):
            return "pm_alex"
        return "pf_dora"

    def _get_voice_ref(self, voice_name: str) -> str:
        if voice_name in self._voice_cache:
            return str(self._voice_cache[voice_name])
        local_dir = resolve_weights_subdir("kokoro-82m", self._explicit_weights_dir)
        if local_dir is not None:
            pt_path = local_dir / "voices" / f"{voice_name}.pt"
            if pt_path.exists():
                self._voice_cache[voice_name] = str(pt_path)
                return str(pt_path)
        self._voice_cache[voice_name] = voice_name
        return voice_name

    def synthesize(
        self,
        kokoro_ipa_text: str = "",
        *,
        ipa_phonemes: str = "",
        raw_text: str = "",
        speaker_id: str = "spk_f_01",
        variant: TupiVariant = "TUPI_CLASSICO",
        speed: Optional[float] = None,
        target_sample_rate: int = 24000,
    ) -> EngineSynthesisResult:
        """Synthesize clean normalized audio directly from Kokoro NFD IPA tokens."""
        self.load()
        t0 = time.perf_counter()

        phoneme_seq = (kokoro_ipa_text or "").strip()
        if not phoneme_seq:
            source_ipa = (ipa_phonemes or "").strip() or self._g2p.grapheme_to_ipa(raw_text, variant)
            phoneme_seq = self._g2p.to_kokoro_ipa(source_ipa, variant)
        if not phoneme_seq:
            raise ValueError("KokoroIPAEngine requires non-empty kokoro_ipa_text, ipa_phonemes, or raw_text.")

        voice_name = self._resolve_voice_name(speaker_id)
        voice_ref = self._get_voice_ref(voice_name)
        eff_speed = float(speed if speed is not None else self.default_speed)

        chunks: list[np.ndarray] = []
        with self._lock:
            for res in self._kpipeline.generate_from_tokens(
                tokens=phoneme_seq,
                voice=voice_ref,
                speed=eff_speed,
            ):
                if res.output is not None and res.output.audio is not None:
                    chunks.append(res.output.audio.detach().cpu().numpy().astype(np.float32))

        if not chunks:
            raise RuntimeError(f"KokoroIPAEngine produced no audio frames for tokens={phoneme_seq!r}")

        raw_audio = np.concatenate(chunks)
        if int(target_sample_rate) != _KOKORO_SAMPLE_RATE:
            raw_audio = resample_mono_float32(raw_audio, _KOKORO_SAMPLE_RATE, int(target_sample_rate))

        cleaned = clean_studio_waveform(
            raw_audio,
            int(target_sample_rate),
            pad_ms=int(settings.studio_pad_ms),
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return EngineSynthesisResult(
            audio=cleaned,
            sample_rate=int(target_sample_rate),
            engine_used=self.engine_name,
            voice_id=voice_name,
            latency_ms=latency_ms,
            metadata={
                "kokoro_ipa_text": phoneme_seq,
                "speaker_id": speaker_id,
                "device": self._device,
            },
        )

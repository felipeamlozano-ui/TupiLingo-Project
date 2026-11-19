"""Registry and unified synthesis dispatcher for Node 2 neural TTS engines."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Optional, Sequence

from voice_pipeline.config import settings
from voice_pipeline.control_plane.g2p.fst_compiler import TupiG2PCompiler
from voice_pipeline.data_plane.node2_engines.base import (
    EngineSynthesisResult,
    load_speaker_manifest,
    resolve_device,
)
from voice_pipeline.data_plane.node2_engines.kokoro_engine import KokoroIPAEngine
from voice_pipeline.data_plane.node2_engines.mms_guarani_engine import MMSGuaraniEngine
from voice_pipeline.data_plane.node2_engines.seedvc_engine import SeedVCEngine
from voice_pipeline.schemas import TupiVariant

# Google Colab Tesla T4 default: mms_grn_direct phonology (speaking_rate ~0.80) + pitch-aligned
# Seed-VC 35-step diffusion + BigVGAN + GlottalFormantSculptor for natural Latin-American human timbre.
DEFAULT_AUTO_ENGINE = "mms_grn_seedvc"

SUPPORTED_ENGINES: tuple[str, ...] = (
    "kokoro_ipa",
    "mms_grn_direct",
    "mms_grn_seedvc",
)


class Node2EngineRegistry:
    """Lazy-loading thread-safe registry for Node 2 neural synthesis engines."""

    def __init__(
        self,
        weights_dir: Optional[Path] = None,
        reference_speakers_dir: Optional[Path] = None,
        device: Optional[str] = None,
    ) -> None:
        self._weights_dir = weights_dir
        self._reference_speakers_dir = reference_speakers_dir
        self._device = resolve_device(device)
        self._lock = threading.Lock()
        self._g2p = TupiG2PCompiler()

        self.kokoro = KokoroIPAEngine(weights_dir=weights_dir, device=self._device)
        self.mms_guarani = MMSGuaraniEngine(weights_dir=weights_dir, device=self._device)
        self.seedvc = SeedVCEngine(
            weights_dir=weights_dir,
            reference_speakers_dir=reference_speakers_dir,
            device=self._device,
        )

    @staticmethod
    def resolve_engine_name(requested: Optional[str] = None) -> str:
        """Resolve `'auto'` or configured default to a concrete engine identifier."""
        choice = (requested or settings.synthesis_engine or "auto").strip().lower()
        if choice in ("", "auto"):
            return DEFAULT_AUTO_ENGINE
        if choice not in SUPPORTED_ENGINES:
            raise ValueError(
                f"Unsupported Node 2 synthesis engine {choice!r}. Expected one of {SUPPORTED_ENGINES} or 'auto'."
            )
        return choice

    def load_engine(self, engine: str = "auto") -> str:
        """Load the requested engine (and MMS dependency for Seed-VC) once onto GPU/CPU."""
        resolved = self.resolve_engine_name(engine)
        with self._lock:
            if resolved == "kokoro_ipa":
                self.kokoro.load()
            elif resolved == "mms_grn_direct":
                self.mms_guarani.load()
            elif resolved == "mms_grn_seedvc":
                self.mms_guarani.load()
                self.seedvc.load()
        return resolved

    def preload_available(self, engines: Optional[Sequence[str]] = None) -> dict[str, bool]:
        """Attempt to load requested engines, returning load status without hiding explicit failures."""
        targets = list(engines) if engines is not None else [DEFAULT_AUTO_ENGINE]
        status: dict[str, bool] = {}
        for eng in targets:
            resolved = self.resolve_engine_name(eng)
            self.load_engine(resolved)
            status[resolved] = True
        return status

    def synthesize(
        self,
        engine: str = "auto",
        *,
        raw_text: str = "",
        ipa_phonemes: str = "",
        ipa_expected: str = "",
        guarani_bridge_text: str = "",
        kokoro_ipa_text: str = "",
        speaker_id: str = "spk_f_01",
        variant: TupiVariant = "TUPI_CLASSICO",
        target_sample_rate: Optional[int] = None,
    ) -> EngineSynthesisResult:
        """Synthesize normalized 24 kHz mono float32 speech using the chosen Node 2 engine."""
        resolved = self.resolve_engine_name(engine)
        sr = int(target_sample_rate or settings.target_sample_rate)
        effective_ipa = ipa_expected or ipa_phonemes

        if resolved == "kokoro_ipa":
            kok_seq = (kokoro_ipa_text or "").strip()
            if not kok_seq:
                src_ipa = (ipa_phonemes or "").strip() or self._g2p.grapheme_to_ipa(raw_text, variant)
                kok_seq = self._g2p.to_kokoro_ipa(src_ipa, variant)
            return self.kokoro.synthesize(
                kokoro_ipa_text=kok_seq,
                ipa_phonemes=ipa_phonemes,
                raw_text=raw_text,
                speaker_id=speaker_id,
                variant=variant,
                target_sample_rate=sr,
            )

        bridge = (guarani_bridge_text or "").strip()
        if not bridge:
            src = (raw_text or "").strip() or (ipa_phonemes or "").strip()
            bridge = self._g2p.to_guarani_bridge(src, variant)

        if resolved == "mms_grn_direct":
            return self.mms_guarani.synthesize(
                guarani_bridge_text=bridge,
                raw_text=raw_text,
                ipa_phonemes=ipa_phonemes,
                ipa_expected=effective_ipa,
                speaker_id=speaker_id,
                variant=variant,
                target_sample_rate=sr,
            )

        # resolved == "mms_grn_seedvc"
        rate = self.mms_guarani._resolve_speaking_rate(speaker_id)
        wav16, mms_ms, used_bridge, unk_count = self.mms_guarani.synthesize_raw_16k(
            guarani_bridge_text=bridge,
            raw_text=raw_text,
            ipa_phonemes=ipa_phonemes,
            variant=variant,
            speaking_rate=rate,
        )
        vc_res = self.seedvc.convert(
            wav16,
            16000,
            speaker_id=speaker_id,
            target_sample_rate=sr,
            ipa_expected=effective_ipa,
        )
        merged_meta = {
            **vc_res.metadata,
            "guarani_bridge_text": used_bridge,
            "unk_token_count": unk_count,
            "mms_latency_ms": mms_ms,
        }
        return EngineSynthesisResult(
            audio=vc_res.audio,
            sample_rate=vc_res.sample_rate,
            engine_used="mms_grn_seedvc",
            voice_id=vc_res.voice_id,
            latency_ms=round(mms_ms + vc_res.latency_ms, 2),
            metadata=merged_meta,
        )

    def get_status(self) -> dict[str, Any]:
        """Return loaded engine flags, default auto winner, and available reference speakers."""
        manifest = load_speaker_manifest(self._reference_speakers_dir)
        return {
            "device": self._device,
            "default_auto_engine": DEFAULT_AUTO_ENGINE,
            "supported_engines": list(SUPPORTED_ENGINES),
            "loaded": {
                "kokoro_ipa": self.kokoro.is_loaded,
                "mms_grn_direct": self.mms_guarani.is_loaded,
                "mms_grn_seedvc": self.seedvc.is_loaded,
            },
            "reference_speakers": sorted(manifest.keys()),
        }

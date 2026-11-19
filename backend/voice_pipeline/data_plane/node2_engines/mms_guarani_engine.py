"""Meta MMS-TTS Guaraní (`facebook/mms-tts-grn`) VITS neural synthesis engine for Node 2."""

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
    sculpt_tupi_landmarks,
)
from voice_pipeline.schemas import TupiVariant

_MMS_NATIVE_SAMPLE_RATE = 16000


class MMSGuaraniEngine:
    """Synthesizes Tupi utterances via phonological Guaraní bridge using `facebook/mms-tts-grn`."""

    engine_name = "mms_grn_direct"

    def __init__(
        self,
        weights_dir: Optional[Path] = None,
        device: Optional[str] = None,
    ) -> None:
        self._explicit_weights_dir = weights_dir
        self._device = resolve_device(device)
        self._lock = threading.Lock()
        self._tokenizer: Any = None
        self._model: Any = None
        self._checkpoint_loaded: bool = False
        self._checkpoint_path: Optional[str] = None
        self._g2p = TupiG2PCompiler()

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        """Load `facebook/mms-tts-grn` VitsModel & tokenizer once into GPU/CPU memory."""
        if self._model is not None:
            return
        with self._lock:
            if self._model is not None:
                return
            from transformers import AutoTokenizer, VitsModel

            local_dir = resolve_weights_subdir("mms-tts-grn", self._explicit_weights_dir)
            model_source = str(local_dir) if local_dir is not None else settings.model_mms_guarani
            self._tokenizer = AutoTokenizer.from_pretrained(model_source)
            self._model = VitsModel.from_pretrained(model_source).to(self._device).eval()

    def load_checkpoint(self, checkpoint_path: Path) -> bool:
        """Load a fine-tuned VITS checkpoint (`state_dict` or root dict) into the resident model."""
        ckpt_path = Path(checkpoint_path)
        if not ckpt_path.is_file():
            return False
        self.load()
        with self._lock:
            ckpt = torch.load(ckpt_path, map_location=self._device, weights_only=False)
            state_dict = ckpt["state_dict"] if isinstance(ckpt, dict) and "state_dict" in ckpt else ckpt
            if not isinstance(state_dict, dict):
                return False
            self._model.load_state_dict(state_dict, strict=False)
            self._model.eval()
            self._checkpoint_loaded = True
            self._checkpoint_path = str(ckpt_path)
            return True

    @staticmethod
    def _resolve_speaking_rate(speaker_id: str) -> float:
        """Return a natural, unhurried Latin-American/Tupi speaking_rate (~0.83-0.88)."""
        manifest = load_speaker_manifest()
        entry = manifest.get(speaker_id)
        if not isinstance(entry, dict):
            return 0.85
        f0 = entry.get("f0_median_hz") or entry.get("expected_f0_hz") or entry.get("f0_hz")
        if isinstance(f0, (int, float)) and f0 > 0:
            rate = 0.85 + (float(f0) - 165.0) * 0.00025
            return float(np.clip(rate, 0.82, 0.88))
        gender = str(entry.get("gender", "")).strip().lower()
        if gender in ("f", "female"):
            return 0.86
        if gender in ("m", "male"):
            return 0.84
        return 0.85

    def synthesize_raw_16k(
        self,
        guarani_bridge_text: str = "",
        *,
        raw_text: str = "",
        ipa_phonemes: str = "",
        variant: TupiVariant = "TUPI_CLASSICO",
        speaking_rate: Optional[float] = None,
    ) -> tuple[np.ndarray, float, str, int]:
        """Generate unpadded 16 kHz float32 VITS waveform plus latency and `<unk>` count."""
        self.load()
        t0 = time.perf_counter()

        bridge = (guarani_bridge_text or "").strip()
        if not bridge:
            source = (raw_text or "").strip() or (ipa_phonemes or "").strip()
            bridge = self._g2p.to_guarani_bridge(source, variant)
        if not bridge:
            raise ValueError("MMSGuaraniEngine requires non-empty guarani_bridge_text, raw_text, or ipa_phonemes.")

        inputs = self._tokenizer(bridge, return_tensors="pt")
        unk_id = self._tokenizer.unk_token_id
        unk_count = int((inputs["input_ids"] == unk_id).sum().item()) if unk_id is not None else 0
        inputs = {k: v.to(self._device) for k, v in inputs.items()}

        with self._lock, torch.no_grad():
            fwd_kwargs: dict[str, Any] = {}
            if speaking_rate is not None:
                fwd_kwargs["speaking_rate"] = float(speaking_rate)
            wav16 = (
                self._model(**inputs, **fwd_kwargs)
                .waveform.squeeze()
                .detach()
                .cpu()
                .numpy()
                .astype(np.float32)
            )

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return wav16, latency_ms, bridge, unk_count

    def synthesize(
        self,
        guarani_bridge_text: str = "",
        *,
        raw_text: str = "",
        ipa_phonemes: str = "",
        ipa_expected: str = "",
        speaker_id: str = "spk_f_01",
        variant: TupiVariant = "TUPI_CLASSICO",
        target_sample_rate: int = 24000,
    ) -> EngineSynthesisResult:
        """Synthesize clean normalized waveform at `target_sample_rate` via `mms-tts-grn`."""
        rate = self._resolve_speaking_rate(speaker_id)
        wav16, gen_ms, bridge, unk_count = self.synthesize_raw_16k(
            guarani_bridge_text=guarani_bridge_text,
            raw_text=raw_text,
            ipa_phonemes=ipa_phonemes,
            variant=variant,
            speaking_rate=rate,
        )
        t_post = time.perf_counter()
        wav_out = resample_mono_float32(wav16, _MMS_NATIVE_SAMPLE_RATE, int(target_sample_rate))
        effective_ipa = ipa_expected or ipa_phonemes
        if effective_ipa and ("ʔ" in effective_ipa or "ɨ" in effective_ipa):
            wav_out = sculpt_tupi_landmarks(wav_out, wav_out, int(target_sample_rate), effective_ipa)
        cleaned = clean_studio_waveform(
            wav_out,
            int(target_sample_rate),
            pad_ms=int(settings.studio_pad_ms),
        )
        total_ms = round(gen_ms + (time.perf_counter() - t_post) * 1000.0, 2)
        return EngineSynthesisResult(
            audio=cleaned,
            sample_rate=int(target_sample_rate),
            engine_used=self.engine_name,
            voice_id="mms_grn_single_speaker",
            latency_ms=total_ms,
            metadata={
                "guarani_bridge_text": bridge,
                "unk_token_count": unk_count,
                "requested_speaker_id": speaker_id,
                "speaking_rate": rate,
                "checkpoint_loaded": self._checkpoint_loaded,
                "device": self._device,
            },
        )

"""Colab / Data Plane VITS fine-tuning trainer for approved Tupi audio samples."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import math
from pathlib import Path
import re
import time
from typing import Any, Optional

import numpy as np

from voice_pipeline.config import settings
from voice_pipeline.data_plane.audio_packager import decode_audio_bytes
from voice_pipeline.schemas import TrainTupiModelRequest, TrainTupiModelResponse

logger = logging.getLogger(__name__)

_COLAB_ROOT = Path("/content/tupilingo")
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _resample_to_16k(samples: np.ndarray, orig_sr: int, target_sr: int = 16000) -> np.ndarray:
    """Resample mono float32 waveform to target_sr (16 kHz for MMS-VITS)."""
    wav = np.asarray(samples, dtype=np.float32).reshape(-1)
    if orig_sr <= 0 or orig_sr == target_sr or wav.size == 0:
        return wav
    try:
        from scipy.signal import resample_poly

        gcd = math.gcd(int(orig_sr), int(target_sr))
        up = int(target_sr) // gcd
        down = int(orig_sr) // gcd
        return np.asarray(resample_poly(wav, up, down), dtype=np.float32)
    except Exception:
        new_len = max(1, int(round(wav.size * (target_sr / float(orig_sr)))))
        x_old = np.linspace(0.0, 1.0, num=wav.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=new_len, endpoint=False)
        return np.interp(x_new, x_old, wav).astype(np.float32)


def _multires_stft_loss(pred: Any, target: Any, torch_mod: Any) -> Any:
    """Compute multi-resolution STFT magnitude + log-magnitude L1 loss."""
    F = torch_mod.nn.functional
    pred_1d = pred.reshape(-1)
    target_1d = target.reshape(-1)

    min_len = 2048
    target_len = max(min_len, int(target_1d.shape[0]))
    if pred_1d.shape[0] < target_len:
        pred_1d = F.pad(pred_1d, (0, target_len - pred_1d.shape[0]))
    else:
        pred_1d = pred_1d[:target_len]

    if target_1d.shape[0] < target_len:
        target_1d = F.pad(target_1d, (0, target_len - target_1d.shape[0]))
    else:
        target_1d = target_1d[:target_len]

    total_loss = pred_1d.new_tensor(0.0)
    for n_fft in (512, 1024):
        hop_length = n_fft // 4
        win_length = n_fft
        window = torch_mod.hann_window(win_length, device=pred_1d.device, dtype=pred_1d.dtype)
        pred_stft = torch_mod.stft(
            pred_1d,
            n_fft=n_fft,
            hop_length=hop_length,
            win_length=win_length,
            window=window,
            return_complex=True,
        )
        tgt_stft = torch_mod.stft(
            target_1d,
            n_fft=n_fft,
            hop_length=hop_length,
            win_length=win_length,
            window=window,
            return_complex=True,
        )
        pred_mag = torch_mod.abs(pred_stft) + 1e-6
        tgt_mag = torch_mod.abs(tgt_stft) + 1e-6
        mag_l1 = F.l1_loss(pred_mag, tgt_mag)
        log_mag_l1 = F.l1_loss(torch_mod.log(pred_mag), torch_mod.log(tgt_mag))
        total_loss = total_loss + mag_l1 + log_mag_l1
    return total_loss / 2.0


class ColabTupiVITSTrainer:
    """Manages approved Tupi audio dataset recording and MMS-VITS fine-tuning."""

    def __init__(
        self,
        dataset_dir: Optional[Path] = None,
        checkpoints_dir: Optional[Path] = None,
    ) -> None:
        if dataset_dir is not None:
            self.dataset_dir = Path(dataset_dir)
        elif _COLAB_ROOT.exists():
            self.dataset_dir = _COLAB_ROOT / "artifacts" / "approved_dataset"
        else:
            self.dataset_dir = settings.output_dir / "approved_dataset"

        if checkpoints_dir is not None:
            self.checkpoints_dir = Path(checkpoints_dir)
        elif _COLAB_ROOT.exists():
            self.checkpoints_dir = _COLAB_ROOT / "checkpoints"
        else:
            self.checkpoints_dir = settings.output_dir / "checkpoints"

        self.audio_dir = self.dataset_dir / "audio"
        self.manifest_path = self.dataset_dir / "manifest.jsonl"
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self.checkpoints_dir.mkdir(parents=True, exist_ok=True)

        self._last_run: Optional[dict[str, Any]] = None
        self._checkpoint_loaded: bool = False
        self._latest_checkpoint: Optional[Path] = None

    @staticmethod
    def _detect_device() -> str:
        try:
            import torch

            return "cuda" if torch.cuda.is_available() else "cpu"
        except Exception:
            return "cpu"

    def resolve_checkpoint_path(self, checkpoint_name: str = "tupi_vits_api_v1.pt") -> Path:
        if self._latest_checkpoint is not None:
            return self._latest_checkpoint
        return self.checkpoints_dir / checkpoint_name

    def record_approved_sample(
        self,
        utterance_id: str,
        text_tupi: str,
        guarani_bridge: str,
        ipa_expected: str,
        speaker_id: str,
        audio_bytes: bytes,
        audio_format: str,
        sample_rate: int,
    ) -> Path:
        """Persist approved audio bytes and upsert a deduplicated manifest.jsonl entry."""
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        safe_id = _SAFE_ID_RE.sub("_", str(utterance_id)).strip("_") or f"utt_{int(time.time() * 1000)}"
        ext = (audio_format or "flac").lower().lstrip(".")
        audio_path = self.audio_dir / f"{safe_id}.{ext}"
        audio_path.write_bytes(audio_bytes)

        entry = {
            "utterance_id": utterance_id,
            "text_tupi": text_tupi,
            "guarani_bridge": guarani_bridge,
            "ipa_expected": ipa_expected,
            "speaker_id": speaker_id,
            "audio_path": str(audio_path),
            "audio_format": ext,
            "sample_rate": int(sample_rate),
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }

        existing = self.list_samples()
        deduped: list[dict[str, Any]] = []
        replaced = False
        for item in existing:
            if item.get("utterance_id") == utterance_id:
                deduped.append(entry)
                replaced = True
            else:
                deduped.append(item)
        if not replaced:
            deduped.append(entry)

        lines = [json.dumps(item, ensure_ascii=False) for item in deduped]
        self.manifest_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return audio_path

    def list_samples(self) -> list[dict[str, Any]]:
        """Return all recorded approved samples from manifest.jsonl."""
        if not self.manifest_path.is_file():
            return []
        samples: list[dict[str, Any]] = []
        for raw_line in self.manifest_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    samples.append(parsed)
            except Exception:
                continue
        return samples

    def get_status(self) -> dict[str, Any]:
        """Return trainer state, sample count, checkpoint metadata, and active device."""
        ckpt_path = self.resolve_checkpoint_path()
        samples = self.list_samples()
        status = self._last_run["status"] if self._last_run else "idle"
        return {
            "status": status,
            "recorded_samples": len(samples),
            "checkpoint_path": str(ckpt_path),
            "checkpoint_exists": ckpt_path.is_file(),
            "checkpoint_loaded": self._checkpoint_loaded,
            "last_run": self._last_run,
            "device": self._detect_device(),
        }

    def train(
        self,
        req: TrainTupiModelRequest,
        mode: str = "REAL",
        engine_registry: Any = None,
    ) -> TrainTupiModelResponse:
        """Run mock or real GPU VITS fine-tuning over recorded approved samples."""
        t0 = time.perf_counter()
        samples = self.list_samples()
        device_name = self._detect_device()

        if len(samples) < req.min_samples:
            resp = TrainTupiModelResponse(
                status="skipped",
                samples_used=0,
                epochs_completed=0,
                initial_loss=None,
                final_loss=None,
                checkpoint_path=None,
                device=device_name,
                elapsed_sec=round(time.perf_counter() - t0, 4),
                detail="Insufficient approved samples",
            )
            self._last_run = resp.model_dump()
            return resp

        selected = samples[: req.max_samples]
        ckpt_path = self.checkpoints_dir / req.checkpoint_name
        self.checkpoints_dir.mkdir(parents=True, exist_ok=True)

        if mode in ("TEST_MOCK", "LAB_SYNTH"):
            initial_loss = 1.25
            final_loss = round(1.25 * (0.7 ** req.epochs), 4)
            meta = {
                "mode": mode,
                "samples_used": len(selected),
                "epochs": req.epochs,
                "learning_rate": req.learning_rate,
                "initial_loss": initial_loss,
                "final_loss": final_loss,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            payload = {"state_dict": {}, "meta": meta}
            try:
                import torch

                torch.save(payload, ckpt_path)
            except Exception:
                ckpt_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

            self._latest_checkpoint = ckpt_path
            self._checkpoint_loaded = True
            resp = TrainTupiModelResponse(
                status="completed",
                samples_used=len(selected),
                epochs_completed=req.epochs,
                initial_loss=initial_loss,
                final_loss=final_loss,
                checkpoint_path=str(ckpt_path),
                device="cpu",
                elapsed_sec=round(time.perf_counter() - t0, 4),
                detail=f"Deterministic mock training completed ({mode})",
            )
            self._last_run = resp.model_dump()
            return resp

        # Real GPU / local neural fine-tuning path
        import torch
        from transformers import AutoTokenizer, VitsModel

        device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        mms_engine = None
        if engine_registry is not None:
            engines_map = getattr(engine_registry, "_engines", None)
            if isinstance(engines_map, dict):
                mms_engine = engines_map.get("mms_grn_direct")

        model = None
        tokenizer = None
        if mms_engine is not None:
            if getattr(mms_engine, "_model", None) is None and hasattr(mms_engine, "_ensure_loaded"):
                mms_engine._ensure_loaded()
            model = getattr(mms_engine, "_model", None)
            tokenizer = getattr(mms_engine, "_tokenizer", None)

        if model is None or tokenizer is None:
            model_id = settings.model_mms_guarani
            tokenizer = AutoTokenizer.from_pretrained(model_id)
            model = VitsModel.from_pretrained(model_id).to(device)
        else:
            model = model.to(device)

        # Decode and prepare 16 kHz mono float32 waveforms
        prepared: list[tuple[str, torch.Tensor]] = []
        for item in selected:
            audio_file = Path(str(item.get("audio_path", "")))
            if not audio_file.is_file():
                continue
            decoded = decode_audio_bytes(audio_file.read_bytes())
            wav_16k = _resample_to_16k(decoded.samples, decoded.sample_rate, target_sr=16000)
            if wav_16k.size == 0:
                continue
            text_input = str(item.get("guarani_bridge") or item.get("text_tupi") or "").strip()
            if not text_input:
                continue
            prepared.append((text_input, torch.from_numpy(wav_16k).float()))

        if len(prepared) < req.min_samples:
            resp = TrainTupiModelResponse(
                status="skipped",
                samples_used=0,
                epochs_completed=0,
                initial_loss=None,
                final_loss=None,
                checkpoint_path=None,
                device=str(device),
                elapsed_sec=round(time.perf_counter() - t0, 4),
                detail="Insufficient decodable approved samples",
            )
            self._last_run = resp.model_dump()
            return resp

        # Freeze all parameters first, then unfreeze decoder, flow, text_encoder
        for param in model.parameters():
            param.requires_grad_(False)

        trainable_params: list[torch.nn.Parameter] = []
        for module_name in ("decoder", "flow", "text_encoder"):
            submod = getattr(model, module_name, None)
            if submod is not None:
                for param in submod.parameters():
                    param.requires_grad_(True)
                    trainable_params.append(param)

        if not trainable_params:
            for param in model.parameters():
                param.requires_grad_(True)
                trainable_params.append(param)

        optimizer = torch.optim.AdamW(trainable_params, lr=req.learning_rate)
        model.train()

        initial_loss: Optional[float] = None
        final_loss: Optional[float] = None
        epochs_completed = 0

        try:
            for _epoch in range(req.epochs):
                epoch_losses: list[float] = []
                for start in range(0, len(prepared), req.batch_size):
                    batch = prepared[start : start + req.batch_size]
                    optimizer.zero_grad(set_to_none=True)
                    batch_loss = None
                    valid_items = 0

                    for text_input, target_wav in batch:
                        inputs = tokenizer(text_input, return_tensors="pt")
                        inputs = {k: v.to(device) for k, v in inputs.items()}
                        # Always run VITS HiFi-GAN forward in stable FP32 to avoid FP16 overflow/grad drop
                        outputs = model(**inputs)
                        pred_wav = outputs.waveform.squeeze(0).float()
                        tgt_wav = target_wav.to(device=device, dtype=torch.float32)
                        item_loss = _multires_stft_loss(pred_wav, tgt_wav, torch)
                        if item_loss.requires_grad and torch.isfinite(item_loss):
                            batch_loss = item_loss if batch_loss is None else (batch_loss + item_loss)
                            valid_items += 1

                    if batch_loss is not None and valid_items > 0:
                        loss = batch_loss / float(valid_items)
                        if loss.requires_grad and torch.isfinite(loss):
                            loss.backward()
                            torch.nn.utils.clip_grad_norm_(trainable_params, 1.0)
                            optimizer.step()
                            loss_val = float(loss.detach().cpu().item())
                            epoch_losses.append(loss_val)
                            if initial_loss is None:
                                initial_loss = round(loss_val, 6)

                if epoch_losses:
                    final_loss = round(sum(epoch_losses) / len(epoch_losses), 6)
                epochs_completed += 1
        finally:
            model.eval()
            for param in model.parameters():
                param.requires_grad_(False)

        fp_note = "fp32_safe_fallback_from_fp16" if req.use_fp16 else "fp32"
        ckpt_payload = {
            "state_dict": {k: v.detach().cpu() for k, v in model.state_dict().items()},
            "meta": {
                "mode": mode,
                "samples_used": len(prepared),
                "epochs_completed": epochs_completed,
                "learning_rate": req.learning_rate,
                "precision": fp_note,
                "initial_loss": initial_loss,
                "final_loss": final_loss,
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
        }
        torch.save(ckpt_payload, ckpt_path)
        self._latest_checkpoint = ckpt_path

        # Hot-reload checkpoint into live MMS engine if available
        if mms_engine is not None:
            if hasattr(mms_engine, "load_checkpoint"):
                mms_engine.load_checkpoint(ckpt_path)
            else:
                live_model = getattr(mms_engine, "_model", None)
                if live_model is not None:
                    live_model.load_state_dict(ckpt_payload["state_dict"], strict=False)
                if hasattr(mms_engine, "_checkpoint_loaded"):
                    mms_engine._checkpoint_loaded = True
            self._checkpoint_loaded = True
        else:
            self._checkpoint_loaded = True

        if torch.cuda.is_available():
            torch.cuda.empty_cache()

        resp = TrainTupiModelResponse(
            status="completed",
            samples_used=len(prepared),
            epochs_completed=epochs_completed,
            initial_loss=initial_loss,
            final_loss=final_loss,
            checkpoint_path=str(ckpt_path),
            device=str(device),
            elapsed_sec=round(time.perf_counter() - t0, 4),
            detail=f"VITS fine-tuning completed ({fp_note})",
        )
        self._last_run = resp.model_dump()
        return resp

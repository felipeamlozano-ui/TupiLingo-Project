"""Colab / Data Plane VITS fine-tuning trainer for approved Tupi audio samples."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import itertools
import json
import logging
import math
import os
from pathlib import Path
import random
import re
import time
from typing import Any, Optional
import unicodedata

import numpy as np

from voice_pipeline.config import settings
from voice_pipeline.data_plane.audio_packager import decode_audio_bytes
from voice_pipeline.schemas import TrainTupiModelRequest, TrainTupiModelResponse

logger = logging.getLogger(__name__)

_COLAB_ROOT = Path("/content/tupilingo")
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_.-]+")

CRITICAL_PHONEMES = ("ũ", "õ", "ɨ", "ʔ")
TIER_BASE = {"platinum": 0.9, "gold": 0.7, "silver": 0.4}
TIER_FLOOR_PCT = {"platinum": 98.0, "gold": 95.0, "silver": 93.2}
_ANNOTATION_KEYS = ("quality_tier", "phoneme_accuracy_pct", "excluded_from_training")


def _optional_sanitize_tupi_text(text: str) -> str:
    """Apply voice_pipeline.control_plane.text_sanitizer if available, else return text unchanged."""
    if not text:
        return text
    try:
        from voice_pipeline.control_plane import text_sanitizer as _ts

        for fn_name in ("sanitize_tupi_text", "sanitize_text", "normalize_tupi_text", "sanitize"):
            fn = getattr(_ts, fn_name, None)
            if callable(fn):
                res = fn(text)
                if isinstance(res, str):
                    return res
                if isinstance(res, dict) and isinstance(res.get("sanitized_text"), str):
                    return res["sanitized_text"]
                if hasattr(res, "sanitized_text") and isinstance(res.sanitized_text, str):
                    return res.sanitized_text
    except Exception:
        pass
    return text


def is_trainable_sample(sample: dict[str, Any]) -> bool:
    """Return True only for real Navarro anchors or non-excluded platinum/gold/silver samples."""
    if sample.get("excluded_from_training") is True:
        return False
    tier = str(sample.get("quality_tier") or "").strip().lower()
    if tier == "rejected":
        return False
    if str(sample.get("source_type") or "").strip().lower() == "real":
        return True
    return tier in TIER_BASE


def compute_loss_weight(sample: dict[str, Any]) -> float:
    """Compute per-sample loss weight from source_type, tier, phoneme accuracy, and critical phonemes."""
    if str(sample.get("source_type") or "").strip().lower() == "real":
        return 1.0
    tier = str(sample.get("quality_tier") or "").strip().lower()
    base = TIER_BASE.get(tier, 0.0)
    if base <= 0.0:
        return 0.0
    raw_pct = sample.get("phoneme_accuracy_pct")
    pct = float(raw_pct) if isinstance(raw_pct, (int, float)) else TIER_FLOOR_PCT[tier]
    weight = base * (pct / 100.0)
    ipa = str(sample.get("ipa_expected") or sample.get("ipa") or "")
    if any(ph in ipa for ph in CRITICAL_PHONEMES):
        weight *= 1.15
    return min(1.0, max(0.0, weight))


_HOLDOUT_EDGE_PUNCT_RE = re.compile(r'^[\s.,!?;:…"\'()\[\]{}«»—–\-]+|[\s.,!?;:…"\'()\[\]{}«»—–\-]+$')


def holdout_key(sample: dict[str, Any]) -> str:
    """Deterministic grouping key so variants of the same word/phrase never split across train/val."""
    word_id = sample.get("word_id")
    if word_id is not None and str(word_id).strip():
        return str(word_id).strip()
    raw = str(sample.get("raw_text") or sample.get("text_tupi") or sample.get("text") or "")
    norm = unicodedata.normalize("NFC", raw)
    norm = norm.replace("’", "'").replace("‘", "'").replace("ʼ", "'").replace("`", "'").replace("´", "'")
    norm = re.sub(r"\s+", " ", norm).strip().lower()
    return _HOLDOUT_EDGE_PUNCT_RE.sub("", norm)


def compute_val_split_hash(val_items: list[dict[str, Any]]) -> str:
    """Compute a deterministic SHA-256 hash identifying the validation hold-out split."""
    entries = sorted(
        f"{holdout_key(item)}|{str(item.get('utterance_id') or item.get('sample_id') or '').strip()}"
        for item in val_items
    )
    return hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()


def is_holdout_key(key: str, val_fraction: float) -> bool:
    """Deterministic SHA-256 bucket check for hold-out validation."""
    if val_fraction <= 0.0 or not key:
        return False
    bucket = int(hashlib.sha256(key.encode("utf-8")).hexdigest(), 16) % 10000
    return bucket < int(round(val_fraction * 10000))


def _master_waveform_16k(samples: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
    """Apply Studio v2 audio mastering to a 16 kHz mono float32 waveform if available."""
    try:
        from voice_pipeline.audio import audio_mastering as _am  # type: ignore[import-not-found]
    except Exception:
        return samples
    for fn_name in ("master_audio", "master_waveform", "apply_mastering"):
        fn = getattr(_am, fn_name, None)
        if callable(fn):
            try:
                out = fn(samples, sample_rate=sample_rate)
            except TypeError:
                out = fn(samples, sample_rate)
            arr = out[0] if isinstance(out, tuple) else out
            return np.asarray(arr, dtype=np.float32)
    return samples


def build_training_pool(
    samples: list[dict[str, Any]],
    req: TrainTupiModelRequest,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    """Filter eligible samples, split deterministic hold-out, and replicate real anchors."""
    eligible = [s for s in samples if is_trainable_sample(s)]
    if req.include_tiers is not None:
        allowed_tiers = {str(t).strip().lower() for t in req.include_tiers if str(t).strip()}
        filtered: list[dict[str, Any]] = []
        for s in eligible:
            is_real = str(s.get("source_type") or "").strip().lower() == "real"
            tier = "real" if is_real else str(s.get("quality_tier") or "").strip().lower()
            if tier in allowed_tiers:
                filtered.append(s)
        eligible = filtered

    real_keys = {
        holdout_key(s)
        for s in eligible
        if str(s.get("source_type") or "").strip().lower() == "real"
    }

    val_keys: set[str] = set()
    for s in eligible:
        is_real = str(s.get("source_type") or "").strip().lower() == "real"
        tier = str(s.get("quality_tier") or "").strip().lower()
        if is_real or tier not in ("platinum", "gold"):
            continue
        k = holdout_key(s)
        if k and k not in real_keys and is_holdout_key(k, req.val_fraction):
            val_keys.add(k)

    val_items: list[dict[str, Any]] = []
    train_unique: list[dict[str, Any]] = []
    for s in eligible:
        k = holdout_key(s)
        is_real = str(s.get("source_type") or "").strip().lower() == "real"
        tier = "real" if is_real else str(s.get("quality_tier") or "").strip().lower()
        enriched = dict(s)
        enriched["tier"] = tier
        enriched["loss_weight"] = compute_loss_weight(s)
        if k in val_keys:
            if not is_real and tier in ("platinum", "gold"):
                val_items.append(enriched)
        else:
            train_unique.append(enriched)

    if req.min_val_samples > 0 and len(val_items) < req.min_val_samples:
        candidate_keys: list[str] = []
        seen_cand: set[str] = set()
        for item in train_unique:
            k = holdout_key(item)
            if k and k not in real_keys and k not in val_keys and item["tier"] in ("platinum", "gold"):
                if k not in seen_cand:
                    seen_cand.add(k)
                    candidate_keys.append(k)
        candidate_keys.sort(key=lambda key: hashlib.sha256(key.encode("utf-8")).hexdigest())
        for k in candidate_keys:
            if len(val_items) >= req.min_val_samples:
                break
            moved = [
                item
                for item in train_unique
                if holdout_key(item) == k and item["tier"] in ("platinum", "gold")
            ]
            if not moved or (len(train_unique) - len(moved) < 1):
                continue
            val_keys.add(k)
            val_items.extend(moved)
            train_unique = [
                item
                for item in train_unique
                if not (holdout_key(item) == k and item["tier"] in ("platinum", "gold"))
            ]

    max_val_samples = getattr(req, "max_val_samples", None)
    if max_val_samples is not None and int(max_val_samples) > 0 and len(val_items) > int(max_val_samples):
        val_items.sort(key=lambda item: hashlib.sha256(holdout_key(item).encode("utf-8")).hexdigest())
        overflow = val_items[int(max_val_samples) :]
        val_items = val_items[: int(max_val_samples)]
        train_unique.extend(overflow)

    train_unique.sort(key=lambda item: hashlib.sha256(holdout_key(item).encode("utf-8")).hexdigest())
    if req.max_samples is not None:
        train_unique = train_unique[: req.max_samples]

    counts = {"real": 0, "platinum": 0, "gold": 0, "silver": 0, "val_holdout": len(val_items)}
    train_items: list[dict[str, Any]] = []
    for item in train_unique:
        t = item["tier"]
        if t in counts:
            counts[t] += 1
        repeat = req.real_repeat if t == "real" else 1
        for _ in range(repeat):
            train_items.append(dict(item))
    counts["train_items_per_epoch"] = len(train_items)
    return train_items, val_items, counts


def shuffled_epoch(items: list[Any], seed: int, epoch: int) -> list[Any]:
    """Return a deterministically shuffled copy for the given epoch."""
    copy = list(items)
    random.Random(seed + epoch).shuffle(copy)
    return copy


def weighted_mean_loss(per_item_loss: Any, weights: Any, torch_mod: Any) -> Any:
    """Compute weighted mean of per-item losses."""
    w = weights.to(device=per_item_loss.device, dtype=per_item_loss.dtype)
    return (per_item_loss * w).sum() / w.sum().clamp_min(1e-8)


def build_param_groups(
    model: Any,
    req: TrainTupiModelRequest,
    freeze_text_and_duration: bool,
) -> list[dict[str, Any]]:
    """Freeze all params, then build differential-LR AdamW parameter groups."""
    for param in model.parameters():
        param.requires_grad_(False)

    lr_scale = float(getattr(req, "lr_scale", 1.0) or 1.0)
    groups: list[dict[str, Any]] = []
    if not freeze_text_and_duration:
        enc_params = []
        for name in ("text_encoder", "duration_predictor"):
            submod = getattr(model, name, None)
            if submod is not None:
                for p in submod.parameters():
                    p.requires_grad_(True)
                    enc_params.append(p)
        if enc_params:
            groups.append({"name": "encoder_duration", "params": enc_params, "lr": req.encoder_lr * lr_scale})

    dec_params = []
    for name in ("decoder", "flow"):
        submod = getattr(model, name, None)
        if submod is not None:
            for p in submod.parameters():
                p.requires_grad_(True)
                dec_params.append(p)
    if dec_params:
        groups.append({"name": "decoder_flow", "params": dec_params, "lr": req.decoder_lr * lr_scale})

    if not groups:
        all_params = []
        for p in model.parameters():
            p.requires_grad_(True)
            all_params.append(p)
        if all_params:
            groups.append({"name": "fallback_all", "params": all_params, "lr": req.decoder_lr * lr_scale})
    return groups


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


def _multires_stft_loss(pred: Any, target: Any, torch_mod: Any, reduction: str = "mean") -> Any:
    """Compute multi-resolution STFT magnitude + log-magnitude L1 loss (1D or 2D batch)."""
    F = torch_mod.nn.functional
    is_batch = pred.dim() == 2
    pred_2d = pred if is_batch else pred.reshape(1, -1)
    target_2d = target if target.dim() == 2 else target.reshape(1, -1)

    min_len = 2048
    target_len = max(min_len, int(target_2d.shape[1]))
    if pred_2d.shape[1] < target_len:
        pred_2d = F.pad(pred_2d, (0, target_len - pred_2d.shape[1]))
    else:
        pred_2d = pred_2d[:, :target_len]

    if target_2d.shape[1] < target_len:
        target_2d = F.pad(target_2d, (0, target_len - target_2d.shape[1]))
    else:
        target_2d = target_2d[:, :target_len]

    total_loss = pred_2d.new_zeros((pred_2d.shape[0],))
    for n_fft in (512, 1024):
        hop_length = n_fft // 4
        win_length = n_fft
        window = torch_mod.hann_window(win_length, device=pred_2d.device, dtype=pred_2d.dtype)
        pred_stft = torch_mod.stft(
            pred_2d,
            n_fft=n_fft,
            hop_length=hop_length,
            win_length=win_length,
            window=window,
            return_complex=True,
        )
        tgt_stft = torch_mod.stft(
            target_2d,
            n_fft=n_fft,
            hop_length=hop_length,
            win_length=win_length,
            window=window,
            return_complex=True,
        )
        pred_mag = torch_mod.abs(pred_stft) + 1e-6
        tgt_mag = torch_mod.abs(tgt_stft) + 1e-6
        mag_l1 = F.l1_loss(pred_mag, tgt_mag, reduction="none").mean(dim=(1, 2))
        log_mag_l1 = F.l1_loss(torch_mod.log(pred_mag), torch_mod.log(tgt_mag), reduction="none").mean(dim=(1, 2))
        total_loss = total_loss + mag_l1 + log_mag_l1
    per_item = total_loss / 2.0
    if reduction == "none":
        return per_item
    return per_item.mean()


def _build_anchor_batches(
    prepared_items: list[tuple[str, Any, bool]],
    batch_size: int,
    min_real_ratio: float = 0.35,
) -> list[list[tuple[str, Any, bool]]]:
    """Group prepared items into batches enforcing >= min_real_ratio real Navarro anchors when present."""
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    if not prepared_items:
        return []

    real_items = [item for item in prepared_items if item[2]]
    non_real_items = [item for item in prepared_items if not item[2]]

    if not real_items:
        return [
            non_real_items[i : i + batch_size]
            for i in range(0, len(non_real_items), batch_size)
        ]
    if not non_real_items:
        return [
            real_items[i : i + batch_size]
            for i in range(0, len(real_items), batch_size)
        ]

    min_real_per_batch = min(batch_size, max(1, math.ceil(min_real_ratio * batch_size)))
    max_non_real_per_batch = max(0, batch_size - min_real_per_batch)
    real_cycle = itertools.cycle(real_items)
    used_real = 0
    batches: list[list[tuple[str, Any, bool]]] = []

    if max_non_real_per_batch == 0:
        for i in range(0, len(real_items), batch_size):
            batches.append(real_items[i : i + batch_size])
        return batches

    for i in range(0, len(non_real_items), max_non_real_per_batch):
        chunk_non_real = non_real_items[i : i + max_non_real_per_batch]
        chunk_real = [next(real_cycle) for _ in range(min_real_per_batch)]
        used_real += len(chunk_real)
        batches.append(chunk_real + chunk_non_real)

    if used_real < len(real_items):
        remaining_real = real_items[used_real:]
        for i in range(0, len(remaining_real), batch_size):
            batches.append(remaining_real[i : i + batch_size])

    return batches


def _read_train_state(state_path: Path) -> dict[str, Any]:
    if not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_train_state(state_path: Path, updates: dict[str, Any]) -> dict[str, Any]:
    merged = _read_train_state(state_path)
    merged.update(updates)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, state_path)
    return merged


def _should_promote_checkpoint(
    val_loss: Optional[float],
    val_samples: int,
    state_path: Path,
) -> bool:
    """Promote candidate checkpoint only if val_loss does not regress >2% (when val_samples>=20)."""
    data = _read_train_state(state_path)
    best_val = float(data["best_val_loss"]) if isinstance(data.get("best_val_loss"), (int, float)) else None

    if val_loss is None or val_samples < 20:
        if val_loss is not None and (best_val is None or val_loss < best_val):
            _write_train_state(state_path, {"best_val_loss": float(val_loss)})
        return True

    if best_val is not None and float(val_loss) > best_val * 1.02:
        return False

    new_best = float(val_loss) if best_val is None else min(best_val, float(val_loss))
    _write_train_state(state_path, {"best_val_loss": new_best})
    return True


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
                merged = dict(entry)
                for key in _ANNOTATION_KEYS:
                    if key in item:
                        merged[key] = item[key]
                deduped.append(merged)
                replaced = True
            else:
                deduped.append(item)
        if not replaced:
            deduped.append(entry)

        lines = [json.dumps(item, ensure_ascii=False) for item in deduped]
        self.manifest_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return audio_path

    def list_samples(self) -> list[dict[str, Any]]:
        """Return merged deduplicated samples from manifest.jsonl and torchaudio_train.jsonl."""
        candidate_paths = [self.manifest_path]
        fallback_manifest = self.dataset_dir / "torchaudio_train.jsonl"
        if fallback_manifest.is_file():
            candidate_paths.append(fallback_manifest)

        merged: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for manifest in candidate_paths:
            if not manifest.is_file():
                continue
            for raw_line in manifest.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                    if not isinstance(parsed, dict):
                        continue
                except Exception:
                    continue
                dedup_key = str(parsed.get("utterance_id") or parsed.get("audio_path") or "").strip()
                if dedup_key and dedup_key in seen_keys:
                    continue
                if dedup_key:
                    seen_keys.add(dedup_key)
                merged.append(parsed)
        return merged

    def annotate_samples(self, items: list[Any]) -> int:
        """Upsert quality_tier, phoneme_accuracy_pct, and excluded_from_training in manifest.jsonl."""
        by_id: dict[str, dict[str, Any]] = {}
        by_base_id: dict[str, dict[str, Any]] = {}
        for item in items:
            data = item.model_dump() if hasattr(item, "model_dump") else dict(item)
            uid = str(data.get("utterance_id") or data.get("sample_id") or "").strip()
            if uid:
                by_id[uid] = data
                base_uid = re.sub(r"_b\d+k$", "", uid)
                by_base_id.setdefault(base_uid, data)
        if not by_id or not self.manifest_path.is_file():
            return 0

        updated = 0
        out_rows: list[dict[str, Any]] = []
        for raw_line in self.manifest_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if not isinstance(row, dict):
                continue
            if str(row.get("source_type") or "").strip().lower() == "real":
                out_rows.append(row)
                continue
            uid = str(row.get("utterance_id") or row.get("sample_id") or "").strip()
            ann = by_id.get(uid)
            if ann is None and uid and not row.get("quality_tier") and not re.search(r"_b\d+k$", uid):
                ann = by_base_id.get(uid)
            if ann is not None:
                row["quality_tier"] = ann["quality_tier"]
                if ann.get("phoneme_accuracy_pct") is not None:
                    row["phoneme_accuracy_pct"] = ann["phoneme_accuracy_pct"]
                row["excluded_from_training"] = bool(ann.get("excluded_from_training", False))
                updated += 1
            out_rows.append(row)

        lines = [json.dumps(r, ensure_ascii=False) for r in out_rows]
        self.manifest_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return updated

    def _resolve_sample_audio_path(self, item: dict[str, Any]) -> Optional[Path]:
        """Resolve an approved sample's audio file across absolute, relative, or pre-seeded paths."""
        raw_path = str(item.get("audio_path") or item.get("audio_filepath") or "").strip()
        if not raw_path:
            return None
        direct = Path(raw_path)
        if direct.is_file():
            return direct
        rel_candidate = self.dataset_dir / raw_path
        if rel_candidate.is_file():
            return rel_candidate
        filename = Path(raw_path.replace("\\", "/")).name
        if not filename:
            return None
        for base in (
            self.audio_dir,
            self.dataset_dir / "real" / "navarro",
            self.dataset_dir / "augmented" / "navarro",
        ):
            cand = base / filename
            if cand.is_file():
                return cand
        return None

    def _load_sample_waveform_with_reason(
        self, item: dict[str, Any]
    ) -> tuple[Optional[np.ndarray], Optional[str]]:
        """Load and validate a 16 kHz mono float32 waveform, returning (waveform, skip_reason)."""
        uid = str(item.get("utterance_id") or item.get("sample_id") or "<unknown>").strip()
        raw_path = str(item.get("audio_path") or item.get("audio_filepath") or "").strip()
        audio_file = self._resolve_sample_audio_path(item)
        if audio_file is None:
            logger.warning(
                "Dataset loader skipped sample=%s path=%r reason=missing_audio_file",
                uid,
                raw_path,
            )
            return None, "missing_audio_file"

        try:
            decoded = decode_audio_bytes(audio_file.read_bytes())
        except Exception as exc:
            err_msg = str(exc)
            reason = (
                "zero_duration"
                if "zero samples" in err_msg.lower()
                else "incompatible_subtype_or_decode_error"
            )
            logger.warning(
                "Dataset loader skipped sample=%s path=%s reason=%s detail=%s",
                uid,
                audio_file,
                reason,
                err_msg,
            )
            return None, reason

        if decoded.samples.size == 0:
            logger.warning(
                "Dataset loader skipped sample=%s path=%s reason=zero_duration",
                uid,
                audio_file,
            )
            return None, "zero_duration"

        if not np.isfinite(decoded.samples).all():
            logger.warning(
                "Dataset loader skipped sample=%s path=%s reason=non_finite_nan",
                uid,
                audio_file,
            )
            return None, "non_finite_nan"

        wav_16k = _resample_to_16k(decoded.samples, decoded.sample_rate, target_sr=16000)
        if wav_16k.size == 0:
            logger.warning(
                "Dataset loader skipped sample=%s path=%s reason=zero_duration_after_resample",
                uid,
                audio_file,
            )
            return None, "zero_duration_after_resample"

        if not np.isfinite(wav_16k).all():
            logger.warning(
                "Dataset loader skipped sample=%s path=%s reason=non_finite_nan_after_resample",
                uid,
                audio_file,
            )
            return None, "non_finite_nan_after_resample"

        return wav_16k, None

    def _load_sample_waveform(self, item: dict[str, Any]) -> Optional[np.ndarray]:
        """Load and validate a 16 kHz mono float32 waveform, logging exact path and failure reason."""
        wav_16k, _ = self._load_sample_waveform_with_reason(item)
        return wav_16k

    def _prepare_items_with_stats(
        self,
        items_list: list[dict[str, Any]],
        torch_mod: Any = None,
    ) -> tuple[list[tuple[str, Any, bool, float]], dict[str, Any]]:
        """Decode waveforms and resolve text inputs while tracking skip reasons."""
        g2p_fallback = None
        out: list[tuple[str, Any, bool, float]] = []
        skipped_by_reason: dict[str, int] = {}

        for item in items_list:
            wav_16k, skip_reason = self._load_sample_waveform_with_reason(item)
            if wav_16k is None:
                reason = skip_reason or "unknown_audio_error"
                skipped_by_reason[reason] = skipped_by_reason.get(reason, 0) + 1
                continue
            text_input = str(item.get("guarani_bridge") or "").strip()
            if not text_input:
                raw_tupi = _optional_sanitize_tupi_text(
                    str(item.get("text_tupi") or item.get("text") or "").strip()
                )
                if raw_tupi:
                    if g2p_fallback is None:
                        from voice_pipeline.control_plane.g2p.fst_compiler import TupiG2PCompiler

                        g2p_fallback = TupiG2PCompiler()
                    text_input = g2p_fallback.to_guarani_bridge(raw_tupi, "TUPI_CLASSICO") or raw_tupi
            if not text_input:
                uid = str(item.get("utterance_id") or item.get("sample_id") or "<unknown>").strip()
                logger.warning(
                    "Dataset loader skipped sample=%s path=%r reason=empty_text_input",
                    uid,
                    item.get("audio_path") or item.get("audio_filepath") or "",
                )
                skipped_by_reason["empty_text_input"] = skipped_by_reason.get("empty_text_input", 0) + 1
                continue
            is_real = str(item.get("source_type", "")).lower() == "real"
            weight = float(item.get("loss_weight", 1.0))
            wav_obj = torch_mod.from_numpy(wav_16k).float() if torch_mod is not None else wav_16k
            out.append((text_input, wav_obj, is_real, weight))

        stats = {
            "pool_total": len(items_list),
            "loaded_ok": len(out),
            "skipped_by_reason": skipped_by_reason,
            "samples_used": len(out),
        }
        return out, stats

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
        freeze_text_and_duration: Optional[bool] = None,
    ) -> TrainTupiModelResponse:
        """Run mock or real GPU VITS fine-tuning over recorded approved samples."""
        t0 = time.perf_counter()
        freeze = req.freeze_text_and_duration if freeze_text_and_duration is None else freeze_text_and_duration
        samples = self.list_samples()
        device_name = self._detect_device()

        train_items, val_items, tier_counts = build_training_pool(samples, req)
        if len(train_items) < req.min_samples:
            resp = TrainTupiModelResponse(
                status="skipped",
                samples_used=0,
                epochs_completed=0,
                initial_loss=None,
                final_loss=None,
                train_loss=None,
                val_loss=None,
                val_samples=len(val_items),
                tier_counts=tier_counts,
                checkpoint_path=None,
                device=device_name,
                elapsed_sec=round(time.perf_counter() - t0, 4),
                detail="Insufficient approved samples",
            )
            self._last_run = resp.model_dump()
            return resp

        ckpt_path = self.checkpoints_dir / req.checkpoint_name
        self.checkpoints_dir.mkdir(parents=True, exist_ok=True)

        if mode in ("TEST_MOCK", "LAB_SYNTH"):
            initial_loss = 1.25
            final_loss = round(1.25 * (0.7 ** req.epochs), 4)
            val_loss = round(final_loss * 1.05, 4) if val_items else None
            meta = {
                "mode": mode,
                "samples_used": len(train_items),
                "val_samples": len(val_items),
                "tier_counts": tier_counts,
                "epochs": req.epochs,
                "encoder_lr": req.encoder_lr,
                "decoder_lr": req.decoder_lr,
                "lr_scale": float(getattr(req, "lr_scale", 1.0) or 1.0),
                "weight_decay": float(getattr(req, "weight_decay", 0.0) or 0.0),
                "include_tiers": req.include_tiers,
                "master_val_audio": bool(getattr(req, "master_val_audio", False)),
                "freeze_text_and_duration": freeze,
                "initial_loss": initial_loss,
                "final_loss": final_loss,
                "train_loss": final_loss,
                "val_loss": val_loss,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            payload = {"state_dict": {}, "meta": meta}
            try:
                import torch

                torch.save(payload, ckpt_path)
                if req.best_checkpoint_name:
                    torch.save(payload, self.checkpoints_dir / req.best_checkpoint_name)
            except Exception:
                serialized = json.dumps(payload, ensure_ascii=False, indent=2)
                ckpt_path.write_text(serialized, encoding="utf-8")
                if req.best_checkpoint_name:
                    (self.checkpoints_dir / req.best_checkpoint_name).write_text(serialized, encoding="utf-8")

            self._latest_checkpoint = ckpt_path
            self._checkpoint_loaded = True
            resp = TrainTupiModelResponse(
                status="completed",
                samples_used=len(train_items),
                epochs_completed=req.epochs,
                initial_loss=initial_loss,
                final_loss=final_loss,
                train_loss=final_loss,
                val_loss=val_loss,
                val_samples=len(val_items),
                tier_counts=tier_counts,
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
        prepared, train_prep_stats = self._prepare_items_with_stats(train_items, torch)
        prepared_val, val_prep_stats = self._prepare_items_with_stats(val_items, torch)
        val_split_hash = compute_val_split_hash(val_items)
        logger.info(
            "Training pool summary: pool_total=%d loaded_ok=%d skipped_by_reason=%s samples_used=%d | "
            "val_pool_total=%d val_loaded_ok=%d val_skipped_by_reason=%s val_split_hash=%s",
            train_prep_stats["pool_total"],
            train_prep_stats["loaded_ok"],
            json.dumps(train_prep_stats["skipped_by_reason"], sort_keys=True),
            train_prep_stats["samples_used"],
            val_prep_stats["pool_total"],
            val_prep_stats["loaded_ok"],
            json.dumps(val_prep_stats["skipped_by_reason"], sort_keys=True),
            val_split_hash[:12],
        )

        if len(prepared) < req.min_samples:
            resp = TrainTupiModelResponse(
                status="skipped",
                samples_used=0,
                epochs_completed=0,
                initial_loss=None,
                final_loss=None,
                train_loss=None,
                val_loss=None,
                val_samples=len(prepared_val),
                tier_counts=tier_counts,
                checkpoint_path=None,
                device=str(device),
                elapsed_sec=round(time.perf_counter() - t0, 4),
                detail="Insufficient decodable approved samples",
            )
            self._last_run = resp.model_dump()
            return resp

        target_epochs = 4 if (req.epochs == 3 and len(prepared) < 1500) else req.epochs
        param_groups = build_param_groups(model, req, freeze)
        trainable_params = [p for g in param_groups for p in g["params"]]
        weight_decay = float(getattr(req, "weight_decay", 0.0) or 0.0)
        lr_scale = float(getattr(req, "lr_scale", 1.0) or 1.0)
        adamw_kwargs: dict[str, Any] = {}
        if weight_decay > 0.0:
            adamw_kwargs["weight_decay"] = weight_decay
        optimizer = torch.optim.AdamW(param_groups, **adamw_kwargs)
        scheduler = (
            torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=max(1, target_epochs))
            if hasattr(torch.optim, "lr_scheduler")
            else None
        )
        model.train()

        initial_loss: Optional[float] = None
        final_loss: Optional[float] = None
        val_loss: Optional[float] = None
        epochs_completed = 0
        grad_accum = max(1, req.grad_accum_steps)

        try:
            for epoch_idx in range(target_epochs):
                epoch_items = shuffled_epoch(prepared, req.shuffle_seed, epoch_idx)
                batches = [
                    epoch_items[i : i + req.batch_size]
                    for i in range(0, len(epoch_items), req.batch_size)
                ]
                epoch_losses: list[float] = []
                optimizer.zero_grad(set_to_none=True)
                for b_idx, batch in enumerate(batches):
                    preds: list[torch.Tensor] = []
                    tgts: list[torch.Tensor] = []
                    weights_list: list[float] = []
                    for text_input, target_wav, _is_real, weight in batch:
                        inputs = tokenizer(text_input, return_tensors="pt")
                        inputs = {k: v.to(device) for k, v in inputs.items()}
                        outputs = model(**inputs)
                        pred_wav = outputs.waveform.squeeze(0).float()
                        tgt_wav = target_wav.to(device=device, dtype=torch.float32)
                        if getattr(pred_wav, "requires_grad", True):
                            preds.append(pred_wav)
                            tgts.append(tgt_wav)
                            weights_list.append(weight)

                    if not preds:
                        continue
                    if hasattr(torch, "stack") and hasattr(preds[0], "shape"):
                        max_len = max(max(p.shape[0] for p in preds), max(t.shape[0] for t in tgts), 2048)
                        pred_batch = torch.stack([torch.nn.functional.pad(p, (0, max_len - p.shape[0])) for p in preds])
                        tgt_batch = torch.stack([torch.nn.functional.pad(t, (0, max_len - t.shape[0])) for t in tgts])
                        per_item = _multires_stft_loss(pred_batch, tgt_batch, torch, reduction="none")
                        w_tensor = torch.tensor(weights_list, device=device, dtype=per_item.dtype)
                        finite_mask = torch.isfinite(per_item)
                        if finite_mask.any():
                            loss = weighted_mean_loss(per_item[finite_mask], w_tensor[finite_mask], torch)
                        else:
                            loss = None
                    else:
                        loss = _multires_stft_loss(preds[0], tgts[0], torch)
                    if loss is not None and getattr(loss, "requires_grad", True) and torch.isfinite(loss):
                        (loss / float(grad_accum)).backward()
                        loss_val = float(loss.detach().cpu().item())
                        epoch_losses.append(loss_val)
                        if initial_loss is None:
                            initial_loss = round(loss_val, 6)

                    is_step_boundary = ((b_idx + 1) % grad_accum == 0) or (b_idx + 1 == len(batches))
                    if is_step_boundary and epoch_losses:
                        torch.nn.utils.clip_grad_norm_(trainable_params, 1.0)
                        optimizer.step()
                        optimizer.zero_grad(set_to_none=True)

                if epoch_losses:
                    final_loss = round(sum(epoch_losses) / len(epoch_losses), 6)
                if scheduler is not None:
                    scheduler.step()
                epochs_completed += 1

            if prepared_val:
                val_loss = self._evaluate_prepared_val_loss(
                    model,
                    tokenizer,
                    prepared_val,
                    device,
                    torch,
                    master_val=bool(getattr(req, "master_val_audio", False)),
                )
        finally:
            model.eval()
            for param in model.parameters():
                param.requires_grad_(False)

        fp_note = "fp32_safe_fallback_from_fp16" if req.use_fp16 else "fp32"
        ckpt_payload = {
            "state_dict": {k: v.detach().cpu() for k, v in model.state_dict().items()},
            "meta": {
                "mode": mode,
                "pool_total": train_prep_stats["pool_total"],
                "loaded_ok": train_prep_stats["loaded_ok"],
                "skipped_by_reason": train_prep_stats["skipped_by_reason"],
                "samples_used": len(prepared),
                "val_samples": len(prepared_val),
                "val_split_hash": val_split_hash,
                "tier_counts": tier_counts,
                "epochs_completed": epochs_completed,
                "encoder_lr": req.encoder_lr,
                "decoder_lr": req.decoder_lr,
                "lr_scale": lr_scale,
                "weight_decay": weight_decay,
                "include_tiers": req.include_tiers,
                "master_val_audio": bool(getattr(req, "master_val_audio", False)),
                "freeze_text_and_duration": freeze,
                "precision": fp_note,
                "initial_loss": initial_loss,
                "final_loss": final_loss,
                "train_loss": final_loss,
                "val_loss": val_loss,
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
        }
        state_filename = (
            "train_state_studio_v2.json"
            if "studio_v2" in (req.checkpoint_name or "")
            or "studio_v2" in (req.best_checkpoint_name or "")
            else "train_state.json"
        )
        state_path = self.checkpoints_dir / state_filename
        prev_best: Optional[float] = None
        if state_path.is_file():
            try:
                _prev_data = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(_prev_data.get("best_val_loss"), (int, float)):
                    prev_best = float(_prev_data["best_val_loss"])
            except Exception:
                prev_best = None
        promoted = _should_promote_checkpoint(val_loss, len(prepared_val), state_path)
        _write_train_state(
            state_path,
            {
                "val_samples": len(prepared_val),
                "val_split_hash": val_split_hash,
            },
        )
        if promoted:
            cand_path = self.checkpoints_dir / "tupi_vits_candidate.pt"
            torch.save(ckpt_payload, cand_path)
            os.replace(cand_path, ckpt_path)
            if req.best_checkpoint_name:
                best_ckpt_path = self.checkpoints_dir / req.best_checkpoint_name
                is_new_best = (
                    not best_ckpt_path.is_file()
                    or (val_loss is not None and (prev_best is None or float(val_loss) <= prev_best))
                )
                if is_new_best:
                    best_cand = self.checkpoints_dir / f".tmp_{req.best_checkpoint_name}"
                    torch.save(ckpt_payload, best_cand)
                    os.replace(best_cand, best_ckpt_path)
            self._latest_checkpoint = ckpt_path
            self._checkpoint_loaded = True
            detail_msg = f"VITS fine-tuning completed ({fp_note})"
        else:
            detail_msg = f"TRAIN_REJECTED: val_loss regressed ({val_loss})"

        # Hot-reload checkpoint into live MMS engine if available; revert in-memory weights if rejected
        if mms_engine is not None:
            restore_target = ckpt_path if ckpt_path.is_file() else (
                self.checkpoints_dir / req.best_checkpoint_name if req.best_checkpoint_name else None
            )
            if promoted:
                if hasattr(mms_engine, "load_checkpoint"):
                    mms_engine.load_checkpoint(ckpt_path)
                else:
                    live_model = getattr(mms_engine, "_model", None)
                    if live_model is not None:
                        live_model.load_state_dict(ckpt_payload["state_dict"], strict=False)
                    if hasattr(mms_engine, "_checkpoint_loaded"):
                        mms_engine._checkpoint_loaded = True
            elif restore_target is not None and restore_target.is_file():
                if hasattr(mms_engine, "load_checkpoint"):
                    mms_engine.load_checkpoint(restore_target)
                else:
                    live_model = getattr(mms_engine, "_model", None)
                    if live_model is not None:
                        restored = torch.load(restore_target, map_location=device)
                        if isinstance(restored, dict) and isinstance(restored.get("state_dict"), dict):
                            live_model.load_state_dict(restored["state_dict"], strict=False)
        self._checkpoint_loaded = True

        if torch.cuda.is_available():
            torch.cuda.empty_cache()

        resp = TrainTupiModelResponse(
            status="completed",
            samples_used=len(prepared),
            epochs_completed=epochs_completed,
            initial_loss=initial_loss,
            final_loss=final_loss,
            train_loss=final_loss,
            val_loss=val_loss,
            val_samples=len(prepared_val),
            tier_counts=tier_counts,
            checkpoint_path=str(ckpt_path),
            device=str(device),
            elapsed_sec=round(time.perf_counter() - t0, 4),
            detail=detail_msg,
            promoted=promoted,
            skipped_by_reason=dict(train_prep_stats["skipped_by_reason"]),
        )
        self._last_run = resp.model_dump()
        return resp

    @staticmethod
    def _evaluate_prepared_val_loss(
        model: Any,
        tokenizer: Any,
        prepared_val: list[tuple[str, Any, bool, float]],
        device: Any,
        torch_mod: Any,
        *,
        master_val: bool = False,
    ) -> Optional[float]:
        """Compute deterministic mean multi-res STFT validation loss on prepared hold-out items."""
        if not prepared_val:
            return None
        model.eval()
        val_losses: list[float] = []
        with torch_mod.no_grad():
            for text_input, target_wav, _is_real, _weight in prepared_val:
                inputs = tokenizer(text_input, return_tensors="pt")
                inputs = {k: v.to(device) for k, v in inputs.items()}
                outputs = model(**inputs)
                pred_wav = outputs.waveform.squeeze(0).float()
                tgt_wav = target_wav.to(device=device, dtype=torch_mod.float32)
                if master_val:
                    pred_np = _master_waveform_16k(pred_wav.detach().cpu().numpy(), sample_rate=16000)
                    tgt_np = _master_waveform_16k(tgt_wav.detach().cpu().numpy(), sample_rate=16000)
                    pred_wav = torch_mod.from_numpy(pred_np).to(device=device, dtype=torch_mod.float32)
                    tgt_wav = torch_mod.from_numpy(tgt_np).to(device=device, dtype=torch_mod.float32)
                v_loss = _multires_stft_loss(pred_wav, tgt_wav, torch_mod, reduction="mean")
                if torch_mod.isfinite(v_loss):
                    val_losses.append(float(v_loss.detach().cpu().item()))
        if not val_losses:
            return None
        return round(sum(val_losses) / len(val_losses), 6)

    def evaluate_val_holdout(
        self,
        req: Optional[TrainTupiModelRequest] = None,
        *,
        checkpoint_name: Optional[str] = None,
        checkpoint_path: Optional[Path] = None,
        state_filename: str = "train_state_studio_v2.json",
        engine_registry: Any = None,
        mode: str = "REAL",
    ) -> dict[str, Any]:
        """Eval-only pass over val_holdout that recalibrates train_state without modifying weights."""
        req = req or TrainTupiModelRequest()
        ckpt_path = (
            Path(checkpoint_path)
            if checkpoint_path is not None
            else self.resolve_checkpoint_path(checkpoint_name or req.checkpoint_name)
        )
        samples = self.list_samples()
        _train_items, val_items, _tier_counts = build_training_pool(samples, req)
        val_split_hash = compute_val_split_hash(val_items)

        val_loss: Optional[float] = None
        val_samples_count = len(val_items)

        if mode in ("TEST_MOCK", "LAB_SYNTH"):
            if val_items:
                val_loss = round(1.25 * (0.7 ** req.epochs) * 1.05, 4)
        else:
            import torch
            from transformers import AutoTokenizer, VitsModel

            device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
            mms_engine = None
            if engine_registry is not None:
                engines_map = getattr(engine_registry, "_engines", None)
                if isinstance(engines_map, dict):
                    mms_engine = engines_map.get("mms_grn_direct")

            model = getattr(mms_engine, "_model", None) if mms_engine is not None else None
            tokenizer = getattr(mms_engine, "_tokenizer", None) if mms_engine is not None else None
            if model is None or tokenizer is None:
                model_id = settings.model_mms_guarani
                tokenizer = AutoTokenizer.from_pretrained(model_id)
                model = VitsModel.from_pretrained(model_id).to(device)
            else:
                model = model.to(device)

            if ckpt_path.is_file():
                payload = torch.load(ckpt_path, map_location=device)
                if isinstance(payload, dict) and isinstance(payload.get("state_dict"), dict) and payload["state_dict"]:
                    model.load_state_dict(payload["state_dict"], strict=False)

            model.eval()
            for param in model.parameters():
                param.requires_grad_(False)

            prepared_val, val_stats = self._prepare_items_with_stats(val_items, torch)
            val_samples_count = len(prepared_val)
            logger.info(
                "Val hold-out evaluation: val_pool_total=%d val_loaded_ok=%d val_skipped_by_reason=%s val_split_hash=%s",
                val_stats["pool_total"],
                val_stats["loaded_ok"],
                json.dumps(val_stats["skipped_by_reason"], sort_keys=True),
                val_split_hash[:12],
            )
            if prepared_val:
                val_loss = self._evaluate_prepared_val_loss(
                    model,
                    tokenizer,
                    prepared_val,
                    device,
                    torch,
                    master_val=bool(getattr(req, "master_val_audio", False)),
                )

        recalibrated_at = datetime.now(timezone.utc).isoformat()
        state_path = self.checkpoints_dir / state_filename
        state_updates: dict[str, Any] = {
            "val_samples": val_samples_count,
            "val_split_hash": val_split_hash,
            "recalibrated_at": recalibrated_at,
        }
        if val_loss is not None:
            state_updates["best_val_loss"] = float(val_loss)
        merged_state = _write_train_state(state_path, state_updates)

        return {
            "status": "evaluated",
            "best_val_loss": merged_state.get("best_val_loss"),
            "val_loss": val_loss,
            "val_samples": val_samples_count,
            "val_split_hash": val_split_hash,
            "recalibrated_at": recalibrated_at,
            "state_path": str(state_path),
            "checkpoint_path": str(ckpt_path),
        }

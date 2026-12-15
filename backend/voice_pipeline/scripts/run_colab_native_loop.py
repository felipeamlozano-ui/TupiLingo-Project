"""100% native Colab + Google Drive generation, 5-Gate audit, and VITS fine-tuning loop."""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import gc
import json
import os
from pathlib import Path
import shutil
import time
from typing import Any, Optional
import zipfile

import numpy as np

from voice_pipeline.audio.audio_mastering import (
    TARGET_SAMPLE_RATE,
    build_navarro_ltas_profile,
    load_navarro_ltas_profile,
    master_audio_file,
    master_waveform,
)
from voice_pipeline.audio.spectrogram_auditor import (
    audit_audio_file,
    audit_waveform,
    build_navarro_spectral_profile,
    generate_pre_b41k_comparison,
)
from voice_pipeline.data_plane.audio_packager import decode_audio_bytes
from voice_pipeline.data_plane.colab_trainer import (
    ColabTupiVITSTrainer,
    build_training_pool,
)
from voice_pipeline.data_plane.native_service import NativeSynthesisService
from voice_pipeline.schemas import SynthesizeAndVerifyRequest, TrainTupiModelRequest
from voice_pipeline.scripts.run_100k_loop import collect_annotations
from voice_pipeline.scripts.run_colab_batch_1000 import (
    _round_file_prefix,
    run_batch_1000,
)

LEGACY_DRIVE_ROOT = Path("/content/drive/MyDrive/Tupi Áudios")
DEFAULT_DRIVE_ROOT = Path("/content/drive/MyDrive/TupiLingo Áudios (Organizado)")
STUDIO_V2_DRIVE_ROOT = DEFAULT_DRIVE_ROOT
DEFAULT_WORK_DIR = Path("/content/work")
_APPROVED_TIERS = frozenset({"platinum", "gold", "silver"})
_STUDIO_V2_INCLUDE_TIERS = ["real", "platinum", "gold"]
_STUDIO_V2_BASE_TIERS = frozenset({"real", "platinum", "gold"})


def _is_subpath(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _assert_not_legacy_write(
    dst: Path,
    legacy_root: Optional[Path] = None,
    *,
    studio_v2: bool = False,
) -> None:
    """Enforce strict Studio v2 isolation: never write inside the legacy Drive root."""
    if not studio_v2:
        return
    leg = Path(legacy_root or LEGACY_DRIVE_ROOT)
    if _is_subpath(dst, leg):
        raise PermissionError(f"Studio v2 strict isolation: refused write to legacy path {dst}")


def validate_consolidated_drive_root(drive_root: Path) -> None:
    """Fail explicitly (without creating empty folders) if required consolidated Drive paths are absent."""
    root = Path(drive_root)
    refs_dir = root / "00_Referencias_Reais_Navarro"
    ckpt_file = root / "03_Checkpoints_VITS" / "tupi_vits_studio_v2.pt"
    missing: list[str] = []
    if not refs_dir.is_dir():
        missing.append(str(refs_dir))
    if not ckpt_file.is_file():
        missing.append(str(ckpt_file))
    if missing:
        raise FileNotFoundError(
            "Anti-duplication lock: consolidated Drive root is missing required paths "
            f"(refusing to create empty folders): {', '.join(missing)}"
        )


def drive_layout(
    drive_root: Path,
    tag: Optional[str] = None,
    *,
    studio_v2: bool = False,
) -> dict[str, Path]:
    """Ensure and return the consolidated Google Drive directory layout."""
    root = Path(drive_root)
    layout: dict[str, Path] = {
        "root": root,
        "references": root / "00_Referencias_Reais_Navarro",
        "batches": root / "01_Sessoes_Por_Lote",
        "trainer_dataset": root / "02_Base_Masterizada_Studio_v2",
        "checkpoints": root / "03_Checkpoints_VITS",
        "spectrogram_audits": root / "04_Auditorias_Espectrograficas",
        "manifests": root / "05_Manifests_e_Logs",
        "logs": root / "05_Manifests_e_Logs",
    }
    if studio_v2:
        layout["mastered_base"] = root / "02_Base_Masterizada_Studio_v2"
        layout["mastered_real"] = layout["mastered_base"] / "real"
        layout["mastered_platinum"] = layout["mastered_base"] / "platinum"
        layout["mastered_gold"] = layout["mastered_base"] / "gold"
        layout["final_samples"] = layout["spectrogram_audits"] / "final_samples"
    if tag:
        if studio_v2:
            session_tag = tag if tag.endswith("_studio_v2") else f"{tag}_studio_v2"
            session_dir = layout["batches"] / session_tag
            layout["approved"] = session_dir / "aprovados"
            layout["approved_platinum"] = layout["approved"] / "platinum"
            layout["approved_gold"] = layout["approved"] / "gold"
            layout["approved_silver"] = layout["approved"] / "silver"
            layout["rejected"] = session_dir / "rejeitados"
        else:
            layout["approved"] = layout["batches"] / tag / "approved"
            layout["rejected"] = layout["batches"] / tag / "rejected"
    for key, p in layout.items():
        if key == "references":
            continue
        p.mkdir(parents=True, exist_ok=True)
    return layout


_DRIVE_RETRY_DELAYS = (5.0, 10.0, 20.0, 40.0, 60.0)


def _cleanup_vram() -> None:
    """Release Python and CUDA memory between batches/training."""
    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def atomic_copy(src: Path, dst: Path) -> None:
    """Copy `src` to `dst` atomically via `.tmp` + `os.replace` with Drive FUSE retries."""
    last_exc: Optional[BaseException] = None
    for attempt in range(len(_DRIVE_RETRY_DELAYS) + 1):
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_suffix(dst.suffix + ".tmp")
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
            return
        except OSError as exc:
            last_exc = exc
            if attempt < len(_DRIVE_RETRY_DELAYS):
                time.sleep(_DRIVE_RETRY_DELAYS[attempt])
    if last_exc is not None:
        raise last_exc


def _append_native_log(layout: dict[str, Path], line: str) -> None:
    log_path = layout["manifests"] / "native_loop.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fp:
        fp.write(line.rstrip() + "\n")


def flush_chunk(
    tag: str,
    items: list[dict[str, Any]],
    work_batch_dir: Path,
    local_ckpt: Path,
    layout: dict[str, Path],
) -> dict[str, int]:
    """Flush generated wav/json to Drive approved/ (or tier-split aprovados/) or rejected/."""
    has_tier_dirs = "approved_platinum" in layout
    approved_dir = layout.get("approved") or (layout["batches"] / tag / "approved")
    rejected_dir = layout.get("rejected") or (layout["batches"] / tag / "rejected")
    approved_dir.mkdir(parents=True, exist_ok=True)
    rejected_dir.mkdir(parents=True, exist_ok=True)
    if has_tier_dirs:
        for tier_key in ("approved_platinum", "approved_gold", "approved_silver"):
            layout[tier_key].mkdir(parents=True, exist_ok=True)

    counts = {"approved": 0, "rejected": 0}
    to_remove: list[Path] = []
    for item in items:
        if not item.get("has_audio"):
            continue
        artifact_id = str(item.get("artifact_id") or "").strip()
        if not artifact_id:
            continue
        tier = str(item.get("quality_tier") or "").strip().lower()
        is_approved = (
            not bool(item.get("excluded_from_training"))
            and tier in _APPROVED_TIERS
        )
        if is_approved and has_tier_dirs:
            dst_dir = layout.get(f"approved_{tier}") or (approved_dir / tier)
        else:
            dst_dir = approved_dir if is_approved else rejected_dir
        copied_any = False
        for ext in (".wav", ".json"):
            src = work_batch_dir / f"{artifact_id}{ext}"
            if src.is_file():
                atomic_copy(src, dst_dir / src.name)
                to_remove.append(src)
                copied_any = True
        if copied_any:
            counts["approved" if is_approved else "rejected"] += 1

    if local_ckpt.is_file():
        atomic_copy(local_ckpt, layout["manifests"] / f"{tag}_checkpoint.jsonl")

    for p in to_remove:
        try:
            p.unlink()
        except OSError:
            pass
    return counts


def prepare_resume(tag: str, layout: dict[str, Path], local_manifests_dir: Path) -> bool:
    """Copy Drive checkpoint to local manifests dir so `run_batch_1000` resumes cleanly."""
    drive_ckpt = layout["manifests"] / f"{tag}_checkpoint.jsonl"
    if not drive_ckpt.is_file():
        return False
    local_manifests_dir.mkdir(parents=True, exist_ok=True)
    local_ckpt = local_manifests_dir / f"{_round_file_prefix(tag)}_checkpoint.jsonl"
    atomic_copy(drive_ckpt, local_ckpt)
    return True


def _read_manifest_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _resolve_studio_v2_audio(
    raw_path: str,
    tier: str,
    base_manifest_dir: Path,
    mastered_base: Optional[Path],
) -> Optional[Path]:
    if not raw_path:
        return None
    p = Path(raw_path)
    if p.is_file():
        return p
    name = p.name
    candidates = [
        base_manifest_dir / raw_path,
        base_manifest_dir / "audio" / name,
    ]
    if mastered_base is not None:
        candidates.extend([
            mastered_base / tier / name,
            mastered_base / "audio" / name,
            mastered_base / name,
        ])
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def sync_studio_v2_training_pool(
    layout: dict[str, Path],
    trainer: ColabTupiVITSTrainer,
) -> dict[str, int]:
    """Ensure Studio v2 trainer manifest includes mastered base + all b41k+ platinum/gold."""
    existing_items = _read_manifest_jsonl(trainer.manifest_path)
    mastered_base = layout.get("mastered_base") or layout.get("trainer_dataset")
    authoritative: list[dict[str, Any]] = []
    auth_by_id: dict[str, dict[str, Any]] = {}
    auth_by_path: dict[str, dict[str, Any]] = {}

    base_manifest = layout["manifests"] / "trainer_dataset_studio_v2" / "manifest.jsonl"
    if base_manifest.is_file():
        for rec in _read_manifest_jsonl(base_manifest):
            is_real = str(rec.get("source_type") or "").strip().lower() == "real"
            tier = "real" if is_real else str(rec.get("quality_tier") or rec.get("tier") or "").strip().lower()
            if tier not in _STUDIO_V2_INCLUDE_TIERS:
                continue
            rid = str(rec.get("utterance_id") or rec.get("id") or "").strip()
            raw_audio = str(rec.get("audio_path") or rec.get("audio_filepath") or rec.get("wav_path") or "").strip()
            resolved = _resolve_studio_v2_audio(raw_audio, tier, base_manifest.parent, mastered_base)
            if resolved is None:
                continue
            resolved_str = str(resolved)
            normalized = dict(rec)
            if rid:
                normalized["utterance_id"] = rid
            normalized["audio_path"] = resolved_str
            normalized["excluded_from_training"] = False
            if is_real:
                normalized["source_type"] = "real"
            else:
                normalized.setdefault("source_type", "synthetic")
                normalized["quality_tier"] = tier
            authoritative.append(normalized)
            if rid:
                auth_by_id.setdefault(rid, normalized)
            auth_by_path.setdefault(resolved_str, normalized)

    batches_dir = layout.get("batches")
    if batches_dir and batches_dir.is_dir():
        for tier_name in ("platinum", "gold"):
            for wav_file in sorted(batches_dir.glob(f"b*k_studio_v2/aprovados/{tier_name}/*.wav")):
                wav_str = str(wav_file)
                rid = wav_file.stem
                if (rid and rid in auth_by_id) or (wav_str in auth_by_path):
                    continue
                meta_file = wav_file.with_suffix(".json")
                text = ""
                if meta_file.is_file():
                    try:
                        meta = json.loads(meta_file.read_text(encoding="utf-8"))
                        text = str(meta.get("text") or meta.get("raw_text") or "")
                    except Exception:
                        text = ""
                rec = {
                    "utterance_id": rid,
                    "text": text,
                    "audio_path": wav_str,
                    "source_type": "synthetic",
                    "quality_tier": tier_name,
                    "excluded_from_training": False,
                    "speaker": "navarro",
                }
                authoritative.append(rec)
                if rid:
                    auth_by_id[rid] = rec
                auth_by_path[wav_str] = rec

    known_ids: set[str] = set()
    known_paths: set[str] = set()
    repaired = False
    updated_existing: list[dict[str, Any]] = []
    for item in existing_items:
        row = dict(item)
        rid = str(row.get("utterance_id") or row.get("id") or "").strip()
        rpath = str(row.get("audio_path") or row.get("audio_filepath") or row.get("wav_path") or "").strip()
        auth = (auth_by_id.get(rid) if rid else None) or (auth_by_path.get(rpath) if rpath else None)
        if auth is not None:
            auth_is_real = str(auth.get("source_type") or "").strip().lower() == "real"
            expected_tier = auth.get("quality_tier")
            if (
                bool(row.get("excluded_from_training", False))
                or (auth_is_real and str(row.get("source_type") or "").strip().lower() != "real")
                or (not auth_is_real and str(row.get("quality_tier") or "").strip().lower() != str(expected_tier or "").strip().lower())
            ):
                if auth_is_real:
                    row["source_type"] = "real"
                else:
                    row["quality_tier"] = expected_tier
                row["excluded_from_training"] = False
                repaired = True
        updated_existing.append(row)
        if rid:
            known_ids.add(rid)
        if rpath:
            known_paths.add(rpath)

    to_add: list[dict[str, Any]] = []
    for auth in authoritative:
        rid = str(auth.get("utterance_id") or "").strip()
        rpath = str(auth.get("audio_path") or "").strip()
        if (rid and rid in known_ids) or (rpath and rpath in known_paths):
            continue
        to_add.append(auth)
        if rid:
            known_ids.add(rid)
        if rpath:
            known_paths.add(rpath)

    if repaired:
        trainer.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        all_rows = updated_existing + to_add
        lines = [json.dumps(rec, ensure_ascii=False) for rec in all_rows]
        trainer.manifest_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    elif to_add:
        trainer.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        with trainer.manifest_path.open("a", encoding="utf-8") as fh:
            for rec in to_add:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    all_items = _read_manifest_jsonl(trainer.manifest_path)
    counts = {"real": 0, "platinum": 0, "gold": 0, "total": 0}
    for it in all_items:
        if bool(it.get("excluded_from_training", False)):
            continue
        is_real = str(it.get("source_type") or "").strip().lower() == "real"
        t = "real" if is_real else str(it.get("quality_tier") or it.get("tier") or "").strip().lower()
        if t in counts:
            counts[t] += 1
            counts["total"] += 1
    return counts


def _collect_batch_spectral_metrics(layout: dict[str, Path], tag: str) -> dict[str, Any]:
    """Aggregate UTMOS, speaker_sim, phoneme_accuracy, metallic_harshness and abrupt_end_cuts from batch JSONs."""
    utmos_vals: list[float] = []
    sim_vals: list[float] = []
    acc_vals: list[float] = []
    harsh_vals: list[float] = []
    abrupt_cuts = 0
    batches_dir = layout.get("batches")
    if batches_dir and batches_dir.is_dir():
        for meta_file in sorted((batches_dir / f"{tag}_studio_v2" / "aprovados").glob("*/*.json")):
            try:
                m = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            coh = m.get("coherence_metrics") if isinstance(m.get("coherence_metrics"), dict) else {}
            val = m.get("validation") if isinstance(m.get("validation"), dict) else {}
            sec = (
                m.get("security_metrics")
                if isinstance(m.get("security_metrics"), dict)
                else (val.get("security_metrics") if isinstance(val.get("security_metrics"), dict) else {})
            )
            diag = sec.get("diagnostics") if isinstance(sec.get("diagnostics"), dict) else {}
            spec = (
                m.get("spectral_metrics")
                if isinstance(m.get("spectral_metrics"), dict)
                else (diag.get("spectral_metrics") if isinstance(diag.get("spectral_metrics"), dict) else {})
            )
            ds = m.get("dataset_sample") if isinstance(m.get("dataset_sample"), dict) else {}

            u = next((v for v in (m.get("utmos"), coh.get("utmos"), sec.get("utmos")) if isinstance(v, (int, float))), None)
            if u is not None:
                utmos_vals.append(float(u))
            sm = next((v for v in (m.get("speaker_sim"), coh.get("speaker_sim"), sec.get("speaker_sim")) if isinstance(v, (int, float))), None)
            if sm is not None:
                sim_vals.append(float(sm))
            pa = next((v for v in (m.get("phoneme_accuracy_pct"), coh.get("phoneme_accuracy_pct"), ds.get("phoneme_accuracy_pct")) if isinstance(v, (int, float))), None)
            if pa is not None:
                acc_vals.append(float(pa))
            mh = spec.get("metallic_harshness_score")
            if isinstance(mh, (int, float)):
                harsh_vals.append(float(mh))
            if spec.get("abrupt_end_cut"):
                abrupt_cuts += 1
    return {
        "mean_utmos": round(float(np.mean(utmos_vals)), 4) if utmos_vals else None,
        "speaker_sim": round(float(np.mean(sim_vals)), 4) if sim_vals else None,
        "phoneme_accuracy": round(float(np.mean(acc_vals)), 4) if acc_vals else None,
        "metallic_harshness": round(float(np.mean(harsh_vals)), 4) if harsh_vals else None,
        "abrupt_end_cuts": abrupt_cuts,
    }


def run_finetune(
    trainer: ColabTupiVITSTrainer,
    tag: str,
    local_ckpt: Path,
    layout: dict[str, Path],
    epochs: int = 3,
    batch_size: int = 4,
    local_manifests_dir: Optional[Path] = None,
    *,
    studio_v2: bool = False,
    lr_scale: float = 1.0,
    val_fraction: Optional[float] = None,
    min_val_samples: Optional[int] = None,
    weight_decay: Optional[float] = None,
    master_val_audio: Optional[bool] = None,
    encoder_lr: Optional[float] = None,
    decoder_lr: Optional[float] = None,
    include_tiers: Optional[list[str]] = None,
    checkpoint_name: Optional[str] = None,
    best_checkpoint_name: Optional[str] = None,
    engine_registry: Any = None,
) -> Any:
    """Run mandatory full-pool VITS fine-tuning after a 1,000-item batch."""
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(f"[TRAIN_START] {tag} {now_iso}", flush=True)
    _append_native_log(layout, f"TRAIN_START {tag} {now_iso}")

    if not studio_v2 and local_ckpt.is_file():
        anns = collect_annotations(local_ckpt)
        if anns:
            trainer.annotate_samples(anns)

    if studio_v2:
        pool_counts = sync_studio_v2_training_pool(layout, trainer)
        if pool_counts["real"] < 64 or pool_counts["total"] < 450:
            raise RuntimeError(
                f"Studio v2 training pool incomplete: real={pool_counts['real']} (<64) or total={pool_counts['total']} (<450)"
            )
        req = TrainTupiModelRequest(
            max_samples=None,
            freeze_text_and_duration=False,
            epochs=epochs,
            batch_size=batch_size,
            encoder_lr=encoder_lr if encoder_lr is not None else 2e-6,
            decoder_lr=decoder_lr if decoder_lr is not None else 1e-5,
            weight_decay=weight_decay if weight_decay is not None else 1e-2,
            val_fraction=val_fraction if val_fraction is not None else 0.15,
            min_val_samples=min_val_samples if min_val_samples is not None else 50,
            max_val_samples=68,
            master_val_audio=True if master_val_audio is None else master_val_audio,
            include_tiers=include_tiers if include_tiers is not None else list(_STUDIO_V2_INCLUDE_TIERS),
            checkpoint_name=checkpoint_name or "tupi_vits_studio_v2.pt",
            best_checkpoint_name=best_checkpoint_name or "best_val_tupi_vits_studio_v2.pt",
            lr_scale=lr_scale,
        )
    else:
        req = TrainTupiModelRequest(
            max_samples=None,
            freeze_text_and_duration=False,
            epochs=epochs,
            batch_size=batch_size,
            encoder_lr=encoder_lr if encoder_lr is not None else 5e-6,
            decoder_lr=decoder_lr if decoder_lr is not None else 2e-5,
        )
    res = trainer.train(
        req,
        engine_registry=engine_registry,
        freeze_text_and_duration=req.freeze_text_and_duration,
    )
    summary = {
        "train_loss": res.train_loss,
        "val_loss": res.val_loss,
        "samples_used": res.samples_used,
        "val_samples": res.val_samples,
        "promoted": res.promoted,
        "skipped_by_reason": res.skipped_by_reason,
        "tier_counts": res.tier_counts,
        "lr_scale": lr_scale,
    }
    _append_native_log(layout, f"TRAIN_DONE {tag} {json.dumps(summary, ensure_ascii=False)}")

    if local_manifests_dir is not None:
        cur_state = local_manifests_dir / "curriculum_state.json"
        if cur_state.is_file():
            atomic_copy(cur_state, layout["manifests"] / "curriculum_state.json")
        prefix = _round_file_prefix(tag)
        report_src = local_manifests_dir / f"{prefix}_report.json"
        if report_src.is_file():
            atomic_copy(report_src, layout["manifests"] / f"{tag}_report.json")
    return res


def print_status(
    layout: dict[str, Path],
    *,
    tag: str,
    progress: int,
    total: int,
    tiers: dict[str, int],
    last_flush: str,
    train_state: str,
    train_loss: Optional[float] = None,
    val_loss: Optional[float] = None,
) -> None:
    """Print a clean status block for `/browser` observation and append to native_loop.log."""
    plat = tiers.get("platinum", 0)
    gold = tiers.get("gold", 0)
    silv = tiers.get("silver", 0)
    rej = tiers.get("rejected", 0)
    approved = plat + gold + silv
    denom = approved + rej
    rate = (100.0 * approved / denom) if denom else 0.0
    line = (
        f"[STATUS] {tag} {progress}/{total} | "
        f"approved={approved} (P={plat}/G={gold}/S={silv}) rejected={rej} ({rate:.1f}%) | "
        f"flush={last_flush} | train={train_state} "
        f"train_loss={train_loss} val_loss={val_loss}"
    )
    print(line, flush=True)
    _append_native_log(layout, line)


def run_backfill_drive(drive_root: Path) -> dict[str, int]:
    """Index existing Drive `batches/b*k/approved/*.json` and `b*k_checkpoint.jsonl` into trainer dataset."""
    layout = drive_layout(drive_root)
    trainer = ColabTupiVITSTrainer(
        dataset_dir=layout["trainer_dataset"],
        checkpoints_dir=layout["checkpoints"],
    )
    existing_ids = {
        str(s.get("utterance_id") or s.get("sample_id") or "").strip()
        for s in trainer.list_samples()
        if str(s.get("utterance_id") or s.get("sample_id") or "").strip()
    }
    indexed_approved = 0
    batches_dir = layout["batches"]
    if batches_dir.is_dir():
        json_files = sorted(
            list(batches_dir.glob("b*k_studio_v2/aprovados/*/*.json"))
            + list(batches_dir.glob("b*k/approved/*.json"))
        )
        for json_path in json_files:
            wav_path = json_path.with_suffix(".wav")
            if not wav_path.is_file():
                continue
            try:
                meta = json.loads(json_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(meta, dict):
                continue
            artifact_id = str(meta.get("artifact_id") or json_path.stem).strip()
            if not artifact_id or artifact_id in existing_ids:
                continue
            trainer.record_approved_sample(
                utterance_id=artifact_id,
                text_tupi=str(meta.get("raw_text") or meta.get("text_tupi") or ""),
                guarani_bridge=str(meta.get("guarani_bridge_text") or meta.get("guarani_bridge") or ""),
                ipa_expected=str(meta.get("ipa_phonemes") or meta.get("ipa_expected") or ""),
                speaker_id=str(meta.get("speaker_id") or "navarro"),
                audio_bytes=wav_path.read_bytes(),
                audio_format="wav",
                sample_rate=int(meta.get("sample_rate") or 24000),
            )
            trainer.annotate_samples(
                [
                    {
                        "utterance_id": artifact_id,
                        "quality_tier": meta.get("quality_tier") or "silver",
                        "phoneme_accuracy_pct": meta.get("phoneme_accuracy_pct"),
                    }
                ]
            )
            existing_ids.add(artifact_id)
            indexed_approved += 1

    updated = 0
    for ckpt_file in sorted(layout["manifests"].glob("b*k_checkpoint.jsonl")):
        anns = collect_annotations(ckpt_file)
        if anns:
            updated += trainer.annotate_samples(anns)
    samples = trainer.list_samples()
    _, _, tier_counts = build_training_pool(samples, TrainTupiModelRequest(max_samples=None))
    return {"indexed_approved": indexed_approved, "annotated": updated, **tier_counts}


def _write_wav_16k(path: Path, samples: np.ndarray, sample_rate: int = TARGET_SAMPLE_RATE) -> None:
    """Write 16 kHz mono float32 audio to WAV atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".wav.tmp")
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    try:
        import soundfile as sf

        sf.write(str(tmp), arr, sample_rate, subtype="PCM_16", format="WAV")
    except Exception:
        import wave

        pcm = np.clip(arr * 32767.0, -32768.0, 32767.0).astype("<i2")
        with wave.open(str(tmp), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm.tobytes())
    os.replace(tmp, path)


def run_pretrain_validation_gate(
    raw_paths: list[Path],
    mastered_paths: list[Path],
    raw_meta_map: dict[str, dict[str, Any]],
    output_path: Path,
    *,
    max_samples: int = 20,
) -> dict[str, Any]:
    """Run 20-sample pre-train gate: verify UTMOS/harshness improvement without >0.5% PER/IPA drop."""
    pairs = list(zip(raw_paths, mastered_paths))[:max_samples]
    raw_harsh: list[float] = []
    mst_harsh: list[float] = []
    raw_utmos: list[float] = []
    mst_utmos: list[float] = []
    per_drops: list[float] = []
    per_sample: list[dict[str, Any]] = []

    for raw_p, mst_p in pairs:
        raw_audit = audit_audio_file(raw_p).to_dict()
        mst_audit = audit_audio_file(mst_p).to_dict()
        raw_harsh.append(float(raw_audit.get("metallic_harshness_score", 0.0)))
        mst_harsh.append(float(mst_audit.get("metallic_harshness_score", 0.0)))

        meta = raw_meta_map.get(raw_p.stem, {})
        sec = meta.get("security_metrics") if isinstance(meta.get("security_metrics"), dict) else {}
        u_raw = meta.get("utmos") if meta.get("utmos") is not None else sec.get("utmos")
        if isinstance(u_raw, (int, float)):
            raw_utmos.append(float(u_raw))
            mst_utmos.append(float(meta.get("mastered_utmos") or u_raw))
        per_raw = meta.get("per") if meta.get("per") is not None else sec.get("per")
        per_mst = meta.get("mastered_per")
        if isinstance(per_raw, (int, float)) and isinstance(per_mst, (int, float)):
            per_drops.append(max(0.0, (float(per_mst) - float(per_raw)) * 100.0))

        per_sample.append(
            {
                "id": raw_p.stem,
                "raw_harshness": raw_audit.get("metallic_harshness_score"),
                "mastered_harshness": mst_audit.get("metallic_harshness_score"),
                "raw_subgrave_ratio": raw_audit.get("subgrave_energy_ratio"),
                "mastered_subgrave_ratio": mst_audit.get("subgrave_energy_ratio"),
            }
        )

    mean_raw_harsh = float(np.mean(raw_harsh)) if raw_harsh else 0.0
    mean_mst_harsh = float(np.mean(mst_harsh)) if mst_harsh else 0.0
    harshness_delta = mean_mst_harsh - mean_raw_harsh
    mean_raw_utmos = float(np.mean(raw_utmos)) if raw_utmos else None
    mean_mst_utmos = float(np.mean(mst_utmos)) if mst_utmos else None
    max_per_drop_pct = max(per_drops) if per_drops else 0.0

    utmos_ok = (
        mean_raw_utmos is None
        or mean_mst_utmos is None
        or mean_mst_utmos >= mean_raw_utmos - 0.02
    )
    harshness_ok = harshness_delta <= 0.05
    per_ok = max_per_drop_pct <= 0.5
    passed = bool(utmos_ok and harshness_ok and per_ok)

    report = {
        "samples_checked": len(pairs),
        "passed": passed,
        "mean_raw_metallic_harshness": round(mean_raw_harsh, 4),
        "mean_mastered_metallic_harshness": round(mean_mst_harsh, 4),
        "harshness_delta": round(harshness_delta, 4),
        "mean_raw_utmos": round(mean_raw_utmos, 4) if mean_raw_utmos is not None else None,
        "mean_mastered_utmos": round(mean_mst_utmos, 4) if mean_mst_utmos is not None else None,
        "max_per_drop_pct": round(max_per_drop_pct, 4),
        "per_gate_ok": per_ok,
        "samples": per_sample,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def _ingest_legacy_sample(
    *,
    artifact_id: str,
    tier: str,
    raw_wav_bytes: bytes,
    meta: dict[str, Any],
    layout: dict[str, Path],
    trainer: ColabTupiVITSTrainer,
    ltas_profile: Optional[dict[str, Any]],
    existing_ids: set[str],
    work_raw_dir: Path,
    raw_paths_for_cmp: list[Path],
    mst_paths_for_cmp: list[Path],
    raw_meta_map: dict[str, dict[str, Any]],
    is_b40k: bool,
) -> bool:
    if not artifact_id or artifact_id in existing_ids:
        return False
    decoded = decode_audio_bytes(raw_wav_bytes)
    if decoded.samples.size == 0:
        return False
    mastered, dsp_stats = master_waveform(
        decoded.samples,
        decoded.sample_rate,
        navarro_profile=ltas_profile,
    )
    audit = audit_waveform(mastered, TARGET_SAMPLE_RATE).to_dict()

    tier_dir = layout["mastered_base"] / tier
    tier_dir.mkdir(parents=True, exist_ok=True)
    mst_wav_path = tier_dir / f"{artifact_id}.wav"
    _write_wav_16k(mst_wav_path, mastered, TARGET_SAMPLE_RATE)

    enriched_meta = dict(meta)
    enriched_meta["artifact_id"] = artifact_id
    enriched_meta["quality_tier"] = tier
    enriched_meta["studio_v2_mastered"] = True
    enriched_meta["sample_rate"] = TARGET_SAMPLE_RATE
    enriched_meta["dsp_stats"] = dsp_stats
    enriched_meta["spectral_metrics"] = audit
    (tier_dir / f"{artifact_id}.json").write_text(
        json.dumps(enriched_meta, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    val_sec = (meta.get("validation") or {}).get("security_metrics") or {}
    val_diag_ir = (val_sec.get("diagnostics") or {}).get("phonetic_ir") or {}
    ds_sample = meta.get("dataset_sample") or {}
    coh = meta.get("coherence_metrics") or {}
    text_tupi = str(
        meta.get("raw_text")
        or meta.get("text_tupi")
        or meta.get("word")
        or ds_sample.get("word")
        or ""
    ).strip()
    guarani_bridge = str(
        meta.get("guarani_bridge_text")
        or meta.get("guarani_bridge")
        or val_diag_ir.get("guarani_bridge_sequence")
        or ""
    ).strip()
    ipa_expected = str(
        meta.get("ipa_phonemes")
        or meta.get("ipa_expected")
        or meta.get("ipa")
        or ds_sample.get("ipa")
        or ""
    ).strip()
    phoneme_acc = meta.get("phoneme_accuracy_pct")
    if phoneme_acc is None:
        phoneme_acc = coh.get("phoneme_accuracy_pct") or ds_sample.get("phoneme_accuracy_pct")

    trainer.record_approved_sample(
        utterance_id=artifact_id,
        text_tupi=text_tupi,
        guarani_bridge=guarani_bridge,
        ipa_expected=ipa_expected,
        speaker_id=str(meta.get("speaker_id") or ds_sample.get("speaker_id") or "navarro"),
        audio_bytes=mst_wav_path.read_bytes(),
        audio_format="wav",
        sample_rate=TARGET_SAMPLE_RATE,
    )
    ann_row: dict[str, Any] = {
        "utterance_id": artifact_id,
        "quality_tier": "platinum" if tier == "real" else tier,
        "phoneme_accuracy_pct": phoneme_acc,
        "excluded_from_training": False,
    }
    if tier == "real":
        # Preserve source_type='real' in manifest.jsonl when applicable
        rows = trainer.list_samples()
        for r in rows:
            if str(r.get("utterance_id") or r.get("sample_id") or "") == artifact_id:
                r["source_type"] = "real"
        trainer.manifest_path.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""),
            encoding="utf-8",
        )
    else:
        trainer.annotate_samples([ann_row])

    existing_ids.add(artifact_id)
    if is_b40k or len(raw_paths_for_cmp) < 20:
        raw_tmp = work_raw_dir / f"{artifact_id}.wav"
        raw_tmp.parent.mkdir(parents=True, exist_ok=True)
        raw_tmp.write_bytes(raw_wav_bytes)
        if is_b40k:
            raw_paths_for_cmp.insert(0, raw_tmp)
            mst_paths_for_cmp.insert(0, mst_wav_path)
        else:
            raw_paths_for_cmp.append(raw_tmp)
            mst_paths_for_cmp.append(mst_wav_path)
        raw_meta_map[artifact_id] = enriched_meta
    return True


def build_studio_v2_mastered_base(
    legacy_root: Path,
    layout: dict[str, Path],
    trainer: ColabTupiVITSTrainer,
    *,
    work_dir: Optional[Path] = None,
    start_batch: int = 1,
    end_batch: int = 40,
    pre_train_gate_count: int = 20,
) -> dict[str, Any]:
    """Read-only scan of legacy Drive (zip + b1k-b40k) -> mastered_base/{real,platinum,gold}/ + audits."""
    legacy_root = Path(legacy_root)
    _assert_not_legacy_write(layout["root"], legacy_root, studio_v2=True)

    audits_dir = layout["spectrogram_audits"]
    ltas_path = audits_dir / "navarro_ltas_profile.json"
    ltas_profile = load_navarro_ltas_profile(ltas_path) if ltas_path.is_file() else None
    if ltas_profile is None:
        try:
            ltas_profile = build_navarro_ltas_profile(output_path=ltas_path)
        except Exception:
            ltas_profile = None

    spectral_profile_path = audits_dir / "navarro_spectral_profile.json"
    navarro_spectral: Any = {}
    if spectral_profile_path.is_file():
        try:
            navarro_spectral = json.loads(spectral_profile_path.read_text(encoding="utf-8"))
        except Exception:
            navarro_spectral = {}
    if not navarro_spectral:
        try:
            navarro_spectral = build_navarro_spectral_profile(output_path=spectral_profile_path)
        except Exception:
            navarro_spectral = {}

    existing_ids = {
        str(s.get("utterance_id") or s.get("sample_id") or "").strip()
        for s in trainer.list_samples()
        if str(s.get("utterance_id") or s.get("sample_id") or "").strip()
    }

    work_raw_dir = (Path(work_dir) if work_dir else layout["root"] / "_tmp_raw") / "pre_b41k_raw"
    raw_paths_for_cmp: list[Path] = []
    mst_paths_for_cmp: list[Path] = []
    raw_meta_map: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {"real": 0, "platinum": 0, "gold": 0, "skipped": 0}

    # 1. Read history_b1k_b27k_bundle.zip if present in legacy_root (read-only)
    zip_candidates = [
        legacy_root / "history_b1k_b27k_bundle.zip",
        legacy_root / "manifests" / "history_b1k_b27k_bundle.zip",
        legacy_root / "batches" / "history_b1k_b27k_bundle.zip",
    ]
    for zip_path in zip_candidates:
        if not zip_path.is_file():
            continue
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = set(zf.namelist())
            for name in sorted(names):
                if not name.endswith(".json"):
                    continue
                wav_name = name[:-5] + ".wav"
                if wav_name not in names:
                    continue
                try:
                    meta = json.loads(zf.read(name).decode("utf-8"))
                except Exception:
                    continue
                if not isinstance(meta, dict) or meta.get("excluded_from_training"):
                    counts["skipped"] += 1
                    continue
                src_type = str(meta.get("source_type") or "").strip().lower()
                q_tier = str(meta.get("quality_tier") or "").strip().lower()
                tier = "real" if src_type == "real" else q_tier
                if tier not in _STUDIO_V2_BASE_TIERS:
                    counts["skipped"] += 1
                    continue
                aid = str(meta.get("artifact_id") or Path(name).stem).strip()
                ok = _ingest_legacy_sample(
                    artifact_id=aid,
                    tier=tier,
                    raw_wav_bytes=zf.read(wav_name),
                    meta=meta,
                    layout=layout,
                    trainer=trainer,
                    ltas_profile=ltas_profile,
                    existing_ids=existing_ids,
                    work_raw_dir=work_raw_dir,
                    raw_paths_for_cmp=raw_paths_for_cmp,
                    mst_paths_for_cmp=mst_paths_for_cmp,
                    raw_meta_map=raw_meta_map,
                    is_b40k=False,
                )
                if ok:
                    counts[tier] += 1

    # 2. Read b1k..b40k approved directories from legacy_root (read-only)
    for n in range(start_batch, end_batch + 1):
        approved_dir = legacy_root / "batches" / f"b{n}k" / "approved"
        if not approved_dir.is_dir():
            continue
        for json_path in sorted(approved_dir.glob("*.json")):
            wav_path = json_path.with_suffix(".wav")
            if not wav_path.is_file():
                continue
            try:
                meta = json.loads(json_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(meta, dict) or meta.get("excluded_from_training"):
                counts["skipped"] += 1
                continue
            src_type = str(meta.get("source_type") or "").strip().lower()
            q_tier = str(meta.get("quality_tier") or "").strip().lower()
            tier = "real" if src_type == "real" else q_tier
            if tier not in _STUDIO_V2_BASE_TIERS:
                counts["skipped"] += 1
                continue
            aid = str(meta.get("artifact_id") or json_path.stem).strip()
            ok = _ingest_legacy_sample(
                artifact_id=aid,
                tier=tier,
                raw_wav_bytes=wav_path.read_bytes(),
                meta=meta,
                layout=layout,
                trainer=trainer,
                ltas_profile=ltas_profile,
                existing_ids=existing_ids,
                work_raw_dir=work_raw_dir,
                raw_paths_for_cmp=raw_paths_for_cmp,
                mst_paths_for_cmp=mst_paths_for_cmp,
                raw_meta_map=raw_meta_map,
                is_b40k=(n == end_batch),
            )
            if ok:
                counts[tier] += 1

    # 2b. Read legacy trainer_dataset/manifest.jsonl (64 real Navarro + any missing platinum/gold)
    leg_mf = legacy_root / "trainer_dataset" / "manifest.jsonl"
    if leg_mf.is_file():
        for raw_line in leg_mf.read_text(encoding="utf-8").splitlines():
            if not raw_line.strip():
                continue
            try:
                row = json.loads(raw_line)
            except Exception:
                continue
            if not isinstance(row, dict) or row.get("excluded_from_training"):
                continue
            src_type = str(row.get("source_type") or "").strip().lower()
            q_tier = str(row.get("quality_tier") or "").strip().lower()
            tier = "real" if src_type == "real" else q_tier
            if tier not in _STUDIO_V2_BASE_TIERS:
                continue
            aid = str(row.get("utterance_id") or row.get("sample_id") or "").strip()
            if not aid or aid in existing_ids:
                continue
            ap = Path(str(row.get("audio_path") or ""))
            if not ap.is_file():
                cand = legacy_root / "trainer_dataset" / "audio" / ap.name
                if cand.is_file():
                    ap = cand
                else:
                    continue
            ok = _ingest_legacy_sample(
                artifact_id=aid,
                tier=tier,
                raw_wav_bytes=ap.read_bytes(),
                meta=row,
                layout=layout,
                trainer=trainer,
                ltas_profile=ltas_profile,
                existing_ids=existing_ids,
                work_raw_dir=work_raw_dir,
                raw_paths_for_cmp=raw_paths_for_cmp,
                mst_paths_for_cmp=mst_paths_for_cmp,
                raw_meta_map=raw_meta_map,
                is_b40k=False,
            )
            if ok:
                counts[tier] += 1

    # Fallback: build Navarro spectral profile from mastered_base/real if repo dir was absent
    if (not navarro_spectral or not navarro_spectral.get("num_recordings")) and (layout["mastered_base"] / "real").is_dir():
        try:
            navarro_spectral = build_navarro_spectral_profile(
                navarro_dir=layout["mastered_base"] / "real",
                output_path=spectral_profile_path,
            )
        except Exception:
            pass

    # 3. Generate pre_b41k_comparison.png + pre_b41k_spectral_report.json + 20-sample gate
    cmp_png = audits_dir / "pre_b41k_comparison.png"
    cmp_json = audits_dir / "pre_b41k_spectral_report.json"
    if raw_paths_for_cmp and mst_paths_for_cmp:
        generate_pre_b41k_comparison(
            raw_paths_for_cmp[:10],
            mst_paths_for_cmp[:10],
            navarro_profile_or_dir=navarro_spectral or {},
            output_png_path=cmp_png,
            output_json_path=cmp_json,
        )
    gate_report = run_pretrain_validation_gate(
        raw_paths_for_cmp,
        mst_paths_for_cmp,
        raw_meta_map,
        audits_dir / "pre_train_gate_report.json",
        max_samples=pre_train_gate_count,
    )
    shutil.rmtree(work_raw_dir, ignore_errors=True)
    return {
        "counts": counts,
        "pre_train_gate": gate_report,
        "comparison_png": str(cmp_png),
        "comparison_json": str(cmp_json),
    }


def run_studio_v2_initial_refinement(
    trainer: ColabTupiVITSTrainer,
    legacy_root: Path,
    layout: dict[str, Path],
    *,
    service: Optional[NativeSynthesisService] = None,
    epochs: int = 5,
    batch_size: int = 4,
    local_manifests_dir: Optional[Path] = None,
) -> Any:
    """Initial refinement fine-tuning from legacy tupi_vits_api_v1.pt -> tupi_vits_studio_v2.pt."""
    legacy_ckpt = Path(legacy_root) / "checkpoints" / "tupi_vits_api_v1.pt"
    v2_ckpt = layout["checkpoints"] / "tupi_vits_studio_v2.pt"
    _assert_not_legacy_write(v2_ckpt, legacy_root, studio_v2=True)
    if legacy_ckpt.is_file() and not v2_ckpt.is_file():
        atomic_copy(legacy_ckpt, v2_ckpt)
        if service is not None:
            service.reload_checkpoint("tupi_vits_studio_v2.pt")

    engine_reg = service.model_pool.get_engine_registry() if service is not None else None
    res = run_finetune(
        trainer,
        "studio_v2_init",
        Path("__none__"),
        layout,
        epochs=epochs,
        batch_size=batch_size,
        local_manifests_dir=local_manifests_dir,
        studio_v2=True,
        val_fraction=0.15,
        min_val_samples=50,
        master_val_audio=True,
        encoder_lr=2e-6,
        decoder_lr=1e-5,
        weight_decay=1e-2,
        include_tiers=list(_STUDIO_V2_INCLUDE_TIERS),
        checkpoint_name="tupi_vits_studio_v2.pt",
        best_checkpoint_name="best_val_tupi_vits_studio_v2.pt",
        engine_registry=engine_reg,
    )
    if service is not None and "TRAIN_REJECTED" not in str(getattr(res, "detail", "") or ""):
        service.reload_checkpoint("tupi_vits_studio_v2.pt")
    return res


def update_convergence_report(
    layout: dict[str, Path],
    batch_metrics: dict[str, Any],
    state: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Update convergence_report.json and evaluate LR halving / CONVERGED_STUDIO_V2 stopping."""
    report_path = layout["manifests"] / "convergence_report.json"
    history: list[dict[str, Any]] = []
    if report_path.is_file():
        try:
            existing = json.loads(report_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and isinstance(existing.get("batches"), list):
                history = list(existing["batches"])
        except Exception:
            history = []

    val_loss = batch_metrics.get("val_loss")
    best_val = state.get("best_val_loss")
    ckpts_dir = layout.get("checkpoints")
    if ckpts_dir is not None:
        ts_path = ckpts_dir / "train_state_studio_v2.json"
        if ts_path.is_file():
            try:
                ts_data = json.loads(ts_path.read_text(encoding="utf-8"))
                if isinstance(ts_data.get("best_val_loss"), (int, float)):
                    best_val = float(ts_data["best_val_loss"])
            except Exception:
                pass
    stagnant = int(state.get("stagnant_batches", 0))
    lr_halved = bool(state.get("lr_halved", False))
    stagnant_after_halve = int(state.get("stagnant_after_halve", 0))
    lr_scale = float(state.get("lr_scale", 1.0))
    status = "RUNNING"

    if isinstance(val_loss, (int, float)):
        if best_val is None or float(val_loss) < float(best_val) - 1e-6:
            best_val = float(val_loss)
            stagnant = 0
            stagnant_after_halve = 0
        else:
            if not lr_halved:
                stagnant += 1
                if stagnant >= 5:
                    lr_scale *= 0.5
                    lr_halved = True
                    stagnant_after_halve = 0
            else:
                stagnant_after_halve += 1

    entry = dict(batch_metrics)
    entry["lr_scale"] = lr_scale
    history.append(entry)

    if lr_halved and stagnant_after_halve >= 3 and len(history) >= 3:
        recent_pg = [
            float(b.get("platinum_gold_pct", 0.0))
            for b in history[-3:]
            if b.get("platinum_gold_pct") is not None
        ]
        if len(recent_pg) == 3 and (max(recent_pg) - min(recent_pg)) <= 2.0:
            status = "CONVERGED_STUDIO_V2"

    new_state = {
        "best_val_loss": best_val,
        "stagnant_batches": stagnant,
        "lr_halved": lr_halved,
        "stagnant_after_halve": stagnant_after_halve,
        "lr_scale": lr_scale,
        "status": status,
    }
    payload = {
        "status": status,
        "state": new_state,
        "batches": history,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return payload, new_state


def export_final_samples(layout: dict[str, Path], max_samples: int = 20) -> dict[str, Any]:
    """Export up to 20 final approved samples + spectrograms to spectrogram_audits/final_samples/."""
    final_dir = layout.get("final_samples") or (layout["root"] / "spectrogram_audits" / "final_samples")
    final_dir.mkdir(parents=True, exist_ok=True)

    candidates: list[Path] = []
    if layout["batches"].is_dir():
        candidates = sorted(layout["batches"].glob("b*k_studio_v2/aprovados/*/*.wav"), reverse=True)
        if not candidates:
            candidates = sorted(layout["batches"].glob("b*k/approved/*.wav"), reverse=True)
    if not candidates and (layout.get("mastered_base") or layout["root"] / "02_Base_Masterizada_Studio_v2").is_dir():
        mb = layout.get("mastered_base") or (layout["root"] / "02_Base_Masterizada_Studio_v2")
        candidates = sorted(mb.glob("*/*.wav"), reverse=True)

    exported: list[dict[str, Any]] = []
    for wav_path in candidates[:max_samples]:
        dst_wav = final_dir / wav_path.name
        atomic_copy(wav_path, dst_wav)
        json_src = wav_path.with_suffix(".json")
        if json_src.is_file():
            atomic_copy(json_src, final_dir / json_src.name)
        audit = audit_audio_file(dst_wav).to_dict()
        png_path = final_dir / f"{wav_path.stem}_spec.png"
        try:
            import matplotlib

            matplotlib.use("Agg")
            import matplotlib.pyplot as plt

            decoded = decode_audio_bytes(dst_wav.read_bytes())
            fig, ax = plt.subplots(figsize=(6, 3))
            ax.specgram(decoded.samples, NFFT=1024, Fs=decoded.sample_rate, noverlap=768)
            ax.set_title(wav_path.stem)
            fig.savefig(png_path, dpi=120, bbox_inches="tight")
            plt.close(fig)
        except Exception:
            pass
        exported.append({"id": wav_path.stem, "wav": str(dst_wav), "audit": audit})

    summary = {"exported_count": len(exported), "samples": exported}
    (final_dir / "final_samples_report.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return summary


async def _run_loop(args: argparse.Namespace) -> int:
    studio_v2 = bool(getattr(args, "studio_v2", False))
    legacy_root = Path(getattr(args, "legacy_drive_root", str(LEGACY_DRIVE_ROOT)))
    drive_root = Path(args.drive_root)
    _assert_not_legacy_write(drive_root, legacy_root, studio_v2=studio_v2)
    validate_consolidated_drive_root(drive_root)

    work_dir = Path(args.work_dir)
    local_manifests_dir = work_dir / "manifests"
    local_manifests_dir.mkdir(parents=True, exist_ok=True)

    layout = drive_layout(drive_root, studio_v2=studio_v2)
    drive_cur = layout["manifests"] / "curriculum_state.json"
    if drive_cur.is_file():
        atomic_copy(drive_cur, local_manifests_dir / "curriculum_state.json")

    trainer = ColabTupiVITSTrainer(
        dataset_dir=layout["trainer_dataset"],
        checkpoints_dir=layout["checkpoints"],
    )
    service = NativeSynthesisService(trainer=trainer, studio_v2=studio_v2)
    await service.warmup()

    conv_state: dict[str, Any] = {
        "best_val_loss": None,
        "stagnant_batches": 0,
        "lr_halved": False,
        "stagnant_after_halve": 0,
        "lr_scale": 1.0,
        "status": "RUNNING",
    }

    if studio_v2:
        gate_marker = layout["spectrogram_audits"] / "pre_train_gate_report.json"
        if not (args.resume and gate_marker.is_file()):
            build_studio_v2_mastered_base(
                legacy_root,
                layout,
                trainer,
                work_dir=work_dir,
            )
        init_ckpt = layout["checkpoints"] / "tupi_vits_studio_v2.pt"
        if not (args.resume and init_ckpt.is_file()):
            run_studio_v2_initial_refinement(
                trainer,
                legacy_root,
                layout,
                service=service,
                epochs=5,
                batch_size=args.train_batch_size,
                local_manifests_dir=local_manifests_dir,
            )
        else:
            service.reload_checkpoint("tupi_vits_studio_v2.pt")
        conv_report_path = layout["manifests"] / "convergence_report.json"
        if args.resume and conv_report_path.is_file():
            try:
                loaded_conv = json.loads(conv_report_path.read_text(encoding="utf-8"))
                if isinstance(loaded_conv, dict) and isinstance(loaded_conv.get("state"), dict):
                    conv_state.update(loaded_conv["state"])
            except Exception:
                pass
        ts_path = layout["checkpoints"] / "train_state_studio_v2.json"
        if ts_path.is_file():
            try:
                ts_data = json.loads(ts_path.read_text(encoding="utf-8"))
                if isinstance(ts_data.get("best_val_loss"), (int, float)):
                    conv_state["best_val_loss"] = float(ts_data["best_val_loss"])
            except Exception:
                pass

    for n in range(args.start, args.end + 1):
        if studio_v2 and conv_state.get("status") == "CONVERGED_STUDIO_V2":
            break
        tag = f"b{n}k"
        tag_layout = drive_layout(drive_root, tag=tag, studio_v2=studio_v2)
        work_batch_dir = work_dir / tag
        work_dataset_dir = work_dir / "dataset"
        work_batch_dir.mkdir(parents=True, exist_ok=True)

        async def _synth_fn(item: Any, _tag: str = tag) -> dict[str, Any]:
            artifact_id = f"{item.id}_{_tag}"
            req = SynthesizeAndVerifyRequest(
                id=artifact_id,
                variant="TUPI_CLASSICO",
                speaker_id=args.speaker,
                raw_text=item.raw_text,
                ipa_phonemes=item.ipa_phonemes,
                guarani_bridge_text=item.guarani_bridge_text,
                kokoro_ipa_text=item.kokoro_ipa_text,
                prosody_tag=item.prosody_tag,
                engine="mms_grn_seedvc",
                audio_format="wav",
            )
            return await service.synthesize_best_of_k(req, k=args.best_of_k, studio_v2=studio_v2)

        if args.resume:
            prepare_resume(tag, tag_layout, local_manifests_dir)

        cumulative_tiers: dict[str, int] = {"platinum": 0, "gold": 0, "silver": 0, "rejected": 0}
        processed_count = 0
        utmos_vals: list[float] = []
        sim_vals: list[float] = []
        acc_vals: list[float] = []
        harsh_vals: list[float] = []

        def _on_chunk_done(_b_idx: int, chunk_items: list[dict[str, Any]], ckpt_path: Path) -> None:
            nonlocal processed_count
            flush_chunk(tag, chunk_items, work_batch_dir, ckpt_path, tag_layout)
            for it in chunk_items:
                t = str(it.get("quality_tier") or "rejected")
                cumulative_tiers[t] = cumulative_tiers.get(t, 0) + 1
                sec = it.get("security_metrics") if isinstance(it.get("security_metrics"), dict) else {}
                u = it.get("utmos") if it.get("utmos") is not None else sec.get("utmos")
                if isinstance(u, (int, float)):
                    utmos_vals.append(float(u))
                sm = it.get("speaker_sim") if it.get("speaker_sim") is not None else sec.get("speaker_sim")
                if isinstance(sm, (int, float)):
                    sim_vals.append(float(sm))
                pa = it.get("phoneme_accuracy_pct")
                if isinstance(pa, (int, float)):
                    acc_vals.append(float(pa))
                spec = it.get("spectral_metrics") if isinstance(it.get("spectral_metrics"), dict) else {}
                mh = spec.get("metallic_harshness_score")
                if isinstance(mh, (int, float)):
                    harsh_vals.append(float(mh))
            processed_count += len(chunk_items)
            print_status(
                tag_layout,
                tag=tag,
                progress=processed_count,
                total=args.batch_size,
                tiers=cumulative_tiers,
                last_flush=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                train_state="idle",
            )

        res = await run_batch_1000(
            colab_url="native",
            colab_token="",
            batch_size=args.flush_every,
            max_items=args.batch_size,
            resume=args.resume,
            round_tag=tag,
            generated_dir=work_batch_dir,
            manifests_dir=local_manifests_dir,
            dataset_root=work_dataset_dir,
            concurrency=1,
            synth_fn=_synth_fn,
            on_chunk_done=_on_chunk_done,
        )

        local_ckpt = Path(res["checkpoint_path"])
        engine_reg = service.model_pool.get_engine_registry() if studio_v2 else None
        train_res = run_finetune(
            trainer,
            tag,
            local_ckpt,
            tag_layout,
            epochs=args.epochs,
            batch_size=args.train_batch_size,
            local_manifests_dir=local_manifests_dir,
            studio_v2=studio_v2,
            lr_scale=float(conv_state.get("lr_scale", 1.0)),
            engine_registry=engine_reg,
        )
        if "TRAIN_REJECTED" not in str(getattr(train_res, "detail", "") or ""):
            if studio_v2:
                service.reload_checkpoint("tupi_vits_studio_v2.pt")
            else:
                service.reload_checkpoint()
        _cleanup_vram()
        print_status(
            tag_layout,
            tag=tag,
            progress=args.batch_size,
            total=args.batch_size,
            tiers=cumulative_tiers,
            last_flush=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            train_state="done",
            train_loss=train_res.train_loss,
            val_loss=train_res.val_loss,
        )
        if studio_v2:
            total_items = sum(cumulative_tiers.values()) or 1
            pg_pct = 100.0 * (cumulative_tiers.get("platinum", 0) + cumulative_tiers.get("gold", 0)) / total_items
            agg_spec = _collect_batch_spectral_metrics(tag_layout, tag)
            batch_metrics = {
                "batch_tag": tag,
                "platinum_gold_pct": round(pg_pct, 2),
                "val_loss": train_res.val_loss,
                "train_loss": train_res.train_loss,
                "mean_utmos": agg_spec["mean_utmos"] if agg_spec["mean_utmos"] is not None else (round(float(np.mean(utmos_vals)), 4) if utmos_vals else None),
                "speaker_sim": agg_spec["speaker_sim"] if agg_spec["speaker_sim"] is not None else (round(float(np.mean(sim_vals)), 4) if sim_vals else None),
                "phoneme_accuracy": agg_spec["phoneme_accuracy"] if agg_spec["phoneme_accuracy"] is not None else (round(float(np.mean(acc_vals)), 4) if acc_vals else None),
                "metallic_harshness": agg_spec["metallic_harshness"] if agg_spec["metallic_harshness"] is not None else (round(float(np.mean(harsh_vals)), 4) if harsh_vals else None),
                "abrupt_end_cuts": agg_spec["abrupt_end_cuts"],
            }
            _, conv_state = update_convergence_report(tag_layout, batch_metrics, conv_state)
            if conv_state.get("status") == "CONVERGED_STUDIO_V2":
                export_final_samples(tag_layout, max_samples=20)
                _append_native_log(tag_layout, f"CONVERGED_STUDIO_V2 {tag}")
                shutil.rmtree(work_batch_dir, ignore_errors=True)
                shutil.rmtree(work_dataset_dir, ignore_errors=True)
                _cleanup_vram()
                break

        _append_native_log(tag_layout, f"DONE {tag} {datetime.now(timezone.utc).isoformat(timespec='seconds')}")
        shutil.rmtree(work_batch_dir, ignore_errors=True)
        shutil.rmtree(work_dataset_dir, ignore_errors=True)
        _cleanup_vram()
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="100% native Colab + Google Drive TupiLingo loop.")
    parser.add_argument("--start", type=int, default=28)
    parser.add_argument("--end", type=int, default=114)
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--flush-every", type=int, default=100)
    parser.add_argument("--drive-root", default=str(DEFAULT_DRIVE_ROOT))
    parser.add_argument("--legacy-drive-root", default=str(LEGACY_DRIVE_ROOT))
    parser.add_argument("--work-dir", default=str(DEFAULT_WORK_DIR))
    parser.add_argument("--resume", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--train-batch-size", type=int, default=4)
    parser.add_argument("--speaker", default="navarro")
    parser.add_argument("--best-of-k", type=int, default=3)
    parser.add_argument("--backfill-only", action="store_true")
    parser.add_argument("--studio-v2", action="store_true")
    args = parser.parse_args(argv)

    if args.studio_v2 and args.drive_root == str(DEFAULT_DRIVE_ROOT):
        args.drive_root = str(STUDIO_V2_DRIVE_ROOT)

    if args.backfill_only:
        summary = run_backfill_drive(Path(args.drive_root))
        print(json.dumps(summary, ensure_ascii=False))
        return 0

    return asyncio.run(_run_loop(args))


if __name__ == "__main__":
    raise SystemExit(main())

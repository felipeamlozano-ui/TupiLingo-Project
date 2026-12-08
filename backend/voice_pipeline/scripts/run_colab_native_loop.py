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

DEFAULT_DRIVE_ROOT = Path("/content/drive/MyDrive/Tupi Áudios")
DEFAULT_WORK_DIR = Path("/content/work")
_APPROVED_TIERS = frozenset({"platinum", "gold", "silver"})


def drive_layout(drive_root: Path, tag: Optional[str] = None) -> dict[str, Path]:
    """Ensure and return the Google Drive directory layout."""
    root = Path(drive_root)
    layout: dict[str, Path] = {
        "root": root,
        "batches": root / "batches",
        "manifests": root / "manifests",
        "checkpoints": root / "checkpoints",
        "trainer_dataset": root / "trainer_dataset",
        "logs": root / "logs",
    }
    if tag:
        layout["approved"] = layout["batches"] / tag / "approved"
        layout["rejected"] = layout["batches"] / tag / "rejected"
    for p in layout.values():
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
    """Flush generated wav/json to Drive approved/ or rejected/ and clean local files."""
    approved_dir = layout["batches"] / tag / "approved"
    rejected_dir = layout["batches"] / tag / "rejected"
    approved_dir.mkdir(parents=True, exist_ok=True)
    rejected_dir.mkdir(parents=True, exist_ok=True)

    counts = {"approved": 0, "rejected": 0}
    to_remove: list[Path] = []
    for item in items:
        if not item.get("has_audio"):
            continue
        artifact_id = str(item.get("artifact_id") or "").strip()
        if not artifact_id:
            continue
        is_approved = (
            not bool(item.get("excluded_from_training"))
            and str(item.get("quality_tier") or "") in _APPROVED_TIERS
        )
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


def run_finetune(
    trainer: ColabTupiVITSTrainer,
    tag: str,
    local_ckpt: Path,
    layout: dict[str, Path],
    epochs: int = 3,
    batch_size: int = 4,
    local_manifests_dir: Optional[Path] = None,
) -> Any:
    """Run mandatory full-pool VITS fine-tuning after a 1,000-item batch."""
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(f"[TRAIN_START] {tag} {now_iso}", flush=True)
    _append_native_log(layout, f"TRAIN_START {tag} {now_iso}")

    if local_ckpt.is_file():
        anns = collect_annotations(local_ckpt)
        if anns:
            trainer.annotate_samples(anns)

    req = TrainTupiModelRequest(
        max_samples=None,
        freeze_text_and_duration=False,
        epochs=epochs,
        batch_size=batch_size,
        encoder_lr=5e-6,
        decoder_lr=2e-5,
    )
    res = trainer.train(req, freeze_text_and_duration=req.freeze_text_and_duration)
    summary = {
        "train_loss": res.train_loss,
        "val_loss": res.val_loss,
        "samples_used": res.samples_used,
        "val_samples": res.val_samples,
        "tier_counts": res.tier_counts,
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
        for json_path in sorted(batches_dir.glob("b*k/approved/*.json")):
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


async def _run_loop(args: argparse.Namespace) -> int:
    drive_root = Path(args.drive_root)
    work_dir = Path(args.work_dir)
    local_manifests_dir = work_dir / "manifests"
    local_manifests_dir.mkdir(parents=True, exist_ok=True)

    layout = drive_layout(drive_root)
    drive_cur = layout["manifests"] / "curriculum_state.json"
    if drive_cur.is_file():
        atomic_copy(drive_cur, local_manifests_dir / "curriculum_state.json")

    trainer = ColabTupiVITSTrainer(
        dataset_dir=layout["trainer_dataset"],
        checkpoints_dir=layout["checkpoints"],
    )
    service = NativeSynthesisService(trainer=trainer)
    await service.warmup()

    for n in range(args.start, args.end + 1):
        tag = f"b{n}k"
        tag_layout = drive_layout(drive_root, tag=tag)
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
            return await service.synthesize_best_of_k(req, k=args.best_of_k)

        if args.resume:
            prepare_resume(tag, tag_layout, local_manifests_dir)

        cumulative_tiers: dict[str, int] = {"platinum": 0, "gold": 0, "silver": 0, "rejected": 0}
        processed_count = 0

        def _on_chunk_done(_b_idx: int, chunk_items: list[dict[str, Any]], ckpt_path: Path) -> None:
            nonlocal processed_count
            flush_chunk(tag, chunk_items, work_batch_dir, ckpt_path, tag_layout)
            for it in chunk_items:
                t = str(it.get("quality_tier") or "rejected")
                cumulative_tiers[t] = cumulative_tiers.get(t, 0) + 1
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
        train_res = run_finetune(
            trainer,
            tag,
            local_ckpt,
            tag_layout,
            epochs=args.epochs,
            batch_size=args.train_batch_size,
            local_manifests_dir=local_manifests_dir,
        )
        if "TRAIN_REJECTED" not in str(getattr(train_res, "detail", "") or ""):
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
    parser.add_argument("--work-dir", default=str(DEFAULT_WORK_DIR))
    parser.add_argument("--resume", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--train-batch-size", type=int, default=4)
    parser.add_argument("--speaker", default="navarro")
    parser.add_argument("--best-of-k", type=int, default=3)
    parser.add_argument("--backfill-only", action="store_true")
    args = parser.parse_args(argv)

    if args.backfill_only:
        summary = run_backfill_drive(Path(args.drive_root))
        print(json.dumps(summary, ensure_ascii=False))
        return 0

    return asyncio.run(_run_loop(args))


if __name__ == "__main__":
    raise SystemExit(main())

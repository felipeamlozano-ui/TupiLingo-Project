"""Orchestrator loop for 100k synthetic audio generation + full-pool VITS fine-tuning."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Optional

import httpx

from voice_pipeline.data_plane.colab_trainer import build_training_pool
from voice_pipeline.schemas import SampleAnnotation, TrainTupiModelRequest

_VOICE_ROOT = Path(__file__).resolve().parents[1]
_MANIFESTS_DIR = _VOICE_ROOT / "data" / "dataset" / "manifests"
_LOOP_LOG = _MANIFESTS_DIR / "batch_100k_loop.log"


def collect_annotations(checkpoint_path: Path) -> list[SampleAnnotation]:
    """Read a batch_*_checkpoint.jsonl and build SampleAnnotation payloads."""
    if not checkpoint_path.is_file():
        return []
    out: list[SampleAnnotation] = []
    for raw_line in checkpoint_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except Exception:
            continue
        uid = str(row.get("artifact_id") or row.get("utterance_id") or "").strip()
        tier = str(row.get("quality_tier") or "rejected").strip().lower()
        if not uid or tier not in ("platinum", "gold", "silver", "rejected"):
            continue
        acc = row.get("phoneme_accuracy_pct")
        out.append(
            SampleAnnotation(
                utterance_id=uid,
                quality_tier=tier,  # type: ignore[arg-type]
                phoneme_accuracy_pct=float(acc) if isinstance(acc, (int, float)) else None,
                excluded_from_training=bool(row.get("excluded_from_training", tier == "rejected")),
            )
        )
    return out


def _post_annotations(colab_url: str, colab_token: str, annotations: list[SampleAnnotation]) -> int:
    if not annotations:
        return 0
    url = f"{colab_url.rstrip('/')}/annotate_samples"
    headers = {"X-Colab-Token": colab_token}
    total_updated = 0
    for i in range(0, len(annotations), 500):
        chunk = [a.model_dump() for a in annotations[i : i + 500]]
        resp = httpx.post(url, headers=headers, json={"items": chunk}, timeout=60.0)
        resp.raise_for_status()
        total_updated += int(resp.json().get("updated", 0))
    return total_updated


def _trigger_train(colab_url: str, colab_token: str) -> dict[str, Any]:
    url = f"{colab_url.rstrip('/')}/train_tupi_model"
    status_url = f"{colab_url.rstrip('/')}/train_status"
    headers = {"X-Colab-Token": colab_token}
    payload = {
        "max_samples": None,
        "freeze_text_and_duration": False,
        "epochs": 3,
        "batch_size": 4,
        "grad_accum_steps": 1,
        "encoder_lr": 5e-6,
        "decoder_lr": 2e-5,
    }
    try:
        resp = httpx.post(url, headers=headers, json=payload, timeout=900.0)
        resp.raise_for_status()
        return resp.json()
    except (httpx.ReadTimeout, httpx.RemoteProtocolError, httpx.ConnectError):
        deadline = time.time() + 1800.0
        while time.time() < deadline:
            time.sleep(10.0)
            try:
                st = httpx.get(status_url, headers=headers, timeout=30.0)
                if st.status_code == 200:
                    data = st.json()
                    last_run = data.get("last_run")
                    if isinstance(last_run, dict) and last_run.get("status") in ("completed", "skipped"):
                        return last_run
            except (httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError):
                continue
        raise TimeoutError("Timed out polling /train_status after /train_tupi_model disconnect")


def _append_log(line: str) -> None:
    _MANIFESTS_DIR.mkdir(parents=True, exist_ok=True)
    with _LOOP_LOG.open("a", encoding="utf-8") as fh:
        fh.write(line.rstrip() + "\n")


def run_backfill(colab_url: str, colab_token: str) -> int:
    total = 0
    for ckpt in sorted(_MANIFESTS_DIR.glob("batch_*_checkpoint.jsonl")):
        anns = collect_annotations(ckpt)
        if anns:
            total += _post_annotations(colab_url, colab_token, anns)
    return total


def run_dry_run_pool() -> dict[str, int]:
    samples: list[dict[str, Any]] = []
    real_manifest = _MANIFESTS_DIR / "torchaudio_train.jsonl"
    if real_manifest.is_file():
        for raw_line in real_manifest.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
                if isinstance(row, dict):
                    samples.append(row)
            except Exception:
                continue

    for ckpt in sorted(_MANIFESTS_DIR.glob("batch_*_checkpoint.jsonl")):
        for raw_line in ckpt.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if not isinstance(row, dict) or not row.get("has_audio"):
                continue
            row.setdefault("text_tupi", row.get("raw_text", ""))
            samples.append(row)

    _train_items, _val_items, counts = build_training_pool(samples, TrainTupiModelRequest())
    return counts


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="100k Tupi audio generation + full-pool VITS training loop.")
    parser.add_argument("--colab-url", default="http://127.0.0.1:9000")
    parser.add_argument("--colab-token", default="")
    parser.add_argument("--start", type=int, default=27)
    parser.add_argument("--end", type=int, default=114)
    parser.add_argument("--retries", type=int, default=5)
    parser.add_argument("--backfill-only", action="store_true")
    parser.add_argument("--dry-run-pool", action="store_true")
    args = parser.parse_args(argv)

    if args.dry_run_pool:
        counts = run_dry_run_pool()
        print(json.dumps(counts, ensure_ascii=False))
        return 0

    if args.backfill_only:
        updated = run_backfill(args.colab_url, args.colab_token)
        print(json.dumps({"backfill_updated": updated}))
        return 0

    for n in range(args.start, args.end + 1):
        tag = f"b{n}k"
        ok = False
        for _attempt in range(1, args.retries + 1):
            cmd = [
                sys.executable,
                "-m",
                "voice_pipeline.scripts.run_colab_batch_1000",
                "--colab-url",
                args.colab_url,
                "--colab-token",
                args.colab_token,
                "--round-tag",
                tag,
                "--max-items",
                "1000",
                "--resume",
            ]
            proc = subprocess.run(cmd, cwd=str(_VOICE_ROOT.parent))
            if proc.returncode == 0:
                ok = True
                break
            time.sleep(15.0)

        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if not ok:
            _append_log(f"ABORT {tag} after {args.retries} tries {now_iso}")
            return 1

        _append_log(f"DONE {tag} {now_iso}")
        anns = collect_annotations(_MANIFESTS_DIR / f"batch_{tag}_checkpoint.jsonl")
        _post_annotations(args.colab_url, args.colab_token, anns)
        train_res = _trigger_train(args.colab_url, args.colab_token)
        summary = {
            "train_loss": train_res.get("train_loss"),
            "val_loss": train_res.get("val_loss"),
            "samples_used": train_res.get("samples_used"),
            "val_samples": train_res.get("val_samples"),
            "tier_counts": train_res.get("tier_counts"),
        }
        _append_log(f"TRAIN_DONE {tag} {json.dumps(summary, ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

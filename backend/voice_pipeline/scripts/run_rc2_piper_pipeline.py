"""Orquestrador ponta a ponta da RC2 (mescla limpa + trava >=300 únicas + Piper + export ONNX + eval_pack_rc2).

Garantias:
1. Mescla `RC1_clean/manifest_clean.jsonl` + `RC2_prep/unseen_synth/manifest_unseen_approved.jsonl`
   via `prepare_rc2_dataset.py` (`mh <= 0.25/0.30`, `max_repeats=2`, `leak_assert == 0`).
2. **Trava de qualidade pré-treino**: aborta se o pool consolidado tiver `< 300` frases
   únicas ou qualquer sobreposição treino/val.
3. Dispara `OHF-Voice/piper1-gpl` em **primeiro plano** com `vocoder_warmstart_ckpt`
   (`es_ES-davefx-medium`), LR conservador (`--model.learning_rate`), `tee` para log e
   espelhamento atômico no Drive a cada 15 min (`06_Releases/RC2_final/piper_checkpoints/`).
4. Ao final, chama `export_rc2_onnx.py` (`fp32`, `fp16`, `mixed_int8`) e gera
   `eval_pack_rc2/` com **20 frases 100% inéditas e distintas** em `noise_scale = 0.45`,
   `noise_w = 0.6`.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

_BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from voice_pipeline.control_plane.g2p.rc2_tokens import (
    ENCODING_MODE,
    tokens_to_ids,
    tupi_text_to_tts_tokens,
)
from voice_pipeline.scripts.export_rc2_onnx import (
    DEFAULT_LENGTH_SCALE,
    DEFAULT_NOISE_SCALE,
    DEFAULT_NOISE_W,
    compute_acoustic_metrics,
    write_wav_16bit,
)
from voice_pipeline.scripts.prepare_rc2_dataset import (
    curate_rc2_records,
    write_jsonl,
    write_metadata_csv,
    write_tokens_txt,
)

MIN_UNIQUE_PHRASES_PRETRAIN = 300
MIRROR_INTERVAL_SEC = 900  # 15 min


def _mirror_checkpoints_loop(src_dir: Path, dst_dir: Path, stop_event: threading.Event) -> None:
    while not stop_event.wait(MIRROR_INTERVAL_SEC):
        _sync_dir_atomic(src_dir, dst_dir)


def _sync_dir_atomic(src_dir: Path, dst_dir: Path) -> None:
    if not src_dir.exists():
        return
    dst_dir.mkdir(parents=True, exist_ok=True)
    for item in src_dir.rglob("*.ckpt"):
        rel = item.relative_to(src_dir)
        dst = dst_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists() or item.stat().st_mtime > dst.stat().st_mtime:
            tmp = dst.with_suffix(dst.suffix + ".tmp")
            shutil.copy2(item, tmp)
            os.replace(tmp, dst)


def generate_eval_pack_rc2(
    onnx_models: dict[str, Path],
    val_items: list[dict[str, Any]],
    out_dir: Path,
    *,
    max_phrases: int = 20,
    noise_scale: float = DEFAULT_NOISE_SCALE,
    length_scale: float = DEFAULT_LENGTH_SCALE,
    noise_w: float = DEFAULT_NOISE_W,
) -> dict[str, Any]:
    """Gera `eval_pack_rc2/` com até 20 frases **100% únicas e distintas**."""
    import numpy as np
    import onnxruntime as ort

    seen: set[str] = set()
    eval_phrases: list[str] = []
    for r in val_items:
        k = str(r.get("holdout_key") or r.get("text_tupi", "")).strip().lower()
        if k and k not in seen:
            seen.add(k)
            eval_phrases.append(str(r["text_tupi"]))
        if len(eval_phrases) >= max_phrases:
            break

    out_dir.mkdir(parents=True, exist_ok=True)
    scales = np.array([noise_scale, length_scale, noise_w], dtype=np.float32)
    summary: dict[str, Any] = {
        "encoding_mode": ENCODING_MODE,
        "noise_scale": noise_scale,
        "noise_w": noise_w,
        "unique_eval_phrases": len(eval_phrases),
        "phrases": eval_phrases,
        "models": {},
    }

    for name, model_path in onnx_models.items():
        if not model_path.exists():
            continue
        sess = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
        stats_list = []
        for idx, text in enumerate(eval_phrases, 1):
            ids = tokens_to_ids(tupi_text_to_tts_tokens(text), add_bos_eos=True)
            t0 = time.time()
            out = sess.run(
                None,
                {
                    "input": np.array([ids], dtype=np.int64),
                    "input_lengths": np.array([len(ids)], dtype=np.int64),
                    "scales": scales,
                },
            )[0]
            dt = time.time() - t0
            m = compute_acoustic_metrics(out)
            m["inf_s"] = round(dt, 3)
            m["text_tupi"] = text
            stats_list.append(m)
            write_wav_16bit(out_dir / name / f"{idx:02d}.wav", out)
        summary["models"][name] = stats_list

    (out_dir / "eval_summary_rc2.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pipeline completo de treino + export + eval da RC2.")
    parser.add_argument("--rc1-manifest", required=True, help="06_Releases/RC1_clean/manifest_clean.jsonl")
    parser.add_argument("--unseen-manifest", required=True, help="06_Releases/RC2_prep/unseen_synth/manifest_unseen_approved.jsonl")
    parser.add_argument("--work-dir", default="/content/rc2_work/piper")
    parser.add_argument("--drive-release-dir", required=True, help="Ex.: .../06_Releases/RC2_final")
    parser.add_argument("--warmstart-ckpt", default="es_ES-davefx-medium.ckpt")
    parser.add_argument("--piper-repo", default="/content/piper1-gpl")
    parser.add_argument("--epochs", type=int, default=500)
    parser.add_argument("--learning-rate", type=float, default=1e-4, help="LR conservador para proteger HiFi-GAN no warmstart.")
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--min-unique", type=int, default=MIN_UNIQUE_PHRASES_PRETRAIN)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for p in (args.rc1_manifest, args.unseen_manifest):
        path = Path(p)
        if not path.exists():
            raise FileNotFoundError(f"Manifest ausente: {path}")
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            uid = str(r.get("utterance_id") or "")
            if uid and uid in seen_ids:
                continue
            if uid:
                seen_ids.add(uid)
            rows.append(r)

    train_items, val_items, audit = curate_rc2_records(
        rows,
        mh_cap=0.25,
        rare_mh_cap=0.30,
        max_repeats=2,
        val_fraction=0.10,
        min_val_unique=40,
        strict_leak_assert=True,
    )
    total_unique = audit["train_unique_texts"] + audit["val_unique_texts"]
    audit["pretrain_min_unique_required"] = args.min_unique
    audit["pretrain_gate_passed"] = total_unique >= args.min_unique and audit["text_overlap_train_val"] == 0

    work_dir = Path(args.work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    write_jsonl(work_dir / "train_clean.jsonl", train_items)
    write_jsonl(work_dir / "val_holdout_rc2.jsonl", val_items)
    write_tokens_txt(work_dir / "tokens.txt")
    write_metadata_csv(work_dir / "metadata_train.csv", train_items)
    write_metadata_csv(work_dir / "metadata_val.csv", val_items)
    (work_dir / "rc2_curation_audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")

    if not audit["pretrain_gate_passed"]:
        print(json.dumps({"status": "BLOCKED_BY_PRETRAIN_GATE", "audit": audit}, ensure_ascii=False, indent=2))
        return 2

    if args.dry_run:
        print(json.dumps({"status": "dry_run_ok", "audit": audit}, ensure_ascii=False, indent=2))
        return 0

    ckpt_dir = work_dir / "piper_checkpoints"
    drive_release_dir = Path(args.drive_release_dir)
    drive_ckpt_dir = drive_release_dir / "piper_checkpoints"
    ckpt_dir.mkdir(parents=True, exist_ok=True)

    stop_event = threading.Event()
    mirror_thread = threading.Thread(
        target=_mirror_checkpoints_loop,
        args=(ckpt_dir, drive_ckpt_dir, stop_event),
        daemon=True,
    )
    mirror_thread.start()

    try:
        train_cmd = [
            sys.executable,
            "-m",
            "piper.train",
            "--data.csv_path",
            str(work_dir / "metadata_train.csv"),
            "--data.validation_csv_path",
            str(work_dir / "metadata_val.csv"),
            "--data.batch_size",
            str(args.batch_size),
            "--model.learning_rate",
            str(args.learning_rate),
            "--trainer.max_epochs",
            str(args.epochs),
            "--trainer.default_root_dir",
            str(ckpt_dir),
            "--ckpt_path",
            str(args.warmstart_ckpt),
        ]
        log_path = work_dir / "piper_rc2_train.log"
        print("Executando:", " ".join(train_cmd), flush=True)
        with log_path.open("w", encoding="utf-8") as log_f:
            proc = subprocess.Popen(
                train_cmd,
                cwd=args.piper_repo,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                sys.stdout.write(line)
                log_f.write(line)
            rc = proc.wait()
            if rc != 0:
                raise RuntimeError(f"piper.train retornou código {rc}")
    finally:
        stop_event.set()
        mirror_thread.join(timeout=5)
        _sync_dir_atomic(ckpt_dir, drive_ckpt_dir)

    last_ckpt = sorted(ckpt_dir.rglob("*.ckpt"), key=lambda p: p.stat().st_mtime)[-1]
    onnx_dir = drive_release_dir / "onnx"
    subprocess.check_call(
        [
            sys.executable,
            str(Path(__file__).with_name("export_rc2_onnx.py")),
            "--ckpt",
            str(last_ckpt),
            "--out-dir",
            str(onnx_dir),
        ]
    )
    models = {
        "fp32": onnx_dir / "tupi_rc2_fp32.onnx",
        "fp16": onnx_dir / "tupi_rc2_fp16.onnx",
        "mixed_int8": onnx_dir / "tupi_rc2_mixed_int8.onnx",
    }
    generate_eval_pack_rc2(models, val_items, drive_release_dir / "eval_pack_rc2", max_phrases=20)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Sync a downloaded Google Drive batch (`b{N}k`) into local Dashboard directories."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
from typing import Optional

from voice_pipeline.scripts.run_colab_batch_1000 import (
    GENERATED_DIR,
    MANIFESTS_DIR,
    _round_file_prefix,
)


def sync_batch_from_drive(
    src_dir: Path,
    tag: str,
    *,
    generated_dir: Path = GENERATED_DIR,
    manifests_dir: Path = MANIFESTS_DIR,
) -> dict[str, int]:
    """Copy `approved/`, `rejected/`, and `b{N}k_checkpoint.jsonl` into local Dashboard paths."""
    src = Path(src_dir)
    generated_dir.mkdir(parents=True, exist_ok=True)
    manifests_dir.mkdir(parents=True, exist_ok=True)

    counts = {"approved_files": 0, "rejected_files": 0, "checkpoints": 0}
    approved_dirs = [
        src / "aprovados",
        src / "aprovados" / "platinum",
        src / "aprovados" / "gold",
        src / "aprovados" / "silver",
        src / "approved",
    ]
    for sub_dir in approved_dirs:
        if not sub_dir.is_dir():
            continue
        for f in sub_dir.iterdir():
            if f.is_file() and f.suffix.lower() in {".wav", ".json"}:
                shutil.copy2(f, generated_dir / f.name)
                counts["approved_files"] += 1

    for sub_dir in (src / "rejeitados", src / "rejected"):
        if not sub_dir.is_dir():
            continue
        for f in sub_dir.iterdir():
            if f.is_file() and f.suffix.lower() in {".wav", ".json"}:
                shutil.copy2(f, generated_dir / f.name)
                counts["rejected_files"] += 1

    ckpt_candidates = [
        src / f"{tag}_checkpoint.jsonl",
        src.parent.parent / "05_Manifests_e_Logs" / f"{tag}_checkpoint.jsonl",
        src.parent.parent / "05_Manifests_e_Logs" / f"{tag}_studio_v2_checkpoint.jsonl",
        src.parent.parent / "manifests" / f"{tag}_checkpoint.jsonl",
    ]
    for ckpt in ckpt_candidates:
        if ckpt.is_file():
            dst_ckpt = manifests_dir / f"{_round_file_prefix(tag)}_checkpoint.jsonl"
            shutil.copy2(ckpt, dst_ckpt)
            counts["checkpoints"] += 1
            break
    return counts


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Sync downloaded Google Drive batch to local Dashboard.")
    parser.add_argument("--src", required=True, help="Path to downloaded b{N}k folder")
    parser.add_argument("--tag", required=True, help="Batch tag, e.g. b28k")
    args = parser.parse_args(argv)
    res = sync_batch_from_drive(Path(args.src), args.tag)
    print(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

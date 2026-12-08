"""Idempotent sync of local real Navarro recordings, approved dataset, and manifests to Google Drive."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
from typing import Any, Optional

_VOICE_ROOT = Path(__file__).resolve().parent.parent


def _copy_if_changed(src: Path, dst: Path) -> bool:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file() and dst.stat().st_size == src.stat().st_size:
        return False
    shutil.copy2(src, dst)
    return True


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def sync_history_to_drive(
    dst_root: Path,
    *,
    voice_root: Path = _VOICE_ROOT,
) -> dict[str, int]:
    """Copy real recordings, approved_dataset, b1k-b27k checkpoints, and .pt to Drive."""
    dst = Path(dst_root)
    trainer_ds = dst / "trainer_dataset"
    trainer_audio = trainer_ds / "audio"
    manifests_dst = dst / "manifests"
    checkpoints_dst = dst / "checkpoints"
    trainer_audio.mkdir(parents=True, exist_ok=True)
    manifests_dst.mkdir(parents=True, exist_ok=True)
    checkpoints_dst.mkdir(parents=True, exist_ok=True)

    counts = {"real_copied": 0, "approved_copied": 0, "manifests_copied": 0, "checkpoint_copied": 0}

    existing_manifest = trainer_ds / "manifest.jsonl"
    by_id: dict[str, dict[str, Any]] = {}
    for row in _load_jsonl(existing_manifest):
        sid = str(row.get("sample_id") or "").strip()
        if sid:
            by_id[sid] = row

    real_dir = voice_root / "data" / "dataset" / "real" / "navarro"
    if real_dir.is_dir():
        for wav in sorted(real_dir.glob("*.wav")):
            if _copy_if_changed(wav, trainer_audio / wav.name):
                counts["real_copied"] += 1
            sid = f"real_{wav.stem}"
            text_tupi = wav.stem.replace("_", " ")
            by_id.setdefault(
                sid,
                {
                    "utterance_id": sid,
                    "sample_id": sid,
                    "raw_text": text_tupi,
                    "text_tupi": text_tupi,
                    "ipa_expected": "",
                    "guarani_bridge": "",
                    "source_type": "real",
                    "quality_tier": "real",
                    "excluded_from_training": False,
                    "audio_path": str(trainer_audio / wav.name),
                },
            )

    approved_ds = voice_root / "output_shards" / "approved_dataset"
    approved_audio = approved_ds / "audio"
    if approved_audio.is_dir():
        for f in sorted(approved_audio.iterdir()):
            if f.is_file() and _copy_if_changed(f, trainer_audio / f.name):
                counts["approved_copied"] += 1
    for row in _load_jsonl(approved_ds / "manifest.jsonl"):
        sid = str(row.get("sample_id") or "").strip()
        if sid and sid not in by_id:
            by_id[sid] = row

    lines = [json.dumps(v, ensure_ascii=False) for v in by_id.values()]
    existing_manifest.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    local_manifests = voice_root / "data" / "dataset" / "manifests"
    if local_manifests.is_dir():
        for ckpt in sorted(local_manifests.glob("batch_b*k_checkpoint.jsonl")):
            m = re.match(r"batch_(b\d+k)_checkpoint\.jsonl$", ckpt.name)
            dst_name = f"{m.group(1)}_checkpoint.jsonl" if m else ckpt.name
            if _copy_if_changed(ckpt, manifests_dst / dst_name):
                counts["manifests_copied"] += 1

    pt_src = voice_root / "output_shards" / "checkpoints" / "tupi_vits_api_v1.pt"
    if pt_src.is_file() and _copy_if_changed(pt_src, checkpoints_dst / pt_src.name):
        counts["checkpoint_copied"] += 1

    return counts


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Upload historical Tupi audio/manifests to Google Drive.")
    parser.add_argument("--dst", required=True, help="Target Google Drive 'Tupi Áudios' directory")
    args = parser.parse_args(argv)
    print(json.dumps(sync_history_to_drive(Path(args.dst)), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

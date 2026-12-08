"""Deploy backend/voice_pipeline to Google Colab T4 Data Plane over HTTPS /exec bridge."""

from __future__ import annotations

import argparse
import asyncio
import base64
import fnmatch
import hashlib
import io
import json
import shlex
import sys
import tarfile
import time
from pathlib import Path
from typing import Any

import httpx

from voice_pipeline.config import settings
from voice_pipeline.control_plane.colab_bridge_manager import ColabBridgeManager
from voice_pipeline.control_plane.g2p.fst_compiler import TupiG2PCompiler

EXCLUDED_DIRS = {
    "__pycache__",
    ".pytest_cache",
    ".rtx_ram_cache",
    "colab_snapshot",
    "data",
    "experiments",
    "output_shards",
    "reports",
    "tests",
}

EXCLUDED_FILE_PATTERNS = ("*.db*", "*.pyc")

RAW_CHUNK_BYTES = 48 * 1024  # 48 KB raw (~64 KB base64, safely under Linux 128 KB MAX_ARG_STRLEN)

LIGHTWEIGHT_PACKAGES: list[tuple[str, str]] = [
    ("pydantic_settings", "pydantic-settings"),
    ("aiosqlite", "aiosqlite"),
    ("httpx", "httpx"),
    ("multipart", "python-multipart"),
    ("munch", "munch"),
    ("yaml", "pyyaml"),
    ("phonemizer", "phonemizer"),
    ("onnxruntime", "onnxruntime"),
    ("speechbrain", "speechbrain"),
    ("pyloudnorm", "pyloudnorm"),
    ("einops", "einops"),
    ("silero_vad", "silero-vad"),
]


def _should_exclude(rel_path: Path) -> bool:
    for part in rel_path.parts:
        if part in EXCLUDED_DIRS:
            return True
    name = rel_path.name
    for pattern in EXCLUDED_FILE_PATTERNS:
        if fnmatch.fnmatch(name, pattern):
            return True
    return False


def build_voice_pipeline_tarball(source_dir: Path) -> bytes:
    """Step A: Build in-memory .tar.gz of backend/voice_pipeline/ including reference_speakers."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for path in sorted(source_dir.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(source_dir)
            if _should_exclude(rel):
                continue
            tar.add(path, arcname=rel.as_posix())
    return buf.getvalue()


def build_approved_dataset_tarball(source_dir: Path) -> tuple[bytes, int]:
    """Build in-memory .tar.gz of approved real+augmented Navarro WAVs and train manifest."""
    dataset_root = source_dir / "data" / "dataset"
    real_dir = dataset_root / "real" / "navarro"
    aug_dir = dataset_root / "augmented" / "navarro"
    synth_neural_dir = dataset_root / "synthetic" / "neural"
    generated_dir = source_dir / "data" / "generated"
    train_manifest = dataset_root / "manifests" / "torchaudio_train.jsonl"

    wav_map: dict[str, tuple[Path, str]] = {}
    for src_type, folder in (("real", real_dir), ("augmented", aug_dir)):
        if folder.is_dir():
            for wav_path in sorted(folder.glob("*.wav")):
                wav_map[wav_path.name] = (wav_path, src_type)

    g2p = TupiG2PCompiler()
    manifest_entries: list[dict[str, Any]] = []
    torchaudio_entries: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    if train_manifest.is_file():
        for raw_line in train_manifest.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if not isinstance(row, dict):
                continue
            filename = Path(str(row.get("audio_filepath", "")).replace("\\", "/")).name
            if filename not in wav_map or filename in seen_names:
                continue
            seen_names.add(filename)
            _, src_type = wav_map[filename]
            text_tupi = str(row.get("text") or row.get("text_tupi") or "").strip()
            ipa_expected = str(row.get("ipa") or row.get("ipa_expected") or "").strip()
            bridge = g2p.to_guarani_bridge(text_tupi, "TUPI_CLASSICO") if text_tupi else ""
            colab_audio_path = f"/content/tupilingo/artifacts/approved_dataset/audio/{filename}"
            manifest_entries.append(
                {
                    "utterance_id": Path(filename).stem,
                    "text_tupi": text_tupi,
                    "guarani_bridge": bridge or text_tupi,
                    "ipa_expected": ipa_expected,
                    "speaker_id": "navarro",
                    "source_type": src_type,
                    "split": row.get("split", "train"),
                    "audio_path": colab_audio_path,
                    "audio_format": "wav",
                    "sample_rate": int(row.get("sample_rate", 22050)),
                }
            )
            torchaudio_entries.append({**row, "audio_filepath": colab_audio_path, "speaker_id": "navarro"})

    # Also include approved synthetic_neural samples (gold/platinum/silver, never rejected)
    if synth_neural_dir.is_dir():
        for wav_path in sorted(synth_neural_dir.glob("*.wav")):
            filename = wav_path.name
            if filename in seen_names:
                continue
            stem = wav_path.stem
            meta: dict[str, Any] = {}
            for cand_json in (generated_dir / f"{stem}.json", dataset_root / "metadata" / f"{stem}.json"):
                if cand_json.is_file():
                    try:
                        meta = json.loads(cand_json.read_text(encoding="utf-8"))
                        break
                    except Exception:
                        continue
            tier = str(meta.get("quality_tier") or "").lower()
            excluded = bool(meta.get("excluded_from_training", False))
            status = str((meta.get("validation") or {}).get("final_status") or meta.get("phonetic_quality_status") or "")
            if excluded or tier == "rejected" or status == "rejected":
                continue
            if tier and tier not in ("gold", "platinum", "silver"):
                continue
            text_tupi = str(meta.get("word") or "").strip()
            ipa_expected = str(meta.get("ipa") or "").strip()
            if not text_tupi:
                continue
            seen_names.add(filename)
            wav_map[filename] = (wav_path, "synthetic_neural")
            bridge = g2p.to_guarani_bridge(text_tupi, "TUPI_CLASSICO")
            colab_audio_path = f"/content/tupilingo/artifacts/approved_dataset/audio/{filename}"
            sr = int(meta.get("sample_rate") or 24000)
            dur = float(meta.get("duration_sec") or meta.get("duration") or 0.0)
            manifest_entries.append(
                {
                    "utterance_id": stem,
                    "text_tupi": text_tupi,
                    "guarani_bridge": bridge or text_tupi,
                    "ipa_expected": ipa_expected,
                    "speaker_id": "navarro",
                    "source_type": "synthetic_neural",
                    "quality_tier": tier or "silver",
                    "split": "train",
                    "audio_path": colab_audio_path,
                    "audio_format": "wav",
                    "sample_rate": sr,
                }
            )
            torchaudio_entries.append(
                {
                    "audio_filepath": colab_audio_path,
                    "text": text_tupi,
                    "ipa": ipa_expected,
                    "duration": dur,
                    "sample_rate": sr,
                    "source_type": "synthetic_neural",
                    "quality_tier": tier or "silver",
                    "speaker_id": "navarro",
                }
            )

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for filename, (wav_path, _) in sorted(wav_map.items()):
            tar.add(wav_path, arcname=f"audio/{filename}")

        manifest_bytes = ("\n".join(json.dumps(e, ensure_ascii=False) for e in manifest_entries) + "\n").encode("utf-8")
        info = tarfile.TarInfo(name="manifest.jsonl")
        info.size = len(manifest_bytes)
        tar.addfile(info, io.BytesIO(manifest_bytes))

        train_bytes = ("\n".join(json.dumps(e, ensure_ascii=False) for e in torchaudio_entries) + "\n").encode("utf-8")
        t_info = tarfile.TarInfo(name="torchaudio_train.jsonl")
        t_info.size = len(train_bytes)
        tar.addfile(t_info, io.BytesIO(train_bytes))

    return buf.getvalue(), len(manifest_entries)


def _build_colab_bridge_source() -> str:
    """Step D: Unified /content/colab_bridge.py hosting Data Plane + authenticated /exec."""
    return '''"""Unified TupiLingo Colab Bridge: Data Plane (REAL) + authenticated /exec."""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Any

if "/content/tupilingo" not in sys.path:
    sys.path.insert(0, "/content/tupilingo")

from fastapi import Header, HTTPException, Request

from voice_pipeline.data_plane.app import create_data_plane_app

TOKEN = os.environ.get("TUPILINGO_COLAB_TOKEN", "")
app = create_data_plane_app(mode="REAL", auth_token=TOKEN)


@app.post("/exec")
async def exec_command(
    request: Request,
    x_colab_token: str | None = Header(default=None, alias="X-Colab-Token"),
) -> dict[str, Any]:
    if TOKEN and (x_colab_token or "") != TOKEN:
        raise HTTPException(status_code=401, detail="Invalid or missing X-Colab-Token")
    body = await request.json()
    cmd = str(body.get("cmd", "")).strip()
    if not cmd:
        raise HTTPException(status_code=400, detail="Missing 'cmd'")
    timeout = int(body.get("timeout", 300))
    try:
        completed = subprocess.run(
            cmd,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return {
            "returncode": completed.returncode,
            "stdout": completed.stdout,
            "stderr": completed.stderr,
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "returncode": -1,
            "stdout": exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""),
            "stderr": f"Command timed out after {timeout}s",
        }
'''


def _build_restart_bridge_script(token: str) -> str:
    """Step E: Safe Port 9000 hot-swap script targeting ONLY uvicorn colab_bridge:app."""
    quoted_token = shlex.quote(token)
    return f"""#!/usr/bin/env bash
set -euo pipefail
sleep 1.5

/usr/bin/python3 - <<'PYEOF'
import os
import signal
import socket
import time

my_pid = os.getpid()
targets = []
for entry in os.listdir("/proc"):
    if not entry.isdigit():
        continue
    pid = int(entry)
    if pid == my_pid:
        continue
    try:
        raw = open(f"/proc/{{pid}}/cmdline", "rb").read()
    except OSError:
        continue
    cmdline = raw.replace(b"\\x00", b" ").decode("utf-8", errors="ignore")
    lower = cmdline.lower()
    if "cloudflared" in lower or "jupyter" in lower:
        continue
    if "uvicorn" in lower and "colab_bridge:app" in cmdline:
        targets.append(pid)

for pid in targets:
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass

deadline = time.monotonic() + 8.0
while time.monotonic() < deadline:
    alive = []
    for pid in targets:
        if os.path.exists(f"/proc/{{pid}}"):
            alive.append(pid)
    sock_open = False
    try:
        with socket.create_connection(("127.0.0.1", 9000), timeout=0.3):
            sock_open = True
    except OSError:
        sock_open = False
    if not alive and not sock_open:
        break
    time.sleep(0.3)

for pid in targets:
    if os.path.exists(f"/proc/{{pid}}"):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
PYEOF

export TUPILINGO_COLAB_TOKEN="${{TUPILINGO_COLAB_TOKEN:-{quoted_token}}}"
PYTHON_BIN="$(command -v python3 || echo /usr/bin/python3)"
cd /content
nohup bash -lc 'while true; do PYTHONPATH=/content/tupilingo VOICE_PIPELINE_MODE=REAL "'"$PYTHON_BIN"'" -m uvicorn colab_bridge:app --host 127.0.0.1 --port 9000 --timeout-keep-alive 120 >>/content/tupilingo/logs/uvicorn.log 2>&1; sleep 2; done' </dev/null >/dev/null 2>&1 &
"""


async def _exec_checked(
    bridge: ColabBridgeManager,
    cmd: str,
    *,
    timeout: int = 300,
    client: httpx.AsyncClient,
    label: str = "",
) -> dict[str, Any]:
    result = await bridge.exec_remote(cmd, timeout=timeout, client=client)
    rc = result.get("returncode", 0)
    if rc not in (0, None):
        stderr = result.get("stderr", "")
        stdout = result.get("stdout", "")
        raise RuntimeError(f"Remote command failed ({label or cmd[:60]}): rc={rc} stdout={stdout} stderr={stderr}")
    return result


async def deploy_to_colab(
    url: str,
    token: str,
    skip_seedvc: bool = False,
) -> dict[str, Any]:
    """Run full 6-step deployment to Colab T4 Data Plane."""
    source_dir = Path(__file__).resolve().parent.parent
    print(f"[Step A] Building tarball from {source_dir} ...")
    tarball_bytes = build_voice_pipeline_tarball(source_dir)
    expected_sha256 = hashlib.sha256(tarball_bytes).hexdigest()
    print(f"[Step A] Tarball size: {len(tarball_bytes)} bytes (sha256={expected_sha256[:12]})")

    async with ColabBridgeManager(base_url=url, auth_token=token, timeout=60.0) as bridge:
        async with httpx.AsyncClient(timeout=60.0) as client:
            # Step C (dirs first so upload target exists)
            print("[Step B/C] Preparing directories on /content/tupilingo ...")
            await _exec_checked(
                bridge,
                "mkdir -p /content/tupilingo/voice_pipeline /content/tupilingo/models /content/tupilingo/artifacts /content/tupilingo/shards /content/tupilingo/logs /content/tupilingo/checkpoints && rm -f /content/tupilingo/deploy_bundle.tar.gz.b64 /content/tupilingo/deploy_bundle.tar.gz",
                client=client,
                label="mkdir",
            )

            # Step B: Chunked base64 upload (~100 KB raw per chunk)
            total_chunks = (len(tarball_bytes) + RAW_CHUNK_BYTES - 1) // RAW_CHUNK_BYTES
            print(f"[Step B] Uploading tarball in {total_chunks} chunk(s) ...")
            for idx in range(total_chunks):
                chunk = tarball_bytes[idx * RAW_CHUNK_BYTES : (idx + 1) * RAW_CHUNK_BYTES]
                b64_chunk = base64.b64encode(chunk).decode("ascii")
                await _exec_checked(
                    bridge,
                    f"printf '%s' {shlex.quote(b64_chunk)} >> /content/tupilingo/deploy_bundle.tar.gz.b64",
                    client=client,
                    label=f"upload_chunk_{idx + 1}/{total_chunks}",
                )

            decode_and_extract = (
                "base64 -d /content/tupilingo/deploy_bundle.tar.gz.b64 > /content/tupilingo/deploy_bundle.tar.gz "
                "&& rm -f /content/tupilingo/deploy_bundle.tar.gz.b64 "
                f"&& echo '{expected_sha256}  /content/tupilingo/deploy_bundle.tar.gz' | sha256sum -c - "
                "&& tar -xzf /content/tupilingo/deploy_bundle.tar.gz -C /content/tupilingo/voice_pipeline/"
            )
            await _exec_checked(bridge, decode_and_extract, client=client, label="decode_and_extract")
            print("[Step B] Verified SHA-256 and extracted into /content/tupilingo/voice_pipeline/")

            # Step B2: Sync approved Navarro dataset + train split manifest for VITS warm-start
            dataset_tarball, dataset_count = build_approved_dataset_tarball(source_dir)
            if dataset_count > 0:
                ds_sha256 = hashlib.sha256(dataset_tarball).hexdigest()
                ds_chunks = (len(dataset_tarball) + RAW_CHUNK_BYTES - 1) // RAW_CHUNK_BYTES
                print(
                    f"[Step B2] Uploading approved Navarro dataset ({dataset_count} train entries, "
                    f"{len(dataset_tarball)} bytes, {ds_chunks} chunk(s)) ..."
                )
                await _exec_checked(
                    bridge,
                    "mkdir -p /content/tupilingo/artifacts/approved_dataset/audio "
                    "&& rm -f /content/tupilingo/approved_dataset.tar.gz.b64 /content/tupilingo/approved_dataset.tar.gz",
                    client=client,
                    label="mkdir_approved_dataset",
                )
                for idx in range(ds_chunks):
                    chunk = dataset_tarball[idx * RAW_CHUNK_BYTES : (idx + 1) * RAW_CHUNK_BYTES]
                    b64_chunk = base64.b64encode(chunk).decode("ascii")
                    await _exec_checked(
                        bridge,
                        f"printf '%s' {shlex.quote(b64_chunk)} >> /content/tupilingo/approved_dataset.tar.gz.b64",
                        client=client,
                        label=f"upload_dataset_chunk_{idx + 1}/{ds_chunks}",
                    )
                await _exec_checked(
                    bridge,
                    "base64 -d /content/tupilingo/approved_dataset.tar.gz.b64 > /content/tupilingo/approved_dataset.tar.gz "
                    "&& rm -f /content/tupilingo/approved_dataset.tar.gz.b64 "
                    f"&& echo '{ds_sha256}  /content/tupilingo/approved_dataset.tar.gz' | sha256sum -c - "
                    "&& tar -xzf /content/tupilingo/approved_dataset.tar.gz -C /content/tupilingo/artifacts/approved_dataset/",
                    client=client,
                    label="extract_approved_dataset",
                )
                print(f"[Step B2] Synced {dataset_count} Navarro train samples to /content/tupilingo/artifacts/approved_dataset/")

            # Step C: Install missing lightweight packages & optional seed-vc clone
            print("[Step C] Checking lightweight Python dependencies ...")
            check_expr = "; ".join(
                f"python3 -c 'import {mod}' 2>/dev/null || MISSING=\"$MISSING {pkg}\""
                for mod, pkg in LIGHTWEIGHT_PACKAGES
            )
            install_cmd = (
                f'MISSING=""; {check_expr}; '
                'if [ -n "$MISSING" ]; then pip install -q $MISSING; fi; echo "INSTALLED:$MISSING"'
            )
            res = await _exec_checked(bridge, install_cmd, timeout=300, client=client, label="pip_install")
            print(f"[Step C] {res.get('stdout', '').strip()}")

            print("[Step C] Ensuring espeak-ng system binary ...")
            await _exec_checked(
                bridge,
                "command -v espeak-ng >/dev/null 2>&1 || (apt-get update -qq && apt-get install -y -qq espeak-ng)",
                timeout=180,
                client=client,
                label="apt_espeak_ng",
            )

            if not skip_seedvc:
                print("[Step C] Ensuring seed-vc repository ...")
                await _exec_checked(
                    bridge,
                    "if [ ! -d /content/tupilingo/seed-vc ]; then git clone --depth 1 https://github.com/Plachtaa/seed-vc.git /content/tupilingo/seed-vc || true; fi",
                    timeout=180,
                    client=client,
                    label="clone_seedvc",
                )

            # Step D: Write unified /content/colab_bridge.py
            print("[Step D] Writing unified /content/colab_bridge.py ...")
            bridge_b64 = base64.b64encode(_build_colab_bridge_source().encode("utf-8")).decode("ascii")
            await _exec_checked(
                bridge,
                f"printf '%s' {shlex.quote(bridge_b64)} | base64 -d > /content/colab_bridge.py",
                client=client,
                label="write_colab_bridge",
            )

            # Step E: Write and launch safe Port 9000 hot-swap script
            print("[Step E] Writing /content/tupilingo/restart_bridge.sh and launching detached hot-swap ...")
            restart_b64 = base64.b64encode(_build_restart_bridge_script(token).encode("utf-8")).decode("ascii")
            await _exec_checked(
                bridge,
                f"printf '%s' {shlex.quote(restart_b64)} | base64 -d > /content/tupilingo/restart_bridge.sh && chmod +x /content/tupilingo/restart_bridge.sh",
                client=client,
                label="write_restart_script",
            )
            await _exec_checked(
                bridge,
                "nohup bash /content/tupilingo/restart_bridge.sh >/content/tupilingo/logs/restart.log 2>&1 </dev/null &",
                timeout=30,
                client=client,
                label="launch_restart_script",
            )

            # Step F: Poll /health up to 180s every 2s, then verify /speakers
            print("[Step F] Polling GET /health for up to 180s ...")
            await asyncio.sleep(3.0)
            deadline = time.monotonic() + 180.0
            health_payload: dict[str, Any] | None = None
            while time.monotonic() < deadline:
                health = await bridge.fetch_health(client=client)
                if health is not None and health.get("status") in ("ok", "healthy"):
                    health_payload = health
                    break
                await asyncio.sleep(2.0)

            if health_payload is None:
                raise RuntimeError("Timed out waiting for Colab /health to return status in ('ok', 'healthy')")

            resp = await client.get(bridge.speakers_url, headers=bridge.headers)
            resp.raise_for_status()
            speakers_payload = resp.json()
            speakers_list = (
                speakers_payload.get("speakers", [])
                if isinstance(speakers_payload, dict)
                else speakers_payload
            )
            valid_speakers = [
                s for s in speakers_list if isinstance(s, dict) and s.get("wav_exists") is True
            ]
            if len(valid_speakers) < 4:
                raise RuntimeError(
                    f"Expected >= 4 speakers with wav_exists==True, got {len(valid_speakers)}: {speakers_payload}"
                )
            navarro_ok = any(s.get("speaker_id") == "navarro" and s.get("wav_exists") is True for s in valid_speakers)
            if not navarro_ok:
                raise RuntimeError(f"Expected 'navarro' with wav_exists==True in /speakers: {speakers_payload}")

            print(f"[Step F] Healthy! {len(valid_speakers)} speakers verified with wav_exists=True (navarro=True).")
            return {
                "health": health_payload,
                "speakers_count": len(valid_speakers),
                "navarro_ready": navarro_ok,
                "approved_dataset_count": dataset_count,
                "sha256": expected_sha256,
            }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Deploy TupiLingo voice_pipeline to Colab T4 Data Plane.")
    parser.add_argument("--url", default=settings.colab_bridge_url, help="Colab bridge HTTPS URL")
    parser.add_argument("--token", default=settings.colab_auth_token, help="X-Colab-Token value")
    parser.add_argument("--skip-seedvc", action="store_true", help="Skip cloning Plachtaa/seed-vc")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    asyncio.run(deploy_to_colab(url=args.url, token=args.token, skip_seedvc=args.skip_seedvc))
    return 0


if __name__ == "__main__":
    sys.exit(main())

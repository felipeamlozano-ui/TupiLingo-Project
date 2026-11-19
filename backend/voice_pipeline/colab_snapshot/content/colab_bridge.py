"""Unified TupiLingo Colab Bridge: Data Plane (REAL) + authenticated /exec."""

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

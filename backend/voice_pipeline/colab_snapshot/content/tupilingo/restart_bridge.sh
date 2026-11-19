#!/usr/bin/env bash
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
        raw = open(f"/proc/{pid}/cmdline", "rb").read()
    except OSError:
        continue
    cmdline = raw.replace(b"\x00", b" ").decode("utf-8", errors="ignore")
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
        if os.path.exists(f"/proc/{pid}"):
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
    if os.path.exists(f"/proc/{pid}"):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
PYEOF

export TUPILINGO_COLAB_TOKEN="${TUPILINGO_COLAB_TOKEN:-2_kQ1c2zpoVp0TniiRqU4lwaMsfXdN_2}"
cd /content
PYTHONPATH=/content/tupilingo VOICE_PIPELINE_MODE=REAL \
  nohup /usr/bin/python3 -m uvicorn colab_bridge:app --host 127.0.0.1 --port 9000 \
  >/content/tupilingo/logs/uvicorn.log 2>&1 </dev/null &

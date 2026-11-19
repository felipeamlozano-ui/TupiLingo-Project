"""Async Tailscale SSH port-forwarding tunnel manager for Node 1 -> Node 2 RTX 5060."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

import httpx

from voice_pipeline.config import settings


class TailscaleSSHTunnelManager:
    """Manages an SSH local port-forward tunnel to Node 2 over Tailscale with health probing."""

    def __init__(
        self,
        host: Optional[str] = None,
        ssh_user: Optional[str] = None,
        local_port: Optional[int] = None,
        remote_port: Optional[int] = None,
        server_alive_interval: int = 15,
        server_alive_count_max: int = 3,
        base_backoff_sec: float = 0.5,
        max_backoff_sec: float = 16.0,
        startup_grace_sec: float = 0.3,
        remote_url: Optional[str] = None,
        auth_token: Optional[str] = None,
    ) -> None:
        self.host: str = host or settings.node2_tailscale_ip
        self.ssh_user: str = ssh_user or settings.node2_ssh_user
        self.local_port: int = int(local_port if local_port is not None else settings.local_tunnel_port)
        self.remote_port: int = int(remote_port if remote_port is not None else settings.remote_tunnel_port)
        self.server_alive_interval: int = int(server_alive_interval)
        self.server_alive_count_max: int = int(server_alive_count_max)
        self.base_backoff_sec: float = float(base_backoff_sec)
        self.max_backoff_sec: float = float(max_backoff_sec)
        self.startup_grace_sec: float = float(startup_grace_sec)
        self.remote_url: str = (
            remote_url if remote_url is not None else settings.rtx_data_plane_url
        ).strip()
        self.auth_token: str = (
            auth_token if auth_token is not None else settings.colab_auth_token
        )
        self._process: Optional[asyncio.subprocess.Process] = None

    def _is_https_colab(self) -> bool:
        """Return True when targeting an HTTPS / Cloudflare Colab bridge instead of local SSH."""
        lower = self.remote_url.lower()
        return lower.startswith("https://") or "trycloudflare.com" in lower

    @property
    def auth_headers(self) -> dict[str, str]:
        if self.auth_token:
            return {"X-Colab-Token": self.auth_token}
        return settings.remote_headers() if self._is_https_colab() else {}

    @property
    def base_url(self) -> str:
        if self._is_https_colab():
            return self.remote_url.rstrip("/")
        return f"http://127.0.0.1:{self.local_port}"

    @property
    def health_url(self) -> str:
        return f"{self.base_url}/health"

    @property
    def speakers_url(self) -> str:
        return f"{self.base_url}/speakers"

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    def build_ssh_command(self) -> list[str]:
        """Build the exact SSH port-forwarding command arguments."""
        return [
            "ssh",
            "-N",
            "-L",
            f"{self.local_port}:127.0.0.1:{self.remote_port}",
            "-o",
            f"ServerAliveInterval={self.server_alive_interval}",
            "-o",
            f"ServerAliveCountMax={self.server_alive_count_max}",
            "-o",
            "ExitOnForwardFailure=yes",
            f"{self.ssh_user}@{self.host}",
        ]

    async def start(self) -> None:
        """Spawn the background SSH tunnel subprocess if not already running."""
        if self._is_https_colab():
            return
        if self.is_running:
            return
        cmd = self.build_ssh_command()
        self._process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    async def stop(self) -> None:
        """Terminate the active SSH tunnel subprocess cleanly."""
        if self._is_https_colab():
            return
        proc = self._process
        if proc is None:
            return
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
        self._process = None

    async def fetch_health(
        self, client: Optional[httpx.AsyncClient] = None
    ) -> Optional[dict[str, Any]]:
        """Probe Data Plane GET /health and return parsed JSON telemetry if healthy."""
        owns_client = client is None
        http_client = client or httpx.AsyncClient(timeout=2.5)
        try:
            headers = self.auth_headers
            response = await http_client.get(self.health_url, headers=headers)
            if response.status_code != 200:
                return None
            payload = response.json()
            return payload if isinstance(payload, dict) else {"status": "ok"}
        except (httpx.HTTPError, ValueError):
            return None
        finally:
            if owns_client:
                await http_client.aclose()

    async def check_health(self, client: Optional[httpx.AsyncClient] = None) -> bool:
        """Probe Data Plane GET /health through the forwarded local port."""
        return (await self.fetch_health(client=client)) is not None

    async def check_speakers(
        self, client: Optional[httpx.AsyncClient] = None
    ) -> Optional[Any]:
        """Probe Data Plane GET /speakers through the forwarded local port."""
        owns_client = client is None
        http_client = client or httpx.AsyncClient(timeout=2.5)
        try:
            headers = self.auth_headers
            response = await http_client.get(self.speakers_url, headers=headers)
            if response.status_code != 200:
                return None
            return response.json()
        except (httpx.HTTPError, ValueError):
            return None
        finally:
            if owns_client:
                await http_client.aclose()

    async def probe(
        self, client: Optional[httpx.AsyncClient] = None
    ) -> dict[str, Any]:
        """Probe both /health and /speakers on the Data Plane tunnel endpoint."""
        health = await self.fetch_health(client=client)
        speakers = await self.check_speakers(client=client) if health is not None else None
        return {
            "reachable": health is not None,
            "base_url": self.base_url,
            "health": health,
            "speakers": speakers,
        }

    async def ensure_connected(
        self,
        client: Optional[httpx.AsyncClient] = None,
        max_attempts: int = 5,
        require_speakers: bool = False,
    ) -> bool:
        """Ensure the SSH tunnel is alive and Data Plane /health (and optionally /speakers) responds 200."""
        async def _endpoints_ready() -> bool:
            if not await self.check_health(client=client):
                return False
            if require_speakers:
                return (await self.check_speakers(client=client)) is not None
            return True

        # Reuse an already-active external SSH tunnel on local_port if healthy.
        if await _endpoints_ready():
            return True

        for attempt in range(max(1, max_attempts)):
            if not self.is_running:
                await self.start()
                if self.startup_grace_sec > 0:
                    await asyncio.sleep(self.startup_grace_sec)

            if (self._is_https_colab() or self.is_running) and await _endpoints_ready():
                return True

            await self.stop()
            if attempt + 1 < max_attempts:
                delay = min(self.max_backoff_sec, self.base_backoff_sec * (2**attempt))
                await asyncio.sleep(delay)
        return False

    async def __aenter__(self) -> "TailscaleSSHTunnelManager":
        await self.start()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.stop()

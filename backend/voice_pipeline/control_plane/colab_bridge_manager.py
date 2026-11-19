"""Async HTTPS bridge manager for Google Colab T4 Data Plane over Cloudflare Tunnel."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Optional

import httpx

from voice_pipeline.config import settings


class ColabBridgeManager:
    """Manages HTTPS connectivity, health probing, and remote /exec against the Colab Data Plane."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        auth_token: Optional[str] = None,
        timeout: float = 30.0,
    ) -> None:
        raw_url = base_url if base_url is not None else settings.colab_bridge_url
        self._base_url: str = raw_url.strip().rstrip("/")
        self._auth_token: str = (
            auth_token if auth_token is not None else settings.colab_auth_token
        )
        self.timeout: float = float(timeout)
        self._client: Optional[httpx.AsyncClient] = None

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def headers(self) -> dict[str, str]:
        return {"X-Colab-Token": self._auth_token} if self._auth_token else {}

    @property
    def health_url(self) -> str:
        return f"{self._base_url}/health"

    @property
    def speakers_url(self) -> str:
        return f"{self._base_url}/speakers"

    @property
    def exec_url(self) -> str:
        return f"{self._base_url}/exec"

    def _resolve_client(
        self, client: Optional[httpx.AsyncClient]
    ) -> tuple[httpx.AsyncClient, bool]:
        if client is not None:
            return client, False
        if self._client is not None:
            return self._client, False
        return httpx.AsyncClient(timeout=self.timeout), True

    async def fetch_health(
        self, client: Optional[httpx.AsyncClient] = None
    ) -> Optional[dict[str, Any]]:
        """Probe GET /health and return parsed JSON dict if HTTP 200."""
        http_client, owns_client = self._resolve_client(client)
        try:
            response = await http_client.get(self.health_url, headers=self.headers)
            if response.status_code != 200:
                return None
            payload = response.json()
            return payload if isinstance(payload, dict) else {"status": "ok"}
        except (httpx.HTTPError, ValueError):
            return None
        finally:
            if owns_client:
                await http_client.aclose()

    async def check_health(
        self, client: Optional[httpx.AsyncClient] = None
    ) -> bool:
        """Return True if GET /health responds with HTTP 200."""
        return (await self.fetch_health(client=client)) is not None

    async def check_speakers(
        self, client: Optional[httpx.AsyncClient] = None
    ) -> bool:
        """Return True if GET /speakers responds with HTTP 200."""
        http_client, owns_client = self._resolve_client(client)
        try:
            response = await http_client.get(self.speakers_url, headers=self.headers)
            if response.status_code != 200:
                return False
            response.json()
            return True
        except (httpx.HTTPError, ValueError):
            return False
        finally:
            if owns_client:
                await http_client.aclose()

    async def probe(
        self, client: Optional[httpx.AsyncClient] = None
    ) -> dict[str, Any]:
        """Probe both /health and /speakers on the Colab bridge endpoint."""
        health = await self.fetch_health(client=client)
        speakers_ok = (
            await self.check_speakers(client=client) if health is not None else False
        )
        return {
            "reachable": health is not None,
            "base_url": self.base_url,
            "health": health,
            "speakers_ok": speakers_ok,
        }

    async def exec_remote(
        self,
        cmd: str,
        timeout: int = 300,
        client: Optional[httpx.AsyncClient] = None,
    ) -> dict[str, Any]:
        """Execute a shell command on Colab via POST /exec."""
        http_client, owns_client = self._resolve_client(client)
        try:
            response = await http_client.post(
                self.exec_url,
                headers=self.headers,
                json={"cmd": cmd, "timeout": int(timeout)},
                timeout=max(self.timeout, float(timeout) + 15.0),
            )
            response.raise_for_status()
            payload = response.json()
            return payload if isinstance(payload, dict) else {"result": payload}
        finally:
            if owns_client:
                await http_client.aclose()

    async def ensure_connected(
        self,
        timeout_sec: float = 15.0,
        client: Optional[httpx.AsyncClient] = None,
    ) -> dict[str, Any]:
        """Poll /health until reachable or timeout_sec expires, returning probe dict."""
        deadline = time.monotonic() + max(0.0, float(timeout_sec))
        while True:
            result = await self.probe(client=client)
            if result["reachable"]:
                return result
            if time.monotonic() >= deadline:
                return result
            await asyncio.sleep(min(1.0, max(0.1, deadline - time.monotonic())))

    async def __aenter__(self) -> "ColabBridgeManager":
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout)
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

"""Atomic ephemeral cache manager for RTX 5060 Stage 1 -> Stage 2 audio handoff."""

from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Optional

from voice_pipeline.config import settings

_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class RTXCacheManager:
    """Manages atomic WAV + JSON cache entries keyed by UUID4 hex tokens."""

    def __init__(self, cache_dir: Optional[Path] = None) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir is not None else Path(settings.cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _token_paths(self, token: str) -> tuple[Path, Path]:
        if not isinstance(token, str) or not _SAFE_TOKEN_RE.fullmatch(token):
            raise FileNotFoundError(f"Invalid or missing cache token: {token!r}")
        return (
            self.cache_dir / f"{token}.wav",
            self.cache_dir / f"{token}.json",
        )

    @staticmethod
    def _atomic_write_bytes(target: Path, data: bytes) -> None:
        tmp_path = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            with open(tmp_path, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def store(self, wav_bytes: bytes, meta: dict[str, Any] | None = None) -> str:
        """Persist raw WAV bytes and metadata atomically, returning a UUID4 hex token."""
        if not wav_bytes:
            raise ValueError("Cannot store empty WAV payload in RTX cache.")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex
        wav_path, meta_path = self._token_paths(token)
        meta_bytes = json.dumps(meta or {}, ensure_ascii=False).encode("utf-8")

        self._atomic_write_bytes(wav_path, wav_bytes)
        try:
            self._atomic_write_bytes(meta_path, meta_bytes)
        except Exception:
            wav_path.unlink(missing_ok=True)
            raise
        return token

    def load(self, token: str) -> bytes:
        """Load raw WAV bytes for a given cache token."""
        wav_path, _ = self._token_paths(token)
        if not wav_path.is_file():
            raise FileNotFoundError(f"Cache WAV not found for token: {token}")
        return wav_path.read_bytes()

    def load_meta(self, token: str) -> dict[str, Any]:
        """Load JSON metadata associated with a given cache token."""
        _, meta_path = self._token_paths(token)
        if not meta_path.is_file():
            raise FileNotFoundError(f"Cache metadata not found for token: {token}")
        return json.loads(meta_path.read_text(encoding="utf-8"))

    def discard(self, token: str) -> bool:
        """Guarantee deletion of WAV, metadata, and any temp artifacts for a token."""
        try:
            wav_path, meta_path = self._token_paths(token)
        except FileNotFoundError:
            return False

        existed = wav_path.exists() or meta_path.exists()
        wav_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        if self.cache_dir.exists():
            for leftover in self.cache_dir.glob(f".{token}.*.tmp"):
                leftover.unlink(missing_ok=True)
        return existed

    def active_tokens_count(self) -> int:
        """Count active cached WAV entries without leaving or counting orphan files."""
        if not self.cache_dir.exists():
            return 0
        return sum(
            1
            for entry in self.cache_dir.iterdir()
            if entry.is_file() and entry.suffix == ".wav" and not entry.name.startswith(".")
        )

    def clear_all(self) -> int:
        """Remove all cached WAV, JSON, and temporary files; return removed token count."""
        if not self.cache_dir.exists():
            return 0
        stems: set[str] = set()
        for entry in list(self.cache_dir.iterdir()):
            if not entry.is_file():
                continue
            if entry.suffix in {".wav", ".json"} and not entry.name.startswith("."):
                stems.add(entry.stem)
                entry.unlink(missing_ok=True)
            elif entry.suffix == ".tmp" or entry.name.startswith("."):
                entry.unlink(missing_ok=True)
        return len(stems)

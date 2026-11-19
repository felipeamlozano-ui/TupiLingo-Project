"""POSIX WebDataset .tar shard packager for approved lossless TupiLingo utterances."""

from __future__ import annotations

import gc
import io
import json
import re
import tarfile
from pathlib import Path
from typing import Any, Optional, Union

from voice_pipeline.config import settings
from voice_pipeline.schemas import SecurityMetrics, UtteranceItem

_SHARD_NAME_RE = re.compile(r"^tupi_voice_shard_(\d{5})\.tar$")
SUPPORTED_AUDIO_FORMATS: frozenset[str] = frozenset({"flac", "wav"})


def _sanitize_member_stem(utterance_id: str) -> str:
    """Keep utterance ID safe as a flat tar member stem without directory traversal."""
    cleaned = utterance_id.replace("\\", "_").replace("/", "_").strip()
    if not cleaned or cleaned in {".", ".."}:
        raise ValueError(f"Invalid utterance id for WebDataset member name: {utterance_id!r}")
    return cleaned


def validate_lossless_audio_bytes(audio_bytes: bytes, audio_format: str) -> str:
    """Validate lossless FLAC/WAV magic header and return the normalized extension."""
    fmt = audio_format.strip().lower()
    if fmt not in SUPPORTED_AUDIO_FORMATS:
        raise ValueError(
            f"Unsupported lossless audio_format '{audio_format}'. Expected one of {sorted(SUPPORTED_AUDIO_FORMATS)}."
        )
    if fmt == "flac":
        if not audio_bytes.startswith(b"fLaC"):
            raise ValueError("FLAC audio payload must start with magic header b'fLaC'.")
        return "flac"
    if len(audio_bytes) < 12 or audio_bytes[:4] != b"RIFF" or audio_bytes[8:12] != b"WAVE":
        raise ValueError("WAV audio payload must start with valid RIFF/WAVE header.")
    return "wav"


class WebDatasetPackager:
    """Writes approved utterances as (.<ext>, .json, .txt) triples into rotating POSIX .tar shards."""

    def __init__(
        self,
        output_dir: Optional[Path] = None,
        max_items_per_shard: int = 1000,
        audio_format: Optional[str] = None,
    ) -> None:
        if max_items_per_shard < 1:
            raise ValueError("max_items_per_shard must be >= 1.")
        default_fmt = getattr(settings, "audio_output_format", "flac")
        resolved_fmt = (audio_format if audio_format is not None else str(default_fmt)).strip().lower()
        if resolved_fmt not in SUPPORTED_AUDIO_FORMATS:
            raise ValueError(
                f"Unsupported audio_format '{resolved_fmt}'. Expected one of {sorted(SUPPORTED_AUDIO_FORMATS)}."
            )
        self.output_dir: Path = Path(output_dir) if output_dir is not None else Path(settings.output_dir)
        self.max_items_per_shard: int = int(max_items_per_shard)
        self.audio_format: str = resolved_fmt
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._shard_index: int = 0
        self._current_shard_items: int = 0
        self.total_packaged: int = 0
        self._discover_existing_shards()

    def _discover_existing_shards(self) -> None:
        """Resume cleanly onto the highest existing shard index if shards already exist."""
        highest_idx = -1
        for candidate in self.output_dir.iterdir():
            if not candidate.is_file():
                continue
            match = _SHARD_NAME_RE.match(candidate.name)
            if match:
                highest_idx = max(highest_idx, int(match.group(1)))

        if highest_idx < 0:
            return

        self._shard_index = highest_idx
        latest_path = self.current_shard_path
        try:
            with tarfile.open(latest_path, "r") as tf:
                stems = {
                    m.name.lstrip("./").rsplit(".", 1)[0]
                    for m in tf.getmembers()
                    if m.isfile() and "." in m.name
                }
            self._current_shard_items = len(stems)
        except (tarfile.TarError, OSError):
            # Preserve corrupt/partial file untouched and advance to a fresh shard index.
            self._shard_index += 1
            self._current_shard_items = 0

        if self._current_shard_items >= self.max_items_per_shard:
            self._shard_index += 1
            self._current_shard_items = 0

    @property
    def current_shard_name(self) -> str:
        return f"tupi_voice_shard_{self._shard_index:05d}.tar"

    @property
    def current_shard_path(self) -> Path:
        return self.output_dir / self.current_shard_name

    def _rollover(self) -> None:
        self._shard_index += 1
        self._current_shard_items = 0
        gc.collect()

    @staticmethod
    def _write_member(tf: tarfile.TarFile, name: str, payload: bytes) -> None:
        info = tarfile.TarInfo(name=name)
        info.size = len(payload)
        info.mode = 0o644
        with io.BytesIO(payload) as buf:
            tf.addfile(info, buf)

    def add_utterance(
        self,
        utterance: UtteranceItem,
        audio_bytes: Optional[bytes] = None,
        security_metrics: Union[SecurityMetrics, dict[str, Any], None] = None,
        *,
        audio_format: Optional[str] = None,
        recognized_ipa: str = "",
        engine_used: str = "",
        sample_rate: Optional[int] = None,
        duration_sec: Optional[float] = None,
        diagnostics: Optional[dict[str, Any]] = None,
        opus_bytes: Optional[bytes] = None,
    ) -> str:
        """Append one approved utterance (.<ext>, .json, .txt) to the active .tar shard."""
        raw_payload = audio_bytes if audio_bytes is not None else opus_bytes
        if raw_payload is None:
            raise ValueError("audio_bytes must be provided to WebDatasetPackager.add_utterance().")
        if security_metrics is None:
            raise ValueError("security_metrics must be provided to WebDatasetPackager.add_utterance().")

        raw_audio = bytes(raw_payload)
        fmt = validate_lossless_audio_bytes(raw_audio, audio_format or self.audio_format)

        if self._current_shard_items >= self.max_items_per_shard:
            self._rollover()

        stem = _sanitize_member_stem(utterance.id)
        metrics_dict = (
            security_metrics.model_dump()
            if isinstance(security_metrics, SecurityMetrics)
            else dict(security_metrics)
        )
        resolved_sr = int(
            sample_rate
            if sample_rate is not None
            else getattr(settings, "target_sample_rate", getattr(settings, "sample_rate_raw", 24000))
        )
        metadata_payload: dict[str, Any] = {
            "id": utterance.id,
            "variant": utterance.variant,
            "speaker_id": utterance.speaker_id,
            "raw_text": utterance.raw_text,
            "ipa_phonemes": utterance.ipa_phonemes,
            "recognized_ipa": recognized_ipa,
            "engine_used": engine_used,
            "sample_rate": resolved_sr,
            "audio_format": fmt,
            "security_metrics": metrics_dict,
        }
        if duration_sec is not None:
            metadata_payload["duration_sec"] = float(duration_sec)
        if diagnostics is not None:
            metadata_payload["diagnostics"] = diagnostics

        json_bytes = json.dumps(metadata_payload, ensure_ascii=False, indent=2).encode("utf-8")
        txt_bytes = utterance.raw_text.encode("utf-8")

        shard_path = self.current_shard_path
        mode = "a" if shard_path.exists() else "w"
        with tarfile.open(shard_path, mode=mode, format=tarfile.PAX_FORMAT) as tf:
            self._write_member(tf, f"{stem}.{fmt}", raw_audio)
            self._write_member(tf, f"{stem}.json", json_bytes)
            self._write_member(tf, f"{stem}.txt", txt_bytes)

        self._current_shard_items += 1
        self.total_packaged += 1
        return shard_path.name

    def flush(self) -> None:
        """Trigger explicit garbage collection after shard writes."""
        gc.collect()

    def close(self) -> None:
        """Flush memory resources cleanly."""
        self.flush()

    def list_shards(self) -> list[Path]:
        """Return all WebDataset .tar shard paths in output_dir sorted ascending."""
        return sorted(
            p for p in self.output_dir.iterdir() if p.is_file() and _SHARD_NAME_RE.match(p.name)
        )

"""Pipeline audit report exporter and WebDataset lossless audio extractor for TupiLingo."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import tarfile
from typing import Any, Optional

import aiosqlite

from voice_pipeline.config import settings
from voice_pipeline.control_plane.webdataset_packager import (
    WebDatasetPackager,
    _sanitize_member_stem,
)

GATE_KEYS: tuple[str, ...] = (
    "APPROVED_ALL_5_GATES",
    "GATE_1_DSP",
    "GATE_2_PER",
    "GATE_3_MOS",
    "GATE_4_SPEAKER",
    "GATE_5_VAD_EDGES",
    "GEMINI_REJECTED",
)

VARIANTS: tuple[str, ...] = ("TUPI_CLASSICO", "TUPI_REVITALIZADO")
PER_BUCKET_KEYS: tuple[str, ...] = ("0.00-0.05", "0.05-0.15", "0.15-0.30", "0.30-0.50", ">0.50")
UTMOS_BUCKET_KEYS: tuple[str, ...] = ("<3.0", "3.0-3.5", "3.5-4.0", "4.0-4.4", ">=4.4")

AUDIO_MEDIA_TYPES: dict[str, str] = {
    "flac": "audio/flac",
    "wav": "audio/wav",
    "opus": "audio/ogg",
}
_AUDIO_EXTENSION_PRIORITY: tuple[str, ...] = ("flac", "wav", "opus")


def detect_audio_format(audio_bytes: bytes, fallback_ext: str = "flac") -> tuple[str, str]:
    """Detect real audio container from magic bytes and return (format, mime_type)."""
    if audio_bytes.startswith(b"fLaC"):
        return "flac", AUDIO_MEDIA_TYPES["flac"]
    if len(audio_bytes) >= 12 and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        return "wav", AUDIO_MEDIA_TYPES["wav"]
    if audio_bytes.startswith(b"OggS"):
        return "opus", AUDIO_MEDIA_TYPES["opus"]
    ext = fallback_ext.lower().lstrip(".")
    return ext, AUDIO_MEDIA_TYPES.get(ext, "application/octet-stream")


def _safe_mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def _safe_min(values: list[float]) -> float:
    return round(min(values), 4) if values else 0.0


def _safe_max(values: list[float]) -> float:
    return round(max(values), 4) if values else 0.0


def _numeric_values(rows: list[dict[str, Any]], key: str) -> list[float]:
    return [float(r[key]) for r in rows if r.get(key) is not None]


def _bucket_per(per_val: float) -> str:
    if per_val < 0.05:
        return "0.00-0.05"
    if per_val < 0.15:
        return "0.05-0.15"
    if per_val <= 0.30:
        return "0.15-0.30"
    if per_val <= 0.50:
        return "0.30-0.50"
    return ">0.50"


def _bucket_utmos(utmos_val: float) -> str:
    if utmos_val < 3.0:
        return "<3.0"
    if utmos_val < 3.5:
        return "3.0-3.5"
    if utmos_val < 4.0:
        return "3.5-4.0"
    if utmos_val < 4.4:
        return "4.0-4.4"
    return ">=4.4"


def _summarize_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    approved = sum(1 for r in rows if r.get("status") == "APPROVED_PACKAGED")
    rejected = sum(1 for r in rows if r.get("status") in ("BUNKER_REJECTED", "GEMINI_REJECTED"))
    return {
        "total": total,
        "approved": approved,
        "rejected": rejected,
        "approval_rate_pct": round((approved / total) * 100.0, 2) if total > 0 else 0.0,
        "mean_per": _safe_mean(_numeric_values(rows, "per")),
        "mean_raw_ctc_per": _safe_mean(_numeric_values(rows, "raw_ctc_per")),
        "mean_utmos": _safe_mean(_numeric_values(rows, "utmos")),
        "mean_dnsmos": _safe_mean(_numeric_values(rows, "dnsmos")),
        "mean_speaker_sim": _safe_mean(_numeric_values(rows, "speaker_sim")),
        "mean_glottal_stop_score": _safe_mean(_numeric_values(rows, "glottal_stop_score")),
        "mean_central_vowel_f2_score": _safe_mean(_numeric_values(rows, "central_vowel_f2_score")),
    }


def _inspect_shards(output_dir: Path) -> tuple[list[dict[str, Any]], int, int]:
    if not output_dir.exists():
        return [], 0, 0

    shard_paths = WebDatasetPackager(output_dir).list_shards()
    inventory: list[dict[str, Any]] = []
    total_audio_bytes = 0
    total_opus_bytes = 0

    for shard_path in shard_paths:
        audio_count = 0
        shard_audio_bytes = 0
        format_counts: dict[str, int] = {"flac": 0, "wav": 0, "opus": 0}
        try:
            with tarfile.open(shard_path, "r") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    lower_name = member.name.lower()
                    for ext in _AUDIO_EXTENSION_PRIORITY:
                        if lower_name.endswith(f".{ext}"):
                            audio_count += 1
                            size_i = int(member.size)
                            shard_audio_bytes += size_i
                            total_audio_bytes += size_i
                            format_counts[ext] += 1
                            if ext == "opus":
                                total_opus_bytes += size_i
                            break
        except (tarfile.TarError, OSError):
            audio_count = 0

        inventory.append(
            {
                "shard_name": shard_path.name,
                "size_bytes": int(shard_path.stat().st_size),
                "utterance_count": int(audio_count),
                "audio_bytes": int(shard_audio_bytes),
                "formats": {k: v for k, v in format_counts.items() if v > 0},
                "path": str(shard_path),
            }
        )

    return inventory, int(total_audio_bytes), int(total_opus_bytes)


class PipelineReportExporter:
    """Aggregates SQLite WAL checkpoints and WebDataset .tar shards into audit reports."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        output_dir: Optional[Path] = None,
    ) -> None:
        self.db_path: Path = Path(db_path) if db_path is not None else Path(settings.sqlite_wal_path)
        self.output_dir: Path = Path(output_dir) if output_dir is not None else Path(settings.output_dir)

    async def _fetch_utterance_rows(self) -> list[dict[str, Any]]:
        if not self.db_path.exists():
            return []

        async with aiosqlite.connect(str(self.db_path)) as conn:
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA busy_timeout=5000;")
            async with conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='utterances';"
            ) as cursor:
                if await cursor.fetchone() is None:
                    return []
            async with conn.execute(
                "SELECT * FROM utterances ORDER BY created_at DESC, id ASC;"
            ) as cursor:
                rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _filter_utterances(
        rows: list[dict[str, Any]],
        status_filter: Optional[str],
        variant_filter: Optional[str],
        search_query: Optional[str],
        limit: int,
    ) -> list[dict[str, Any]]:
        max_items = max(0, int(limit))
        if max_items == 0:
            return []
        status_norm = status_filter.strip() if status_filter and status_filter.strip() else None
        variant_norm = variant_filter.strip() if variant_filter and variant_filter.strip() else None
        query_norm = search_query.strip().lower() if search_query and search_query.strip() else None

        filtered: list[dict[str, Any]] = []
        for row in rows:
            if status_norm and row.get("status") != status_norm:
                continue
            if variant_norm and row.get("variant") != variant_norm:
                continue
            if query_norm:
                haystack = (
                    f"{row.get('id', '')} "
                    f"{row.get('raw_text', '')} "
                    f"{row.get('ipa_phonemes', '')} "
                    f"{row.get('recognized_ipa', '')} "
                    f"{row.get('engine_used', '')} "
                    f"{row.get('speaker_id', '')}"
                ).lower()
                if query_norm not in haystack:
                    continue

            item = dict(row)
            has_audio = bool(
                row.get("status") == "APPROVED_PACKAGED" and bool(row.get("shard_name"))
            )
            item["expected_ipa"] = row.get("ipa_phonemes") or ""
            item["recognized_ipa"] = row.get("recognized_ipa") or ""
            item["has_audio"] = has_audio
            item["has_opus"] = has_audio
            diag_raw = row.get("diagnostics_json")
            if isinstance(diag_raw, str) and diag_raw.strip():
                try:
                    item["diagnostics"] = json.loads(diag_raw)
                except ValueError:
                    item["diagnostics"] = None
            filtered.append(item)
            if len(filtered) >= max_items:
                break

        return filtered

    async def build_report(
        self,
        status_filter: Optional[str] = None,
        variant_filter: Optional[str] = None,
        search_query: Optional[str] = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Compute full pipeline KPIs, gate/variant/speaker/engine breakdowns, distributions, and rows."""
        generated_at = datetime.now(timezone.utc).isoformat()
        rows = await self._fetch_utterance_rows()
        if not self.db_path.exists():
            shard_inventory: list[dict[str, Any]] = []
            total_audio_bytes = 0
            total_opus_bytes = 0
        else:
            shard_inventory, total_audio_bytes, total_opus_bytes = _inspect_shards(self.output_dir)

        total_utterances = len(rows)
        approved_count = sum(1 for r in rows if r.get("status") == "APPROVED_PACKAGED")
        bunker_rejected_count = sum(1 for r in rows if r.get("status") == "BUNKER_REJECTED")
        gemini_rejected_count = sum(1 for r in rows if r.get("status") == "GEMINI_REJECTED")
        pending_count = sum(
            1 for r in rows if r.get("status") in ("PENDING", "STAGE1_SYNTHESIZED")
        )

        approval_rate_pct = (
            round((approved_count / total_utterances) * 100.0, 2) if total_utterances > 0 else 0.0
        )
        bunker_evaluated = approved_count + bunker_rejected_count
        bunker_failure_rate_pct = (
            round((bunker_rejected_count / bunker_evaluated) * 100.0, 2)
            if bunker_evaluated > 0
            else 0.0
        )
        cb_threshold_pct = float(settings.circuit_breaker_failure_threshold) * 100.0
        circuit_breaker_state = "CLOSED" if bunker_failure_rate_pct <= cb_threshold_pct else "OPEN"

        per_vals = _numeric_values(rows, "per")
        raw_ctc_per_vals = _numeric_values(rows, "raw_ctc_per")
        utmos_vals = _numeric_values(rows, "utmos")
        dnsmos_vals = _numeric_values(rows, "dnsmos")
        sim_vals = _numeric_values(rows, "speaker_sim")
        glottal_vals = _numeric_values(rows, "glottal_stop_score")
        central_vowel_vals = _numeric_values(rows, "central_vowel_f2_score")
        lufs_vals = _numeric_values(rows, "lufs")

        approved_durations = [
            float(r["duration_sec"])
            for r in rows
            if r.get("status") == "APPROVED_PACKAGED"
            and r.get("duration_sec") is not None
            and float(r["duration_sec"]) > 0
        ]
        all_durations = [
            float(r["duration_sec"])
            for r in rows
            if r.get("duration_sec") is not None and float(r["duration_sec"]) > 0
        ]
        if approved_durations:
            estimated_audio_seconds = round(sum(approved_durations), 2)
        elif all_durations:
            estimated_audio_seconds = round(sum(all_durations), 2)
        elif total_opus_bytes > 0 and total_audio_bytes == total_opus_bytes:
            estimated_audio_seconds = round(total_opus_bytes / 12000.0, 2)
        else:
            estimated_audio_seconds = round(total_audio_bytes / 24000.0, 2)

        sr_counts = Counter(
            int(r["sample_rate"]) for r in rows if r.get("sample_rate") is not None
        )
        fmt_counts = Counter(
            str(r["audio_format"]).lower()
            for r in rows
            if r.get("audio_format")
        )
        dominant_sample_rate = (
            sr_counts.most_common(1)[0][0] if sr_counts else int(settings.target_sample_rate)
        )
        dominant_audio_format = (
            fmt_counts.most_common(1)[0][0]
            if fmt_counts
            else str(settings.audio_output_format)
        )

        summary_kpis: dict[str, Any] = {
            "total_utterances": total_utterances,
            "approved_count": approved_count,
            "bunker_rejected_count": bunker_rejected_count,
            "gemini_rejected_count": gemini_rejected_count,
            "pending_count": pending_count,
            "approval_rate_pct": approval_rate_pct,
            "bunker_failure_rate_pct": bunker_failure_rate_pct,
            "circuit_breaker_state": circuit_breaker_state,
            "mean_per": _safe_mean(per_vals),
            "max_per": _safe_max(per_vals),
            "mean_raw_ctc_per": _safe_mean(raw_ctc_per_vals),
            "mean_utmos": _safe_mean(utmos_vals),
            "min_utmos": _safe_min(utmos_vals),
            "mean_dnsmos": _safe_mean(dnsmos_vals),
            "min_dnsmos": _safe_min(dnsmos_vals),
            "mean_speaker_sim": _safe_mean(sim_vals),
            "min_speaker_sim": _safe_min(sim_vals),
            "mean_glottal_stop_score": _safe_mean(glottal_vals),
            "mean_central_vowel_f2_score": _safe_mean(central_vowel_vals),
            "mean_lufs": _safe_mean(lufs_vals),
            "sample_rate": dominant_sample_rate,
            "audio_format": dominant_audio_format,
            "total_shards": len(shard_inventory),
            "total_audio_bytes": total_audio_bytes,
            "total_opus_bytes": total_opus_bytes,
            "estimated_audio_seconds": estimated_audio_seconds,
        }

        gate_breakdown: dict[str, int] = {key: 0 for key in GATE_KEYS}
        for r in rows:
            status = r.get("status")
            if status == "APPROVED_PACKAGED":
                gate_breakdown["APPROVED_ALL_5_GATES"] += 1
            elif status == "GEMINI_REJECTED":
                gate_breakdown["GEMINI_REJECTED"] += 1
            elif status == "BUNKER_REJECTED":
                gate = r.get("failed_gate")
                if gate in gate_breakdown:
                    gate_breakdown[str(gate)] += 1

        variant_breakdown: dict[str, dict[str, Any]] = {
            variant: _summarize_group([r for r in rows if r.get("variant") == variant])
            for variant in VARIANTS
        }

        by_engine: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            eng = str(r.get("engine_used") or "").strip()
            if eng:
                by_engine.setdefault(eng, []).append(r)
        engines_breakdown: dict[str, dict[str, Any]] = {
            eng: _summarize_group(by_engine[eng])
            for eng in sorted(by_engine)
        }

        by_speaker: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            spk = str(r.get("speaker_id") or "")
            by_speaker.setdefault(spk, []).append(r)

        speaker_breakdown: list[dict[str, Any]] = []
        for spk in sorted(by_speaker):
            summary = _summarize_group(by_speaker[spk])
            speaker_breakdown.append(
                {
                    "speaker_id": spk,
                    "total": summary["total"],
                    "approved": summary["approved"],
                    "rejected": summary["rejected"],
                    "mean_per": summary["mean_per"],
                    "mean_utmos": summary["mean_utmos"],
                    "mean_dnsmos": summary["mean_dnsmos"],
                    "mean_speaker_sim": summary["mean_speaker_sim"],
                }
            )

        scatter_points: list[dict[str, Any]] = []
        per_buckets: dict[str, int] = {k: 0 for k in PER_BUCKET_KEYS}
        utmos_buckets: dict[str, int] = {k: 0 for k in UTMOS_BUCKET_KEYS}

        for r in rows:
            if r.get("per") is not None:
                per_val = float(r["per"])
                utmos_val = float(r["utmos"]) if r.get("utmos") is not None else None
                dnsmos_val = float(r["dnsmos"]) if r.get("dnsmos") is not None else None
                sim_val = float(r["speaker_sim"]) if r.get("speaker_sim") is not None else None
                has_audio = bool(
                    r.get("status") == "APPROVED_PACKAGED" and bool(r.get("shard_name"))
                )
                scatter_points.append(
                    {
                        "id": r.get("id"),
                        "variant": r.get("variant"),
                        "speaker_id": r.get("speaker_id"),
                        "raw_text": r.get("raw_text"),
                        "ipa_phonemes": r.get("ipa_phonemes"),
                        "expected_ipa": r.get("ipa_phonemes") or "",
                        "recognized_ipa": r.get("recognized_ipa") or "",
                        "engine_used": r.get("engine_used") or "",
                        "status": r.get("status"),
                        "failed_gate": r.get("failed_gate"),
                        "reason": r.get("reason"),
                        "shard_name": r.get("shard_name"),
                        "has_audio": has_audio,
                        "has_opus": has_audio,
                        "per": per_val,
                        "raw_ctc_per": r.get("raw_ctc_per"),
                        "glottal_stop_score": r.get("glottal_stop_score"),
                        "central_vowel_f2_score": r.get("central_vowel_f2_score"),
                        "utmos": utmos_val,
                        "dnsmos": dnsmos_val,
                        "speaker_sim": sim_val,
                        "sample_rate": r.get("sample_rate"),
                        "audio_format": r.get("audio_format"),
                        "duration_sec": r.get("duration_sec"),
                        "lufs": r.get("lufs"),
                    }
                )
                per_buckets[_bucket_per(per_val)] += 1
            if r.get("utmos") is not None:
                utmos_buckets[_bucket_utmos(float(r["utmos"]))] += 1

        utterances = self._filter_utterances(
            rows=rows,
            status_filter=status_filter,
            variant_filter=variant_filter,
            search_query=search_query,
            limit=limit,
        )

        return {
            "generated_at": generated_at,
            "summary_kpis": summary_kpis,
            "gate_breakdown": gate_breakdown,
            "variant_breakdown": variant_breakdown,
            "engines_breakdown": engines_breakdown,
            "speaker_breakdown": speaker_breakdown,
            "quality_distributions": {
                "scatter_points": scatter_points,
                "per_buckets": per_buckets,
                "utmos_buckets": utmos_buckets,
            },
            "shard_inventory": shard_inventory,
            "utterances": utterances,
        }

    def extract_audio_with_format(
        self,
        utterance_id: str,
        shard_name: Optional[str] = None,
    ) -> tuple[bytes, str, str]:
        """Extract `.flac`, `.wav`, or legacy `.opus` audio bytes and return (bytes, fmt, mime)."""
        if not self.output_dir.exists():
            raise FileNotFoundError(f"Shard output directory does not exist: {self.output_dir}")

        try:
            stem = _sanitize_member_stem(utterance_id)
        except ValueError as exc:
            raise FileNotFoundError(f"Invalid utterance id '{utterance_id}'") from exc

        target_map = {f"{stem}.{ext}": ext for ext in _AUDIO_EXTENSION_PRIORITY}
        if shard_name is not None:
            safe_shard = Path(shard_name).name
            candidate_shards = [self.output_dir / safe_shard]
        else:
            candidate_shards = WebDatasetPackager(self.output_dir).list_shards()
            if not candidate_shards:
                candidate_shards = sorted(self.output_dir.glob("*.tar"))

        for shard_path in candidate_shards:
            if not shard_path.is_file():
                continue
            try:
                with tarfile.open(shard_path, "r") as tf:
                    matches: dict[str, tarfile.TarInfo] = {}
                    for member in tf.getmembers():
                        if not member.isfile():
                            continue
                        norm_name = member.name.lstrip("./")
                        if norm_name in target_map:
                            matches[target_map[norm_name]] = member
                    for ext in _AUDIO_EXTENSION_PRIORITY:
                        member = matches.get(ext)
                        if member is not None:
                            extracted = tf.extractfile(member)
                            if extracted is not None:
                                payload = extracted.read()
                                detected_fmt, mime = detect_audio_format(payload, fallback_ext=ext)
                                return payload, detected_fmt, mime
            except (tarfile.TarError, OSError):
                continue

        raise FileNotFoundError(
            f"Audio member '{stem}.(flac|wav|opus)' not found in '{self.output_dir}'."
        )

    def extract_audio_from_shard(
        self,
        utterance_id: str,
        shard_name: Optional[str] = None,
    ) -> bytes:
        """Extract lossless `.flac`/`.wav` (or legacy `.opus`) bytes for `utterance_id`."""
        payload, _, _ = self.extract_audio_with_format(utterance_id, shard_name=shard_name)
        return payload

    def extract_opus_from_shard(
        self,
        utterance_id: str,
        shard_name: Optional[str] = None,
    ) -> bytes:
        """Backward-compatible alias for `extract_audio_from_shard`."""
        return self.extract_audio_from_shard(utterance_id, shard_name=shard_name)

    @staticmethod
    def _render_markdown(report: dict[str, Any]) -> str:
        kpis = report["summary_kpis"]
        gates = report["gate_breakdown"]
        variants = report["variant_breakdown"]
        engines = report.get("engines_breakdown", {})
        speakers = report["speaker_breakdown"]
        shards = report["shard_inventory"]
        dists = report["quality_distributions"]

        lines: list[str] = [
            "# TupiLingo Voice Pipeline v2 — Audit Report",
            "",
            f"- **Generated At (UTC):** `{report['generated_at']}`",
            f"- **Execution Mode:** `{settings.execution_mode}`",
            f"- **Audio Format / Sample Rate:** `{kpis.get('audio_format', 'flac')}` @ `{kpis.get('sample_rate', 24000)} Hz`",
            f"- **Circuit Breaker State:** `{kpis['circuit_breaker_state']}` "
            f"(Bunker failure rate: `{kpis['bunker_failure_rate_pct']}%` / SLA `<= {float(settings.circuit_breaker_failure_threshold) * 100.0:.1f}%`)",
            "",
            "## Summary KPIs",
            "",
            "| Metric | Value |",
            "| --- | ---: |",
            f"| Total Utterances | {kpis['total_utterances']} |",
            f"| Approved & Packaged | {kpis['approved_count']} |",
            f"| Bunker Rejected | {kpis['bunker_rejected_count']} |",
            f"| Gemini Pre-Audit Rejected | {kpis['gemini_rejected_count']} |",
            f"| Pending / Stage 1 | {kpis['pending_count']} |",
            f"| Overall Approval Rate (%) | {kpis['approval_rate_pct']:.2f}% |",
            f"| Bunker Failure Rate (%) | {kpis['bunker_failure_rate_pct']:.2f}% |",
            f"| Mean / Max Weighted PER | {kpis['mean_per']:.4f} / {kpis['max_per']:.4f} |",
            f"| Mean Raw CTC PER | {kpis.get('mean_raw_ctc_per', 0.0):.4f} |",
            f"| Mean / Min UTMOS | {kpis['mean_utmos']:.4f} / {kpis['min_utmos']:.4f} |",
            f"| Mean / Min DNSMOS | {kpis['mean_dnsmos']:.4f} / {kpis['min_dnsmos']:.4f} |",
            f"| Mean / Min Speaker Sim | {kpis['mean_speaker_sim']:.4f} / {kpis['min_speaker_sim']:.4f} |",
            f"| Mean Glottal Stop Score (`/ʔ/`) | {kpis.get('mean_glottal_stop_score', 0.0):.4f} |",
            f"| Mean Central Vowel F2 Score (`/ɨ/`) | {kpis.get('mean_central_vowel_f2_score', 0.0):.4f} |",
            f"| Mean Integrated Loudness (LUFS) | {kpis.get('mean_lufs', 0.0):.2f} |",
            f"| Total WebDataset Shards | {kpis['total_shards']} |",
            f"| Total Audio Bytes ({str(kpis.get('audio_format', 'flac')).upper()}) | {kpis.get('total_audio_bytes', 0)} |",
            f"| Real Audio Duration (s) | {kpis['estimated_audio_seconds']:.2f} |",
            "",
            "## 5-Gate Security Bunker & Pre-Audit Breakdown",
            "",
            "| Gate / Outcome | Count |",
            "| --- | ---: |",
        ]
        for gate_name in GATE_KEYS:
            lines.append(f"| `{gate_name}` | {gates.get(gate_name, 0)} |")

        lines.extend(
            [
                "",
                "## Linguistic Variant Breakdown",
                "",
                "| Variant | Total | Approved | Rejected | Approval % | Mean PER | Mean UTMOS | Mean DNSMOS | Mean Speaker Sim | Mean Glottal `/ʔ/` | Mean `/ɨ/` F2 |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for v_name in VARIANTS:
            v = variants[v_name]
            lines.append(
                f"| `{v_name}` | {v['total']} | {v['approved']} | {v['rejected']} | "
                f"{v['approval_rate_pct']:.2f}% | {v['mean_per']:.4f} | {v['mean_utmos']:.4f} | "
                f"{v['mean_dnsmos']:.4f} | {v['mean_speaker_sim']:.4f} | "
                f"{v.get('mean_glottal_stop_score', 0.0):.4f} | {v.get('mean_central_vowel_f2_score', 0.0):.4f} |"
            )

        lines.extend(
            [
                "",
                "## Synthesis Engine Breakdown",
                "",
                "| Engine | Total | Approved | Rejected | Approval % | Mean PER | Mean DNSMOS | Mean Speaker Sim |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        if engines:
            for eng_name, eng in engines.items():
                lines.append(
                    f"| `{eng_name}` | {eng['total']} | {eng['approved']} | {eng['rejected']} | "
                    f"{eng['approval_rate_pct']:.2f}% | {eng['mean_per']:.4f} | "
                    f"{eng['mean_dnsmos']:.4f} | {eng['mean_speaker_sim']:.4f} |"
                )
        else:
            lines.append("| _(none)_ | 0 | 0 | 0 | 0.00% | 0.0000 | 0.0000 | 0.0000 |")

        lines.extend(
            [
                "",
                "## Speaker Breakdown",
                "",
                "| Speaker ID | Total | Approved | Rejected | Mean PER | Mean UTMOS | Mean DNSMOS | Mean Speaker Sim |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        if speakers:
            for spk in speakers:
                lines.append(
                    f"| `{spk['speaker_id']}` | {spk['total']} | {spk['approved']} | {spk['rejected']} | "
                    f"{spk['mean_per']:.4f} | {spk['mean_utmos']:.4f} | {spk['mean_dnsmos']:.4f} | "
                    f"{spk['mean_speaker_sim']:.4f} |"
                )
        else:
            lines.append("| _(none)_ | 0 | 0 | 0 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |")

        lines.extend(
            [
                "",
                "## Quality Distributions",
                "",
                "### Weighted PER Buckets",
                "",
                "| Bucket | Count |",
                "| --- | ---: |",
            ]
        )
        for bucket in PER_BUCKET_KEYS:
            lines.append(f"| `{bucket}` | {dists['per_buckets'].get(bucket, 0)} |")

        lines.extend(
            [
                "",
                "### UTMOS Buckets",
                "",
                "| Bucket | Count |",
                "| --- | ---: |",
            ]
        )
        for bucket in UTMOS_BUCKET_KEYS:
            lines.append(f"| `{bucket}` | {dists['utmos_buckets'].get(bucket, 0)} |")

        lines.extend(
            [
                "",
                "## WebDataset Shard Inventory",
                "",
                "| Shard Name | Size (bytes) | Utterances | Audio Bytes | Formats | Path |",
                "| --- | ---: | ---: | ---: | --- | --- |",
            ]
        )
        if shards:
            for s in shards:
                fmt_str = ", ".join(f"{k}:{v}" for k, v in (s.get("formats") or {}).items()) or "-"
                lines.append(
                    f"| `{s['shard_name']}` | {s['size_bytes']} | {s['utterance_count']} | "
                    f"{s.get('audio_bytes', 0)} | `{fmt_str}` | `{s['path']}` |"
                )
        else:
            lines.append("| _(none)_ | 0 | 0 | 0 | - | - |")

        utterance_rows = report["utterances"][:50]
        lines.extend(["", "## Phonetic Audit Snapshot (Expected vs Recognized IPA)", ""])
        if utterance_rows:
            lines.extend(
                [
                    "| ID | Engine | Status | Expected IPA | Recognized IPA | PER | Glottal | `/ɨ/` F2 |",
                    "| --- | --- | --- | --- | --- | ---: | ---: | ---: |",
                ]
            )
            for u in utterance_rows:
                per_str = f"{u['per']:.4f}" if u.get("per") is not None else "-"
                gl_str = f"{u['glottal_stop_score']:.2f}" if u.get("glottal_stop_score") is not None else "-"
                cv_str = f"{u['central_vowel_f2_score']:.2f}" if u.get("central_vowel_f2_score") is not None else "-"
                exp_ipa = str(u.get("expected_ipa") or u.get("ipa_phonemes") or "").replace("|", "\\|")
                rec_ipa = str(u.get("recognized_ipa") or "-").replace("|", "\\|")
                eng_str = str(u.get("engine_used") or "-")
                lines.append(
                    f"| `{u['id']}` | `{eng_str}` | `{u['status']}` | `{exp_ipa}` | `{rec_ipa}` | "
                    f"{per_str} | {gl_str} | {cv_str} |"
                )
        else:
            lines.append("_No utterances recorded._")

        rejected_rows = [
            u
            for u in report["utterances"]
            if u.get("status") in ("GEMINI_REJECTED", "BUNKER_REJECTED")
        ]
        lines.extend(["", "## Rejections & Diagnostic Log", ""])
        if rejected_rows:
            lines.extend(
                [
                    "| ID | Variant | Status | Failed Gate | PER | Speaker Sim | Reason |",
                    "| --- | --- | --- | --- | ---: | ---: | --- |",
                ]
            )
            for u in rejected_rows:
                per_str = f"{u['per']:.4f}" if u.get("per") is not None else "-"
                sim_str = f"{u['speaker_sim']:.4f}" if u.get("speaker_sim") is not None else "-"
                gate_str = u.get("failed_gate") or "-"
                reason = str(u.get("reason") or "").replace("|", "\\|")
                lines.append(
                    f"| `{u['id']}` | `{u['variant']}` | `{u['status']}` | `{gate_str}` | "
                    f"{per_str} | {sim_str} | {reason} |"
                )
        else:
            lines.append("_No rejected utterances recorded._")

        lines.append("")
        return "\n".join(lines)

    async def export_json_and_markdown(
        self,
        json_path: Optional[Path] = None,
        md_path: Optional[Path] = None,
    ) -> tuple[Path, Path]:
        """Persist pipeline_audit_report.json and pipeline_audit_report.md to output_dir."""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        target_json = (
            Path(json_path)
            if json_path is not None
            else self.output_dir / "pipeline_audit_report.json"
        )
        target_md = (
            Path(md_path)
            if md_path is not None
            else self.output_dir / "pipeline_audit_report.md"
        )
        target_json.parent.mkdir(parents=True, exist_ok=True)
        target_md.parent.mkdir(parents=True, exist_ok=True)

        report = await self.build_report(limit=10000)
        target_json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        target_md.write_text(
            self._render_markdown(report),
            encoding="utf-8",
        )
        return target_json, target_md

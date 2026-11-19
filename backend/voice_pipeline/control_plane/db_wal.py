"""Asynchronous SQLite WAL checkpoint persistence for the TupiLingo voice pipeline."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Optional, Sequence, Union

import aiosqlite

from voice_pipeline.config import settings
from voice_pipeline.schemas import SecurityMetrics, UtteranceItem

_V2_AUDIT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("engine_used", "TEXT"),
    ("recognized_ipa", "TEXT"),
    ("raw_ctc_per", "REAL"),
    ("glottal_stop_score", "REAL"),
    ("central_vowel_f2_score", "REAL"),
    ("sample_rate", "INTEGER"),
    ("audio_format", "TEXT"),
    ("duration_sec", "REAL"),
    ("lufs", "REAL"),
    ("diagnostics_json", "TEXT"),
)

VALID_STATUSES: frozenset[str] = frozenset(
    {
        "PENDING",
        "STAGE1_SYNTHESIZED",
        "GEMINI_REJECTED",
        "BUNKER_REJECTED",
        "APPROVED_PACKAGED",
    }
)

CANONICAL_STATUS_ORDER: tuple[str, ...] = (
    "PENDING",
    "STAGE1_SYNTHESIZED",
    "GEMINI_REJECTED",
    "BUNKER_REJECTED",
    "APPROVED_PACKAGED",
)


def _utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(timezone.utc).isoformat()


class AsyncWALCheckpointDB:
    """Async SQLite WAL checkpoint store tracking per-utterance pipeline state."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path: Path = Path(db_path) if db_path is not None else Path(settings.sqlite_wal_path)
        self._conn: Optional[aiosqlite.Connection] = None
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> "AsyncWALCheckpointDB":
        await self.initialize()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("AsyncWALCheckpointDB is not initialized; call await initialize() first.")
        return self._conn

    async def initialize(self) -> None:
        """Open the SQLite database, enable WAL mode, and ensure schema exists."""
        async with self._lock:
            if self._conn is not None:
                return
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = await aiosqlite.connect(str(self.db_path))
            conn.row_factory = aiosqlite.Row
            try:
                await conn.execute("PRAGMA journal_mode=WAL;")
                await conn.execute("PRAGMA synchronous=NORMAL;")
                await conn.execute("PRAGMA busy_timeout=5000;")
                await conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS utterances (
                        id TEXT PRIMARY KEY,
                        variant TEXT NOT NULL,
                        speaker_id TEXT NOT NULL,
                        raw_text TEXT NOT NULL,
                        ipa_phonemes TEXT NOT NULL,
                        status TEXT NOT NULL,
                        failed_gate TEXT,
                        reason TEXT,
                        per REAL,
                        utmos REAL,
                        dnsmos REAL,
                        speaker_sim REAL,
                        shard_name TEXT,
                        engine_used TEXT,
                        recognized_ipa TEXT,
                        raw_ctc_per REAL,
                        glottal_stop_score REAL,
                        central_vowel_f2_score REAL,
                        sample_rate INTEGER,
                        audio_format TEXT,
                        duration_sec REAL,
                        lufs REAL,
                        diagnostics_json TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    """
                )
                async with conn.execute("PRAGMA table_info(utterances);") as cursor:
                    existing_columns = {str(row[1]) for row in await cursor.fetchall()}
                for col_name, col_type in _V2_AUDIT_COLUMNS:
                    if col_name not in existing_columns:
                        await conn.execute(
                            f"ALTER TABLE utterances ADD COLUMN {col_name} {col_type};"
                        )
                await conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_utterances_status ON utterances(status);"
                )
                await conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_utterances_engine ON utterances(engine_used);"
                )
                await conn.commit()
            except Exception:
                await conn.close()
                raise
            self._conn = conn

    async def close(self) -> None:
        """Close the active SQLite connection cleanly."""
        async with self._lock:
            if self._conn is not None:
                await self._conn.close()
                self._conn = None

    async def verify_wal_mode(self) -> str:
        """Query PRAGMA journal_mode and return the active journal mode in lowercase."""
        conn = self._require_conn()
        async with self._lock:
            async with conn.execute("PRAGMA journal_mode;") as cursor:
                row = await cursor.fetchone()
        return str(row[0]).lower() if row is not None else ""

    async def upsert_utterances(self, items: Sequence[UtteranceItem]) -> None:
        """Insert new utterances as PENDING or refresh metadata while preserving checkpoint status."""
        if not items:
            return
        conn = self._require_conn()
        now = _utc_now_iso()
        rows = [
            (
                item.id,
                item.variant,
                item.speaker_id,
                item.raw_text,
                item.ipa_phonemes,
                "PENDING",
                now,
                now,
            )
            for item in items
        ]
        sql = """
            INSERT INTO utterances (
                id, variant, speaker_id, raw_text, ipa_phonemes,
                status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                variant = excluded.variant,
                speaker_id = excluded.speaker_id,
                raw_text = excluded.raw_text,
                ipa_phonemes = excluded.ipa_phonemes,
                updated_at = excluded.updated_at;
        """
        async with self._lock:
            await conn.executemany(sql, rows)
            await conn.commit()

    async def update_state(
        self,
        utterance_id: str,
        status: str,
        failed_gate: Optional[str] = None,
        reason: Optional[str] = None,
        per: Optional[float] = None,
        utmos: Optional[float] = None,
        dnsmos: Optional[float] = None,
        speaker_sim: Optional[float] = None,
        shard_name: Optional[str] = None,
        ipa_phonemes: Optional[str] = None,
        security_metrics: Optional[SecurityMetrics] = None,
        *,
        engine_used: Optional[str] = None,
        recognized_ipa: Optional[str] = None,
        raw_ctc_per: Optional[float] = None,
        glottal_stop_score: Optional[float] = None,
        central_vowel_f2_score: Optional[float] = None,
        sample_rate: Optional[int] = None,
        audio_format: Optional[str] = None,
        duration_sec: Optional[float] = None,
        lufs: Optional[float] = None,
        diagnostics_json: Optional[Union[str, dict[str, Any], list[Any]]] = None,
    ) -> None:
        """Transition an utterance checkpoint status and persist v2 acoustic/audit telemetry."""
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid checkpoint status '{status}'. Expected one of {sorted(VALID_STATUSES)}.")

        if security_metrics is not None:
            per = security_metrics.per if per is None else per
            utmos = security_metrics.utmos if utmos is None else utmos
            dnsmos = security_metrics.dnsmos if dnsmos is None else dnsmos
            speaker_sim = security_metrics.speaker_sim if speaker_sim is None else speaker_sim
            raw_ctc_per = (
                getattr(security_metrics, "raw_ctc_per", None)
                if raw_ctc_per is None
                else raw_ctc_per
            )
            glottal_stop_score = (
                getattr(security_metrics, "glottal_stop_score", None)
                if glottal_stop_score is None
                else glottal_stop_score
            )
            central_vowel_f2_score = (
                getattr(security_metrics, "central_vowel_f2_score", None)
                if central_vowel_f2_score is None
                else central_vowel_f2_score
            )
            lufs = getattr(security_metrics, "lufs", None) if lufs is None else lufs

        serialized_diagnostics: Optional[str] = None
        if diagnostics_json is not None:
            serialized_diagnostics = (
                diagnostics_json
                if isinstance(diagnostics_json, str)
                else json.dumps(diagnostics_json, ensure_ascii=False)
            )

        conn = self._require_conn()
        assignments = ["status = ?", "updated_at = ?"]
        params: list[Any] = [status, _utc_now_iso()]

        if status in ("PENDING", "STAGE1_SYNTHESIZED", "APPROVED_PACKAGED") and failed_gate is None:
            assignments.append("failed_gate = NULL")
        elif failed_gate is not None:
            assignments.append("failed_gate = ?")
            params.append(failed_gate)

        if status == "APPROVED_PACKAGED" and reason is None:
            assignments.append("reason = NULL")

        optional_updates: tuple[tuple[str, Any], ...] = (
            ("reason", reason),
            ("per", per),
            ("utmos", utmos),
            ("dnsmos", dnsmos),
            ("speaker_sim", speaker_sim),
            ("shard_name", shard_name),
            ("ipa_phonemes", ipa_phonemes),
            ("engine_used", engine_used),
            ("recognized_ipa", recognized_ipa),
            ("raw_ctc_per", raw_ctc_per),
            ("glottal_stop_score", glottal_stop_score),
            ("central_vowel_f2_score", central_vowel_f2_score),
            ("sample_rate", sample_rate),
            ("audio_format", audio_format),
            ("duration_sec", duration_sec),
            ("lufs", lufs),
            ("diagnostics_json", serialized_diagnostics),
        )
        for col, val in optional_updates:
            if val is not None:
                assignments.append(f"{col} = ?")
                params.append(val)

        params.append(utterance_id)
        sql = f"UPDATE utterances SET {', '.join(assignments)} WHERE id = ?;"

        async with self._lock:
            cursor = await conn.execute(sql, params)
            if cursor.rowcount == 0:
                raise KeyError(f"Utterance '{utterance_id}' not found in WAL checkpoint DB.")
            await conn.commit()

    async def get_utterance(self, utterance_id: str) -> Optional[dict[str, Any]]:
        """Fetch a single utterance checkpoint row as a dictionary, or None if missing."""
        conn = self._require_conn()
        async with self._lock:
            async with conn.execute("SELECT * FROM utterances WHERE id = ?;", (utterance_id,)) as cursor:
                row = await cursor.fetchone()
        return dict(row) if row is not None else None

    async def get_pending_or_interrupted(self) -> list[dict[str, Any]]:
        """Return utterances in PENDING or STAGE1_SYNTHESIZED state for crash recovery."""
        conn = self._require_conn()
        async with self._lock:
            async with conn.execute(
                """
                SELECT * FROM utterances
                WHERE status IN ('PENDING', 'STAGE1_SYNTHESIZED')
                ORDER BY created_at ASC, id ASC;
                """
            ) as cursor:
                rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def get_stats(self) -> dict[str, int]:
        """Return utterance counts grouped across all canonical checkpoint statuses."""
        conn = self._require_conn()
        counts = {status: 0 for status in CANONICAL_STATUS_ORDER}
        async with self._lock:
            async with conn.execute("SELECT status, COUNT(*) AS cnt FROM utterances GROUP BY status;") as cursor:
                rows = await cursor.fetchall()
        for row in rows:
            counts[str(row["status"])] = int(row["cnt"])
        return counts

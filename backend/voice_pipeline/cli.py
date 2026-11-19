"""Consolidated CLI runner and Observatory launcher for the TupiLingo v2 voice pipeline."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any, Optional

import httpx

from voice_pipeline.config import settings
from voice_pipeline.control_plane.circuit_breaker import BunkerCircuitBreaker
from voice_pipeline.control_plane.db_wal import AsyncWALCheckpointDB
from voice_pipeline.control_plane.orchestrator import PingPongVoiceOrchestrator
from voice_pipeline.control_plane.rag_extractor import TupiCorpusExtractor
from voice_pipeline.control_plane.webdataset_packager import WebDatasetPackager
from voice_pipeline.report_exporter import PipelineReportExporter
from voice_pipeline.schemas import (
    AudioFormat,
    EngineChoice,
    TupiVariant,
    UtteranceItem,
)

FINAL_STATUSES: frozenset[str] = frozenset(
    {"APPROVED_PACKAGED", "GEMINI_REJECTED", "BUNKER_REJECTED"}
)


def _should_use_remote(
    *,
    use_remote: Optional[bool],
    data_plane_app: Optional[Any],
    remote_url: Optional[str],
) -> bool:
    if use_remote is not None:
        return bool(use_remote)
    if data_plane_app is not None:
        return False
    if remote_url is not None:
        return True
    return settings.execution_mode == "REMOTE_GPU"


async def run_consolidated_batch(
    batch_size: int = 20,
    variant: Optional[TupiVariant] = None,
    engine: Optional[EngineChoice] = None,
    audio_format: Optional[AudioFormat] = None,
    db_path: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    data_plane_app: Optional[Any] = None,
    use_remote: Optional[bool] = None,
    remote_url: Optional[str] = None,
    max_concurrency: int = 2,
) -> dict[str, Any]:
    """Run an incremental single-pass v2 synthesis & 5-Gate Bunker batch and export audit reports."""
    resolved_db = Path(db_path) if db_path is not None else Path(settings.sqlite_wal_path)
    resolved_output = Path(output_dir) if output_dir is not None else Path(settings.output_dir)
    resolved_format: AudioFormat = audio_format or settings.audio_output_format
    resolved_engine: EngineChoice = engine or settings.synthesis_engine
    resolved_remote_url = (remote_url or settings.rtx_data_plane_url).rstrip("/")
    remote_mode = _should_use_remote(
        use_remote=use_remote,
        data_plane_app=data_plane_app,
        remote_url=remote_url,
    )

    variants: tuple[TupiVariant, ...] = (
        (variant,) if variant is not None else ("TUPI_CLASSICO", "TUPI_REVITALIZADO")
    )
    pool = TupiCorpusExtractor().extract_all(limit=None, variants=variants)

    async with AsyncWALCheckpointDB(db_path=resolved_db) as db:
        selected: list[UtteranceItem] = []
        for candidate in pool:
            if len(selected) >= max(0, int(batch_size)):
                break
            existing = await db.get_utterance(candidate.id)
            if existing is not None and existing.get("status") in FINAL_STATUSES:
                continue
            selected.append(candidate)

        if remote_mode:
            if resolved_remote_url.startswith("https://") or "trycloudflare.com" in resolved_remote_url:
                from voice_pipeline.control_plane.colab_bridge_manager import ColabBridgeManager

                ColabBridgeManager(
                    base_url=resolved_remote_url,
                    auth_token=settings.colab_auth_token,
                )
            client_cm = httpx.AsyncClient(
                base_url=resolved_remote_url,
                headers=settings.remote_headers(),
                timeout=180.0,
            )
        else:
            has_dp_route = (
                data_plane_app is not None
                and (
                    not hasattr(data_plane_app, "routes")
                    or any(
                        getattr(r, "path", None) in ("/synthesize_and_verify", "/health")
                        for r in data_plane_app.routes
                    )
                )
            )
            if has_dp_route:
                target_app = data_plane_app
            else:
                from voice_pipeline.data_plane.app import app as default_data_plane_app

                target_app = default_data_plane_app
            client_cm = httpx.AsyncClient(
                transport=httpx.ASGITransport(app=target_app),
                base_url="http://127.0.0.1:8000",
                timeout=180.0,
            )

        circuit_breaker = BunkerCircuitBreaker(
            failure_threshold=settings.circuit_breaker_failure_threshold,
            min_batch_size=settings.circuit_breaker_min_batch_size,
        )
        packager = WebDatasetPackager(
            output_dir=resolved_output,
            audio_format=resolved_format,
        )

        try:
            async with client_cm as client:
                orchestrator = PingPongVoiceOrchestrator(
                    client=client,
                    db=db,
                    packager=packager,
                    circuit_breaker=circuit_breaker,
                    max_concurrency=max_concurrency,
                    engine=resolved_engine,
                    audio_format=resolved_format,
                )
                if selected:
                    await orchestrator.process_batch(selected)
        finally:
            packager.close()

    exporter = PipelineReportExporter(db_path=resolved_db, output_dir=resolved_output)
    await exporter.export_json_and_markdown()
    return await exporter.build_report()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="TupiLingo Voice Pipeline v2 CLI & Control Plane Observatory runner."
    )
    parser.add_argument("--batch-size", type=int, default=20, help="New utterances to synthesize.")
    parser.add_argument(
        "--variant",
        choices=["TUPI_CLASSICO", "TUPI_REVITALIZADO"],
        default=None,
        help="Optional linguistic variant filter.",
    )
    parser.add_argument(
        "--engine",
        choices=["auto", "kokoro_ipa", "mms_grn_direct", "mms_grn_seedvc", "test_mock"],
        default=None,
        help="Synthesis engine override (default from settings.synthesis_engine).",
    )
    parser.add_argument(
        "--audio-format",
        choices=["flac", "wav"],
        default=None,
        help="Lossless output format (default from settings.audio_output_format).",
    )
    parser.add_argument(
        "--remote-url",
        type=str,
        default=None,
        help="Google Colab Tesla T4 Data Plane (settings.rtx_data_plane_url).",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=2,
        help="Max concurrent /synthesize_and_verify requests (default: 2).",
    )
    parser.add_argument(
        "--export-only",
        action="store_true",
        help="Export JSON and Markdown audit reports without running synthesis.",
    )
    parser.add_argument(
        "--serve-dashboard",
        action="store_true",
        help="Launch standalone Control Plane Observatory (create_dashboard_app) on 127.0.0.1:8050.",
    )
    parser.add_argument("--port", type=int, default=8050, help="Observatory server port.")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Observatory server host.")
    parser.add_argument(
        "--use-remote",
        action="store_true",
        default=None,
        help="Force HTTP calls to --remote-url / settings.rtx_data_plane_url.",
    )
    parser.add_argument(
        "--local-asgi",
        action="store_true",
        help="Run against in-process Data Plane ASGI app instead of remote HTTP tunnel.",
    )
    return parser


def main() -> None:
    """CLI entrypoint for batch synthesis, report export, and Observatory serving."""
    args = _build_parser().parse_args()

    if args.serve_dashboard:
        import uvicorn
        from voice_pipeline.dashboard.router import create_dashboard_app

        observatory_app = create_dashboard_app(remote_url=args.remote_url)
        uvicorn.run(observatory_app, host=args.host, port=args.port)
        return

    if args.export_only:
        async def _run_export() -> dict[str, Any]:
            exporter = PipelineReportExporter()
            await exporter.export_json_and_markdown()
            return await exporter.build_report()

        report = asyncio.run(_run_export())
    else:
        resolved_use_remote: Optional[bool]
        if args.local_asgi:
            resolved_use_remote = False
        elif args.use_remote:
            resolved_use_remote = True
        else:
            resolved_use_remote = None

        report = asyncio.run(
            run_consolidated_batch(
                batch_size=args.batch_size,
                variant=args.variant,
                engine=args.engine,
                audio_format=args.audio_format,
                use_remote=resolved_use_remote,
                remote_url=args.remote_url,
                max_concurrency=args.concurrency,
            )
        )

    print(
        json.dumps(
            {
                "generated_at": report["generated_at"],
                "summary_kpis": report["summary_kpis"],
                "gate_breakdown": report["gate_breakdown"],
                "engines_breakdown": report.get("engines_breakdown", {}),
                "shard_inventory": report["shard_inventory"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()

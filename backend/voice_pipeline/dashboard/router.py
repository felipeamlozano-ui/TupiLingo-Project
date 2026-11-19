"""FastAPI router and standalone Node 1 Observatory app for TupiLingo Voice Pipeline v2."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
import httpx
from pydantic import BaseModel, Field

from voice_pipeline.config import settings
from voice_pipeline.control_plane.circuit_breaker import CircuitBreakerOpenError
from voice_pipeline.report_exporter import PipelineReportExporter
from voice_pipeline.schemas import (
    AudioFormat,
    EngineChoice,
    TTSSpeakRequest,
    TrainTupiModelRequest,
    TupiVariant,
)

_TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "dashboard.html"


class BatchTriggerRequest(BaseModel):
    """Payload to trigger a v2 single-pass synthesis & 5-Gate verification batch."""

    batch_size: int = Field(default=8, ge=1, le=200)
    variant: Optional[TupiVariant] = None
    engine: Optional[EngineChoice] = None
    audio_format: Optional[AudioFormat] = None
    use_remote: Optional[bool] = None


class LoopStartRequest(BaseModel):
    """Payload to start a continuous multi-iteration audio generation loop."""

    loop_size: int = Field(default=10, ge=1, le=500)
    batch_size: int = Field(default=8, ge=1, le=100)
    variant: Optional[TupiVariant] = None
    engine: Optional[EngineChoice] = None
    audio_format: Optional[AudioFormat] = None
    use_remote: Optional[bool] = None
    stop_on_error: bool = False


def _default_bunker_thresholds() -> dict[str, float]:
    return {
        "max_weighted_per": float(settings.bunker_max_weighted_per),
        "min_utmos": float(settings.bunker_min_utmos),
        "min_dnsmos": float(settings.bunker_min_dnsmos),
        "min_speaker_sim": float(settings.bunker_min_speaker_sim),
    }


def _resolve_data_plane_app(
    explicit_app: Optional[Any],
    request: Request,
) -> Optional[Any]:
    """Return explicit in-process Data Plane app or request.app if it exposes Data Plane routes."""
    if explicit_app is not None:
        return explicit_app
    app_obj = getattr(request, "app", None)
    if app_obj is not None:
        route_paths = {
            getattr(route, "path", None) for route in getattr(app_obj, "routes", [])
        }
        if "/synthesize_and_verify" in route_paths or "/stage1_raw_synthesis" in route_paths:
            return app_obj
    return None


async def _fetch_node2_telemetry(
    *,
    remote_url: str,
    target_app: Optional[Any],
    model_pool: Optional[Any],
    cache_manager: Optional[Any],
) -> dict[str, Any]:
    """Fetch live GPU & speaker telemetry from Google Colab Tesla T4 Data Plane with offline fallback."""
    vram_total = float(settings.vram_total_mb)
    vram_floor = float(settings.vram_safety_floor_mb)
    base_payload: dict[str, Any] = {
        "tunnel_online": False,
        "node2_status": "OFFLINE",
        "remote_url": remote_url,
        "colab_bridge_url": remote_url,
        "device": "Tesla T4",
        "vram_total_mb": vram_total,
        "vram_safety_floor_mb": vram_floor,
        "vram_budget_mb": max(0.0, vram_total - vram_floor),
        "vram_used_mb": 0.0,
        "active_cache_tokens": (
            cache_manager.active_tokens_count() if cache_manager is not None else 0
        ),
        "node2_tailscale_ip": settings.node2_tailscale_ip,
        "local_tunnel_port": settings.local_tunnel_port,
        "remote_tunnel_port": settings.remote_tunnel_port,
        "execution_mode": settings.execution_mode,
        "synthesis_engine": settings.synthesis_engine,
        "audio_output_format": settings.audio_output_format,
        "available_speakers": [],
        "trainer_status": None,
        "bunker_thresholds": _default_bunker_thresholds(),
    }

    if model_pool is not None:
        try:
            pool_telemetry = model_pool.get_telemetry()
            if isinstance(pool_telemetry, dict):
                base_payload.update(pool_telemetry)
                base_payload["tunnel_online"] = True
                base_payload["node2_status"] = "ONLINE"
        except Exception:
            pass

    if target_app is not None:
        client_cm = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=target_app),
            base_url="http://127.0.0.1:8000",
            timeout=2.5,
        )
    else:
        client_cm = httpx.AsyncClient(
            base_url=remote_url,
            headers=settings.remote_headers(),
            timeout=2.5,
        )

    try:
        async with client_cm as client:
            health_resp = await client.get("/health")
            if health_resp.status_code == 200:
                health_data = health_resp.json()
                if isinstance(health_data, dict):
                    base_payload.update(health_data)
                base_payload["tunnel_online"] = True
                base_payload["node2_status"] = "ONLINE"

                try:
                    spk_resp = await client.get("/speakers")
                    if spk_resp.status_code == 200:
                        spk_data = spk_resp.json()
                        if isinstance(spk_data, dict) and "speakers" in spk_data:
                            base_payload["available_speakers"] = spk_data["speakers"]
                        elif isinstance(spk_data, list):
                            base_payload["available_speakers"] = spk_data
                except (httpx.HTTPError, ValueError):
                    pass

                try:
                    train_resp = await client.get("/train_status")
                    if train_resp.status_code == 200:
                        train_data = train_resp.json()
                        if isinstance(train_data, dict):
                            base_payload["trainer_status"] = train_data
                except (httpx.HTTPError, ValueError):
                    pass
    except (httpx.HTTPError, ValueError):
        pass

    vram_total_mb = float(base_payload.get("vram_total_mb", vram_total))
    vram_safety_floor_mb = float(base_payload.get("vram_safety_floor_mb", vram_floor))
    base_payload["vram_total_mb"] = vram_total_mb
    base_payload["vram_safety_floor_mb"] = vram_safety_floor_mb
    base_payload["vram_budget_mb"] = float(
        base_payload.get("vram_budget_mb", max(0.0, vram_total_mb - vram_safety_floor_mb))
    )
    return base_payload


async def _serve_utterance_audio(
    utterance_id: str,
    db_path: Optional[Path],
    output_dir: Optional[Path],
) -> Response:
    exporter = PipelineReportExporter(db_path=db_path, output_dir=output_dir)
    try:
        audio_bytes, fmt, media_type = await asyncio.to_thread(
            exporter.extract_audio_with_format, utterance_id
        )
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail=f"Audio not found for '{utterance_id}'",
        ) from exc
    return Response(
        content=audio_bytes,
        media_type=media_type,
        headers={
            "Cache-Control": "no-cache",
            "Accept-Ranges": "bytes",
            "X-Audio-Format": fmt,
        },
    )


def create_dashboard_router(
    db_path: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    model_pool: Optional[Any] = None,
    cache_manager: Optional[Any] = None,
    data_plane_app: Optional[Any] = None,
    remote_url: Optional[str] = None,
) -> APIRouter:
    """Create the FastAPI APIRouter serving the Node 1 Observatory UI and report/audio APIs."""
    router = APIRouter(tags=["dashboard"])
    resolved_remote_url = (remote_url or settings.rtx_data_plane_url).rstrip("/")

    @router.get("/dashboard", response_class=HTMLResponse)
    async def get_dashboard() -> HTMLResponse:
        if not _TEMPLATE_PATH.is_file():
            raise HTTPException(status_code=404, detail="Dashboard template not found")
        html = _TEMPLATE_PATH.read_text(encoding="utf-8")
        return HTMLResponse(content=html, status_code=200)

    @router.get("/api/dashboard/report")
    async def get_dashboard_report(
        request: Request,
        status: Optional[str] = None,
        variant: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = Query(default=200, ge=1, le=5000),
    ) -> dict[str, Any]:
        exporter = PipelineReportExporter(db_path=db_path, output_dir=output_dir)
        report = await exporter.build_report(
            status_filter=status,
            variant_filter=variant,
            search_query=q,
            limit=limit,
        )
        target_app = _resolve_data_plane_app(data_plane_app, request)
        report["hardware_telemetry"] = await _fetch_node2_telemetry(
            remote_url=resolved_remote_url,
            target_app=target_app,
            model_pool=model_pool,
            cache_manager=cache_manager,
        )
        return report

    @router.get("/api/dashboard/audio/{utterance_id}.flac")
    async def stream_utterance_flac(utterance_id: str) -> Response:
        return await _serve_utterance_audio(utterance_id, db_path, output_dir)

    @router.get("/api/dashboard/audio/{utterance_id}.wav")
    async def stream_utterance_wav(utterance_id: str) -> Response:
        return await _serve_utterance_audio(utterance_id, db_path, output_dir)

    @router.get("/api/dashboard/audio/{utterance_id}.opus")
    async def stream_utterance_opus(utterance_id: str) -> Response:
        return await _serve_utterance_audio(utterance_id, db_path, output_dir)

    @router.get("/api/dashboard/audio/{utterance_id}")
    async def stream_utterance_audio(utterance_id: str) -> Response:
        return await _serve_utterance_audio(utterance_id, db_path, output_dir)

    @router.post("/api/dashboard/run-batch")
    async def trigger_run_batch(
        request: Request,
        req: Optional[BatchTriggerRequest] = Body(default=None),
    ) -> dict[str, Any]:
        # Lazy import breaks any cli <-> dashboard cycle.
        from voice_pipeline.cli import run_consolidated_batch

        payload = req or BatchTriggerRequest()
        target_app = _resolve_data_plane_app(data_plane_app, request)
        if payload.use_remote is not None:
            resolved_use_remote = payload.use_remote
        elif target_app is not None:
            resolved_use_remote = False
        else:
            resolved_use_remote = settings.execution_mode == "REMOTE_GPU"

        try:
            report = await run_consolidated_batch(
                batch_size=payload.batch_size,
                variant=payload.variant,
                engine=payload.engine,
                audio_format=payload.audio_format,
                db_path=db_path,
                output_dir=output_dir,
                data_plane_app=target_app,
                use_remote=resolved_use_remote,
                remote_url=resolved_remote_url,
            )
        except CircuitBreakerOpenError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503,
                detail=(
                    f"Google Colab Tesla T4 Data Plane unavailable at {resolved_remote_url}: {exc}"
                ),
            ) from exc

        report["hardware_telemetry"] = await _fetch_node2_telemetry(
            remote_url=resolved_remote_url,
            target_app=target_app,
            model_pool=model_pool,
            cache_manager=cache_manager,
        )
        return report

    def _build_dp_client(target_app: Optional[Any], timeout: float) -> httpx.AsyncClient:
        if target_app is not None:
            return httpx.AsyncClient(
                transport=httpx.ASGITransport(app=target_app),
                base_url="http://127.0.0.1:8000",
                timeout=timeout,
            )
        return httpx.AsyncClient(
            base_url=resolved_remote_url,
            headers=settings.remote_headers(),
            timeout=timeout,
        )

    @router.post("/api/dashboard/train")
    async def trigger_tupi_training(
        request: Request,
        req: Optional[TrainTupiModelRequest] = Body(default=None),
    ) -> dict[str, Any]:
        payload = req or TrainTupiModelRequest()
        target_app = _resolve_data_plane_app(data_plane_app, request)
        try:
            async with _build_dp_client(target_app, timeout=600.0) as client:
                resp = await client.post("/train_tupi_model", json=payload.model_dump())
                if resp.status_code >= 400:
                    raise HTTPException(status_code=resp.status_code, detail=resp.text)
                return resp.json()
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Google Colab Data Plane unavailable at {resolved_remote_url}: {exc}",
            ) from exc

    @router.get("/api/dashboard/train/status")
    async def get_tupi_training_status(request: Request) -> dict[str, Any]:
        target_app = _resolve_data_plane_app(data_plane_app, request)
        try:
            async with _build_dp_client(target_app, timeout=30.0) as client:
                resp = await client.get("/train_status")
                if resp.status_code >= 400:
                    raise HTTPException(status_code=resp.status_code, detail=resp.text)
                return resp.json()
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Google Colab Data Plane unavailable at {resolved_remote_url}: {exc}",
            ) from exc

    @router.post("/api/dashboard/speak")
    async def synthesize_tupi_speech(
        request: Request,
        req: TTSSpeakRequest,
    ) -> dict[str, Any]:
        target_app = _resolve_data_plane_app(data_plane_app, request)
        try:
            async with _build_dp_client(target_app, timeout=120.0) as client:
                resp = await client.post("/api/tts/speak", json=req.model_dump())
                if resp.status_code >= 400:
                    raise HTTPException(status_code=resp.status_code, detail=resp.text)
                return resp.json()
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Google Colab Data Plane unavailable at {resolved_remote_url}: {exc}",
            ) from exc

    loop_state: dict[str, Any] = {
        "running": False,
        "stop_requested": False,
        "status": "IDLE",
        "loop_size": 0,
        "batch_size": 8,
        "current_iteration": 0,
        "total_approved": 0,
        "total_rejected": 0,
        "error_count": 0,
        "last_error": None,
        "started_at": None,
        "finished_at": None,
        "logs": [],
        "task": None,
    }

    def _append_loop_log(iteration: int, level: str, message: str) -> None:
        logs: list[dict[str, Any]] = loop_state["logs"]
        logs.append(
            {
                "seq": len(logs) + 1,
                "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S"),
                "iteration": iteration,
                "level": level,
                "message": message,
            }
        )
        if len(logs) > 200:
            del logs[: len(logs) - 200]

    def _loop_snapshot() -> dict[str, Any]:
        return {k: v for k, v in loop_state.items() if k != "task"}

    async def _run_loop_task(
        payload: LoopStartRequest,
        target_app: Optional[Any],
        resolved_use_remote: bool,
    ) -> None:
        from voice_pipeline.cli import run_consolidated_batch

        try:
            for idx in range(1, payload.loop_size + 1):
                if loop_state["stop_requested"]:
                    _append_loop_log(idx - 1, "INFO", "Loop interrompido pelo usuário.")
                    loop_state["status"] = "STOPPED"
                    break

                loop_state["current_iteration"] = idx
                _append_loop_log(
                    idx,
                    "INFO",
                    f"[{idx}/{payload.loop_size}] Iniciando lote (+{payload.batch_size}, engine={payload.engine or 'auto'})...",
                )
                try:
                    report = await run_consolidated_batch(
                        batch_size=payload.batch_size,
                        variant=payload.variant,
                        engine=payload.engine,
                        audio_format=payload.audio_format,
                        db_path=db_path,
                        output_dir=output_dir,
                        data_plane_app=target_app,
                        use_remote=resolved_use_remote,
                        remote_url=resolved_remote_url,
                    )
                    kpis = report.get("summary_kpis") or {}
                    loop_state["total_approved"] = int(kpis.get("approved_count", 0))
                    loop_state["total_rejected"] = int(kpis.get("rejected_count", 0))
                    _append_loop_log(
                        idx,
                        "OK",
                        f"[{idx}/{payload.loop_size}] Lote concluído · Acumulado DB: {loop_state['total_approved']} aprovados, {loop_state['total_rejected']} rejeitados.",
                    )
                except (CircuitBreakerOpenError, httpx.HTTPError, Exception) as exc:
                    loop_state["error_count"] += 1
                    loop_state["last_error"] = str(exc)
                    _append_loop_log(
                        idx,
                        "ERROR",
                        f"[{idx}/{payload.loop_size}] ERRO: {exc}",
                    )
                    if payload.stop_on_error:
                        loop_state["status"] = "ERROR"
                        break
            else:
                loop_state["status"] = (
                    "COMPLETED_WITH_ERRORS"
                    if loop_state["error_count"] > 0
                    else "COMPLETED"
                )
        finally:
            loop_state["running"] = False
            loop_state["finished_at"] = datetime.now(timezone.utc).isoformat()
            loop_state["task"] = None

    @router.post("/api/dashboard/loop/start")
    async def start_audio_loop(
        request: Request,
        req: Optional[LoopStartRequest] = Body(default=None),
    ) -> dict[str, Any]:
        if loop_state["running"]:
            raise HTTPException(
                status_code=409,
                detail="Audio generation loop is already running.",
            )
        payload = req or LoopStartRequest()
        target_app = _resolve_data_plane_app(data_plane_app, request)
        if payload.use_remote is not None:
            resolved_use_remote = payload.use_remote
        elif target_app is not None:
            resolved_use_remote = False
        else:
            resolved_use_remote = settings.execution_mode == "REMOTE_GPU"

        loop_state.update(
            {
                "running": True,
                "stop_requested": False,
                "status": "RUNNING",
                "loop_size": payload.loop_size,
                "batch_size": payload.batch_size,
                "current_iteration": 0,
                "total_approved": 0,
                "total_rejected": 0,
                "error_count": 0,
                "last_error": None,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "finished_at": None,
                "logs": [],
            }
        )
        _append_loop_log(
            0,
            "INFO",
            f"Loop iniciado: {payload.loop_size} iterações x {payload.batch_size} áudios (engine={payload.engine or 'auto'}).",
        )
        loop_state["task"] = asyncio.create_task(
            _run_loop_task(payload, target_app, resolved_use_remote)
        )
        return _loop_snapshot()

    @router.post("/api/dashboard/loop/stop")
    async def stop_audio_loop() -> dict[str, Any]:
        if not loop_state["running"]:
            return _loop_snapshot()
        loop_state["stop_requested"] = True
        _append_loop_log(
            loop_state["current_iteration"],
            "INFO",
            "Parada solicitada; encerrando após a iteração atual...",
        )
        return _loop_snapshot()

    @router.get("/api/dashboard/loop/status")
    async def get_audio_loop_status() -> dict[str, Any]:
        return _loop_snapshot()

    @router.get("/api/dashboard/phonetic-benchmark")
    async def get_phonetic_benchmark(
        experiment_dir: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        """Return the 80-audio Phonetic Perfection Engine benchmark summaries when available."""
        base_dir = (
            Path(experiment_dir)
            if experiment_dir
            else Path(__file__).resolve().parent.parent
            / "experiments"
            / "phonetic_perfection_80"
        )
        batch_path = base_dir / "batch_summaries.json"
        arch_path = base_dir / "architecture_comparison.json"
        if not batch_path.is_file() or not arch_path.is_file():
            return {"status": "not_run", "experiment_dir": str(base_dir)}
        return {
            "status": "ok",
            "experiment_dir": str(base_dir),
            "batch_summaries": json.loads(batch_path.read_text(encoding="utf-8")),
            "architecture_comparison": json.loads(arch_path.read_text(encoding="utf-8")),
        }

    return router


def create_dashboard_app(
    db_path: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    data_plane_app: Optional[Any] = None,
    remote_url: Optional[str] = None,
) -> FastAPI:
    """Create the standalone Node 1 FastAPI application mounting the Observatory."""
    application = FastAPI(
        title="TupiLingo Voice Pipeline Observatory (Node 1)",
        version="2.0.0",
    )
    application.include_router(
        create_dashboard_router(
            db_path=db_path,
            output_dir=output_dir,
            data_plane_app=data_plane_app,
            remote_url=remote_url,
        )
    )
    return application

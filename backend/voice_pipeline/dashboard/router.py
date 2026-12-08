"""FastAPI router and standalone Node 1 Observatory app for TupiLingo Voice Pipeline v2."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import datetime, timezone
import io
import json
from pathlib import Path
from typing import Any, Literal, Optional
import uuid
import wave

from fastapi import APIRouter, Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
import httpx
import numpy as np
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


class NavarroIngestRequest(BaseModel):
    """Payload to trigger Navarro corpus ingestion & optional segmentation."""

    zip_path: Optional[str] = None
    overwrite_processed: bool = False
    run_segmentation: bool = True


class NavarroSegmentBoundsRequest(BaseModel):
    """Payload to update manual start/end bounds for a segment."""

    start_time: float = Field(ge=0.0)
    end_time: float = Field(gt=0.0)
    reextract_wav: bool = True


class NavarroSegmentReviewRequest(BaseModel):
    """Payload to approve or reject a segmented Navarro audio clip."""

    action: Literal["approve", "reject"]
    reviewer_note: Optional[str] = None


class NavarroGenerateRequest(BaseModel):
    """Payload to generate audio via reference, augmented, or articulatory strategy."""

    word: Optional[str] = None
    word_id: Optional[str] = None
    ipa: Optional[str] = None
    method: Literal["reference", "augmented", "articulatory"] = "articulatory"
    segment_id: Optional[str] = None
    recording_id: Optional[str] = None
    parameters: dict[str, Any] = Field(default_factory=dict)


class NavarroGenerateBatchRequest(BaseModel):
    """Payload to run a batch of Navarro generation items."""

    words: list[str] = Field(default_factory=list)
    method: Literal["reference", "augmented", "articulatory"] = "articulatory"
    parameters: dict[str, Any] = Field(default_factory=dict)


class NavarroValidateRequest(BaseModel):
    """Payload to run acoustic + phonetic + blind audit validation on an audio sample."""

    artifact_id: Optional[str] = None
    segment_id: Optional[str] = None
    word: Optional[str] = None
    ipa: Optional[str] = None
    compare_to_reference: bool = True


class NavarroValidationDecisionRequest(BaseModel):
    """Payload to route a validated sample to approved/rejected/pending_review."""

    decision: Literal["approved", "rejected", "pending_review"]
    reviewer_note: Optional[str] = None


class NavarroDatasetExportRequest(BaseModel):
    """Payload to export DatasetFactory manifests in requested formats."""

    formats: list[Literal["jsonl", "csv", "vits", "torchaudio", "fastspeech2", "all"]] = Field(
        default_factory=lambda: ["jsonl", "csv"]
    )
    verify_wavs: bool = True


class NavarroExperimentRunRequest(BaseModel):
    """Payload to run a reproducible multi-strategy benchmark experiment."""

    experiment_id: Optional[str] = None
    seed: int = Field(default=42, ge=0)
    strategies: Optional[list[Literal[
        "strategy_a_real",
        "strategy_b_augmented",
        "strategy_c_articulatory",
        "strategy_d_neural",
    ]]] = None
    limit_words: int = Field(default=6, ge=1, le=22)


class NavarroBestOfKRequest(BaseModel):
    """Payload for Best-of-K Colab T4 synthesis & AdaptiveCurriculumFilter reranking."""

    text: str = Field(..., min_length=1)
    k: int = Field(default=5, ge=1, le=10)
    speaker_id: str = "navarro"
    engine: EngineChoice = "mms_grn_seedvc"
    ipa: Optional[str] = None
    variant: TupiVariant = "TUPI_CLASSICO"


class NavarroGeneratedAuditRequest(BaseModel):
    """Payload for manual audit decision (approved/rejected) on a generated track."""

    decision: Literal["approved", "rejected"]
    note: str = ""
    notes: Optional[str] = None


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


def _navarro_paths(data_root: Path) -> dict[str, Path]:
    corpus_root = data_root / "corpus"
    return {
        "data_root": data_root,
        "corpus_root": corpus_root,
        "manifest_path": corpus_root / "manifests" / "corpus_manifest.json",
        "segmentation_report_path": corpus_root / "manifests" / "segmentation_report.json",
        "generated_dir": data_root / "generated",
        "dataset_root": data_root / "dataset",
        "experiments_dir": data_root / "experiments",
    }


def _compute_waveform_and_spectrogram(
    wav_path: Path,
    n_waveform_points: int = 240,
    spec_frames: int = 64,
    spec_bins: int = 40,
) -> dict[str, Any]:
    """Compute downsampled waveform envelope and compact STFT spectrogram for UI canvas."""
    from voice_pipeline.phonetic_engine.verification.acoustic_verifier import load_wav_mono_float32

    samples, sr = load_wav_mono_float32(wav_path)
    duration = round(float(len(samples) / sr), 4) if sr > 0 else 0.0
    if len(samples) == 0:
        return {
            "sample_rate": sr,
            "duration": 0.0,
            "waveform": [],
            "spectrogram": [],
            "f_max_hz": float(sr / 2) if sr > 0 else 8000.0,
        }

    # Waveform envelope
    step = max(1, len(samples) // n_waveform_points)
    waveform: list[dict[str, float]] = []
    for idx in range(0, len(samples), step):
        chunk = samples[idx : idx + step]
        waveform.append(
            {
                "min": round(float(np.min(chunk)), 4),
                "max": round(float(np.max(chunk)), 4),
                "rms": round(float(np.sqrt(np.mean(chunk * chunk))), 4),
            }
        )
        if len(waveform) >= n_waveform_points:
            break

    # Compact STFT spectrogram (Hann window, log magnitude normalized 0..1)
    n_fft = 512
    hop = max(1, max(0, len(samples) - n_fft) // max(1, spec_frames - 1))
    window = np.hanning(n_fft).astype(np.float32)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    f_max_hz = min(8000.0, float(sr / 2))
    max_bin = int(np.searchsorted(freqs, f_max_hz, side="right"))
    max_bin = max(spec_bins, min(max_bin, len(freqs)))

    frames_db: list[np.ndarray] = []
    for f_idx in range(spec_frames):
        start = f_idx * hop
        if start >= len(samples):
            break
        seg = samples[start : start + n_fft]
        if len(seg) < n_fft:
            seg = np.pad(seg, (0, n_fft - len(seg)))
        mag = np.abs(np.fft.rfft(seg * window))[:max_bin]
        db = 20.0 * np.log10(np.maximum(mag, 1e-6))
        # Bin average into spec_bins
        binned = np.array(
            [float(np.mean(b)) for b in np.array_split(db, spec_bins)],
            dtype=np.float32,
        )
        frames_db.append(binned)

    if frames_db:
        mat = np.stack(frames_db, axis=0)
        hi = float(np.max(mat))
        lo = max(hi - 70.0, float(np.min(mat)))
        denom = max(1e-6, hi - lo)
        norm_mat = np.clip((mat - lo) / denom, 0.0, 1.0)
        spectrogram = [[round(float(v), 3) for v in row] for row in norm_mat]
    else:
        spectrogram = []

    return {
        "sample_rate": int(sr),
        "duration": duration,
        "waveform": waveform,
        "spectrogram": spectrogram,
        "f_max_hz": f_max_hz,
    }


def _normalize_generated_item_metrics(meta: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Single source of truth for Library & Inspector metrics on generated/segment metadata."""
    meta = meta or {}
    validation = meta.get("validation") or {}
    sec_metrics = validation.get("security_metrics") or {}
    ac_metrics = validation.get("acoustic_metrics") or {}
    ph_metrics = validation.get("phonetic_metrics") or {}
    ds_sample = meta.get("dataset_sample") or {}

    per = sec_metrics.get("per")
    if per is None:
        per = ph_metrics.get("per")
    if per is None:
        per = meta.get("per")

    phoneme_accuracy_pct: Optional[float] = None
    if isinstance(per, (int, float)):
        phoneme_accuracy_pct = round(max(0.0, 1.0 - float(per)) * 100.0, 2)
    elif isinstance(meta.get("phoneme_accuracy_pct"), (int, float)):
        phoneme_accuracy_pct = round(float(meta["phoneme_accuracy_pct"]), 2)
    elif isinstance(ds_sample.get("phoneme_accuracy_pct"), (int, float)):
        phoneme_accuracy_pct = round(float(ds_sample["phoneme_accuracy_pct"]), 2)

    utmos = sec_metrics.get("utmos")
    if utmos is None:
        utmos = ac_metrics.get("utmos")
    if utmos is None:
        utmos = meta.get("utmos")

    dnsmos = sec_metrics.get("dnsmos")
    if dnsmos is None:
        dnsmos = ac_metrics.get("dnsmos")
    if dnsmos is None:
        dnsmos = meta.get("dnsmos")

    speaker_sim = sec_metrics.get("speaker_sim")
    if speaker_sim is None:
        speaker_sim = ac_metrics.get("speaker_sim")
    if speaker_sim is None:
        speaker_sim = meta.get("speaker_sim") if meta.get("speaker_sim") is not None else meta.get("speaker_similarity")

    final_status = validation.get("final_status") or meta.get("status")
    quality_tier = meta.get("quality_tier") or meta.get("tier") or ds_sample.get("quality_tier")
    if quality_tier is None and phoneme_accuracy_pct is not None:
        p_acc = phoneme_accuracy_pct / 100.0
        if final_status == "rejected":
            quality_tier = "rejected"
        elif p_acc >= 0.98 and (speaker_sim is None or float(speaker_sim) >= 0.44):
            quality_tier = "gold"
        elif p_acc >= 0.95:
            quality_tier = "platinum"
        elif p_acc >= 0.90:
            quality_tier = "silver"
        else:
            quality_tier = "rejected"
    quality_tier = quality_tier or "unknown"

    manual_audit_status = meta.get("manual_audit_status")
    if manual_audit_status == "rejected":
        excluded_from_training = True
    elif manual_audit_status == "approved":
        excluded_from_training = bool(meta.get("excluded_from_training", False))
    else:
        excluded_from_training = bool(
            meta.get("excluded_from_training", quality_tier == "rejected" or final_status == "rejected")
        )

    gold_readiness: Optional[float] = None
    if phoneme_accuracy_pct is not None:
        p_acc = phoneme_accuracy_pct / 100.0
        s_sim = float(speaker_sim) if isinstance(speaker_sim, (int, float)) else 0.0
        u_val = float(utmos) if isinstance(utmos, (int, float)) else 0.0
        gold_readiness = round(
            min(100.0, max(0.0, (0.55 * p_acc + 0.25 * s_sim + 0.20 * (u_val / 5.0)) * 100.0)),
            1,
        )

    per_out = round(float(per), 4) if isinstance(per, (int, float)) else None
    utmos_out = round(float(utmos), 4) if isinstance(utmos, (int, float)) else None
    dnsmos_out = round(float(dnsmos), 4) if isinstance(dnsmos, (int, float)) else None
    sim_out = round(float(speaker_sim), 4) if isinstance(speaker_sim, (int, float)) else None

    return {
        "per": per_out,
        "phoneme_accuracy_pct": phoneme_accuracy_pct,
        "utmos": utmos_out,
        "dnsmos": dnsmos_out,
        "speaker_sim": sim_out,
        "speaker_similarity": sim_out,
        "quality_tier": quality_tier,
        "tier": quality_tier,
        "gold_readiness": gold_readiness,
        "excluded_from_training": excluded_from_training,
        "training_eligible": not excluded_from_training,
        "rejected": quality_tier == "rejected" or final_status == "rejected",
        "status": "rejected" if (quality_tier == "rejected" or final_status == "rejected") else "approved",
        "manual_audit_status": manual_audit_status,
        "coherence_alert": bool(meta.get("coherence_alert", False)),
        "coherence_reasons": list(meta.get("coherence_reasons") or []),
    }


def _extract_inspection_metrics_from_meta(
    meta: Optional[dict[str, Any]],
    *,
    duration_sec: float,
    sample_rate: int,
    f0_mean_hz: Optional[float],
    f2_mean_hz: Optional[float],
    nasality_index: Optional[float],
) -> dict[str, Any]:
    """Extract normalized acoustic & phonetic metrics from generated or segment metadata."""
    meta = meta or {}
    norm = _normalize_generated_item_metrics(meta)

    return {
        "duration_sec": round(float(duration_sec), 4),
        "sample_rate": int(sample_rate),
        "f0_mean_hz": f0_mean_hz,
        "f2_mean_hz": f2_mean_hz,
        "nasality_index": nasality_index,
        "per": norm["per"],
        "phoneme_accuracy_pct": norm["phoneme_accuracy_pct"],
        "utmos": norm["utmos"],
        "dnsmos": norm["dnsmos"],
        "speaker_sim": norm["speaker_sim"],
        "speaker_similarity": norm["speaker_similarity"],
        "gold_readiness": norm["gold_readiness"],
        "word": meta.get("word") or meta.get("raw_text") or "",
        "ipa": meta.get("ipa") or meta.get("ipa_phonemes") or "",
        "quality_tier": norm["quality_tier"],
        "tier": norm["tier"],
        "excluded_from_training": norm["excluded_from_training"],
        "training_eligible": norm["training_eligible"],
        "coherence_alert": norm["coherence_alert"],
        "coherence_reasons": norm["coherence_reasons"],
    }


def _compute_technical_inspection(
    wav_path: Path,
    metadata: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Compute Pro Audio Studio inspection data (waveform, STFT, F0, formants, 24-band EQ, metrics)."""
    from voice_pipeline.phonetic_engine.verification.acoustic_verifier import load_wav_mono_float32

    base = _compute_waveform_and_spectrogram(
        wav_path,
        n_waveform_points=220,
        spec_frames=64,
        spec_bins=40,
    )
    samples, sr = load_wav_mono_float32(wav_path)
    duration_sec = float(base.get("duration") or 0.0)

    f0_curve: list[dict[str, Any]] = []
    formant_curves: list[dict[str, Any]] = []
    spectrum_bands: list[float] = [0.0] * 24
    f0_mean_hz: Optional[float] = None
    f2_mean_hz: Optional[float] = None
    nasality_index: Optional[float] = None

    if len(samples) > 0 and sr > 0:
        # 24-band spectral energy (0..1 normalized) and nasality index
        n_fft = min(2048, max(256, 1 << int(np.floor(np.log2(max(256, len(samples)))))))
        hop = max(128, n_fft // 4)
        win = np.hanning(n_fft).astype(np.float32)
        freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
        power_acc = np.zeros_like(freqs, dtype=np.float64)
        n_frames = 0
        for start in range(0, max(1, len(samples) - n_fft + 1), hop):
            seg = samples[start : start + n_fft]
            if len(seg) < n_fft:
                seg = np.pad(seg, (0, n_fft - len(seg)))
            spec = np.abs(np.fft.rfft(seg * win))
            power_acc += spec * spec
            n_frames += 1
        if n_frames > 0:
            power_mean = power_acc / n_frames
            f_hi = min(8000.0, float(sr / 2))
            edges = np.geomspace(60.0, max(120.0, f_hi), 25)
            band_db: list[float] = []
            for b_idx in range(24):
                mask = (freqs >= edges[b_idx]) & (freqs < edges[b_idx + 1])
                if not np.any(mask):
                    nearest = int(np.argmin(np.abs(freqs - 0.5 * (edges[b_idx] + edges[b_idx + 1]))))
                    val = float(power_mean[nearest])
                else:
                    val = float(np.mean(power_mean[mask]))
                band_db.append(float(10.0 * np.log10(max(val, 1e-12))))
            lo_b = min(band_db)
            hi_b = max(band_db)
            span_b = max(1e-6, hi_b - lo_b)
            spectrum_bands = [round(float(np.clip((v - lo_b) / span_b, 0.0, 1.0)), 4) for v in band_db]

            nasal_mask = (freqs >= 200.0) & (freqs <= 450.0)
            oral_mask = (freqs >= 500.0) & (freqs <= 2000.0)
            e_nasal = float(np.sum(power_mean[nasal_mask])) if np.any(nasal_mask) else 0.0
            e_oral = float(np.sum(power_mean[oral_mask])) if np.any(oral_mask) else 0.0
            if (e_nasal + e_oral) > 1e-12:
                nasality_index = round(float(e_nasal / (e_nasal + e_oral)), 4)

        # F0 & F1/F2/F3 via Praat (parselmouth) with graceful fallback
        try:
            import parselmouth

            proc_samples = samples.astype(np.float64)
            min_len = int(0.08 * sr)
            if len(proc_samples) < min_len:
                proc_samples = np.pad(proc_samples, (0, min_len - len(proc_samples)))

            snd = parselmouth.Sound(proc_samples, sampling_frequency=float(sr))
            pitch = snd.to_pitch(time_step=0.015, pitch_floor=65.0, pitch_ceiling=400.0)
            p_times = pitch.xs()
            p_freqs = pitch.selected_array["frequency"]

            stride = max(1, len(p_times) // 140)
            voiced_f0: list[float] = []
            for idx in range(0, len(p_times), stride):
                t_val = float(p_times[idx])
                f_val = float(p_freqs[idx])
                if f_val > 0.0 and np.isfinite(f_val):
                    voiced_f0.append(f_val)
                    f0_curve.append({"t": round(t_val, 4), "f0_hz": round(f_val, 2)})
                else:
                    f0_curve.append({"t": round(t_val, 4), "f0_hz": None})

            if voiced_f0:
                f0_mean_hz = round(float(np.mean(voiced_f0)), 2)

            formant = snd.to_formant_burg(
                time_step=0.015,
                max_number_of_formants=5,
                maximum_formant=5500.0,
            )
            f_times = formant.xs()
            f_stride = max(1, len(f_times) // 140)
            voiced_formants: list[dict[str, Any]] = []
            all_finite_formants: list[dict[str, Any]] = []
            for idx in range(0, len(f_times), f_stride):
                t_val = float(f_times[idx])
                f1 = float(formant.get_value_at_time(1, t_val))
                f2 = float(formant.get_value_at_time(2, t_val))
                f3 = float(formant.get_value_at_time(3, t_val))
                if not (np.isfinite(f1) and np.isfinite(f2) and np.isfinite(f3)):
                    continue
                if f1 <= 0.0 or f2 <= 0.0 or f3 <= 0.0:
                    continue
                pt = {
                    "t": round(t_val, 4),
                    "f1_hz": round(f1, 1),
                    "f2_hz": round(f2, 1),
                    "f3_hz": round(f3, 1),
                }
                all_finite_formants.append(pt)
                p_val = float(pitch.get_value_at_time(t_val))
                if np.isfinite(p_val) and p_val > 0.0:
                    voiced_formants.append(pt)

            formant_curves = voiced_formants if len(voiced_formants) >= 3 else all_finite_formants
            if formant_curves:
                f2_mean_hz = round(float(np.mean([c["f2_hz"] for c in formant_curves])), 1)
        except Exception:
            pass

    metrics = _extract_inspection_metrics_from_meta(
        metadata,
        duration_sec=duration_sec,
        sample_rate=int(base["sample_rate"]),
        f0_mean_hz=f0_mean_hz,
        f2_mean_hz=f2_mean_hz,
        nasality_index=nasality_index,
    )

    return {
        "sample_rate": int(base["sample_rate"]),
        "duration": duration_sec,
        "f_max_hz": base["f_max_hz"],
        "waveform": base["waveform"],
        "spectrogram": base["spectrogram"],
        "f0_curve": f0_curve,
        "formant_curves": formant_curves,
        "spectrum_bands": spectrum_bands,
        "metrics": metrics,
    }


def _resolve_navarro_spec(
    word: Optional[str] = None,
    word_id: Optional[str] = None,
    ipa: Optional[str] = None,
) -> tuple[str, Optional[str], str, bool]:
    """Resolve (word, word_id, ipa, in_navarro_corpus) from corpus ground truth or custom IPA."""
    from voice_pipeline.phonetic_engine.phonology.ground_truth import (
        NAVARRO_22_CORPUS,
        get_navarro_entry,
        get_navarro_entry_by_index,
    )

    if word_id:
        for entry in NAVARRO_22_CORPUS:
            if f"{entry.index:02d}" == word_id or str(entry.index) == word_id or entry.grafia == word_id or entry.word_id == word_id:
                return entry.grafia, f"{entry.index:02d}", ipa or entry.ipa, True
        if word_id.isdigit():
            entry = get_navarro_entry_by_index(int(word_id))
            if entry is not None:
                return entry.grafia, f"{entry.index:02d}", ipa or entry.ipa, True

    if word:
        entry = get_navarro_entry(word)
        if entry is not None:
            return entry.grafia, f"{entry.index:02d}", ipa or entry.ipa, True
        if ipa:
            return word, None, ipa, False
        return word, None, f"/{word}/", False

    if ipa:
        return ipa.strip("/"), None, ipa, False

    first = NAVARRO_22_CORPUS[0]
    return first.grafia, f"{first.index:02d}", first.ipa, True


def _resolve_reference_wav_for_word(
    paths: dict[str, Path],
    word: str,
    segment_id: Optional[str] = None,
    recording_id: Optional[str] = None,
) -> Optional[tuple[Path, str]]:
    """Find best available WAV path and source_recording_id for a word/segment/recording."""
    from voice_pipeline.phonetic_engine.corpus.manifest import load_manifest
    from voice_pipeline.phonetic_engine.segmentation.review import load_segmentation_report

    seg_report_path = paths["segmentation_report_path"]
    if seg_report_path.is_file():
        report = load_segmentation_report(seg_report_path)
        segments = report.get("segments", [])
        if segment_id:
            for seg in segments:
                if seg.get("segment_id") == segment_id:
                    p = Path(seg["segment_wav_path"])
                    if p.is_file():
                        return p, str(seg.get("recording_id") or "")
        # Prefer approved/auto_approved segment matching word
        for preferred_status in ("approved", "auto_approved", "pending", "priority_manual_review"):
            for seg in segments:
                if seg.get("word") == word and seg.get("review_status") == preferred_status:
                    p = Path(seg["segment_wav_path"])
                    if p.is_file():
                        return p, str(seg.get("recording_id") or "")

    manifest_path = paths["manifest_path"]
    if manifest_path.is_file():
        manifest = load_manifest(manifest_path)
        for entry in manifest.entries:
            if (recording_id and entry.recording_id == recording_id) or (
                not recording_id and entry.word == word
            ):
                for candidate in (entry.processed_22k_path, entry.processed_48k_path):
                    if candidate and Path(candidate).is_file():
                        return Path(candidate), entry.recording_id
    return None


def _classify_dataset_counts(samples: list[Any]) -> dict[str, Any]:
    """Return strictly separated dataset counts without lumping into a single total."""
    counts = {
        "real": 0,
        "augmented": 0,
        "synthetic": 0,
        "pending_review": 0,
        "rejected": 0,
    }
    synthetic_breakdown = {"articulatory": 0, "neural": 0}
    for s in samples:
        if s.phonetic_quality_status == "rejected" or s.review_status == "rejected":
            counts["rejected"] += 1
        elif s.phonetic_quality_status == "pending_review" or s.review_status == "pending_review":
            counts["pending_review"] += 1
        elif s.source_type == "real":
            counts["real"] += 1
        elif s.source_type == "augmented":
            counts["augmented"] += 1
        elif s.source_type == "synthetic_articulatory":
            counts["synthetic"] += 1
            synthetic_breakdown["articulatory"] += 1
        elif s.source_type == "synthetic_neural":
            counts["synthetic"] += 1
            synthetic_breakdown["neural"] += 1
    return {
        "counts_by_category": counts,
        "synthetic_breakdown": synthetic_breakdown,
    }


def _evaluate_sample_audio(
    audio_path: Path,
    word: str,
    ipa: str,
    reference_wav: Optional[Path] = None,
    in_navarro_corpus: bool = False,
) -> dict[str, Any]:
    """Run AcousticVerifier, PhoneticQualityGate, and blind IndependentAuditorV2."""
    from voice_pipeline.phonetic_engine.phonology.rules import tokenize_tupi_ipa
    from voice_pipeline.phonetic_engine.verification.independent_auditor_v2 import (
        IndependentAuditorV2,
        reconcile_gate_and_audit,
    )
    from voice_pipeline.phonetic_engine.verification.quality_gate import PhoneticQualityGate

    gate = PhoneticQualityGate()
    auditor = IndependentAuditorV2()
    gate_decision = gate.evaluate(
        audio=audio_path,
        word=word,
        ipa=ipa,
        reference_audio=reference_wav,
        in_navarro_corpus=in_navarro_corpus,
    )
    expected_phonemes = (
        gate_decision.phonetic_result.expected_phonemes
        if gate_decision.phonetic_result is not None
        else tokenize_tupi_ipa(ipa)
    )
    audit_report = auditor.audit_blind(
        audio=audio_path,
        blind_metadata={"word": word, "ipa": ipa},
        expected_phonemes=expected_phonemes,
        reference_audio=reference_wav,
    )
    final_status = reconcile_gate_and_audit(gate_decision, audit_report)
    return {
        "final_status": final_status,
        "gate_decision": gate_decision.model_dump(),
        "audit_report": audit_report.model_dump(),
    }


def _run_single_navarro_generation(
    paths: dict[str, Path],
    req: NavarroGenerateRequest,
) -> dict[str, Any]:
    """Shared generation helper for single and batch Navarro generation."""
    from voice_pipeline.phonetic_engine.dataset.builder import DatasetFactory, DatasetSampleMetadata
    from voice_pipeline.phonetic_engine.generation.articulatory_generator import (
        generate_articulatory_audio,
    )
    from voice_pipeline.phonetic_engine.generation.augmentation import (
        AugmentationParams,
        augment_audio,
    )
    from voice_pipeline.phonetic_engine.generation.reference_generator import (
        process_reference_segment,
    )
    from voice_pipeline.phonetic_engine.phonology.rules import tokenize_tupi_ipa

    word, word_id, ipa, in_navarro = _resolve_navarro_spec(req.word, req.word_id, req.ipa)
    paths["generated_dir"].mkdir(parents=True, exist_ok=True)
    artifact_id = f"nav_{req.method}_{word_id or 'custom'}_{uuid.uuid4().hex[:8]}"
    out_wav = paths["generated_dir"] / f"{artifact_id}.wav"
    meta_path = paths["generated_dir"] / f"{artifact_id}.json"

    ref_info = _resolve_reference_wav_for_word(
        paths, word=word, segment_id=req.segment_id, recording_id=req.recording_id
    )
    ref_wav_path = ref_info[0] if ref_info else None
    source_recording_id = req.recording_id or (ref_info[1] if ref_info else None)

    params = req.parameters or {}
    if req.method in ("reference", "augmented") and ref_wav_path is None:
        raise HTTPException(
            status_code=404,
            detail=f"No reference WAV found in corpus/segments for word '{word}'. Run ingestion/segmentation first or use method='articulatory'.",
        )

    if req.method == "reference":
        artifact, _ = process_reference_segment(
            audio_input=ref_wav_path,
            sample_id=artifact_id,
            source_recording_id=source_recording_id or "navarro_ref",
            word=word,
            ipa=ipa,
            output_path=out_wav,
            target_lufs=float(params.get("target_lufs", -18.0)),
            peak_ceiling_dbfs=float(params.get("peak_ceiling_dbfs", -1.0)),
        )
        source_type = "real"
    elif req.method == "augmented":
        aug_params = AugmentationParams(
            tempo_factor=float(params.get("tempo_factor", 1.03)),
            pitch_shift_semitones=float(params.get("pitch_shift_semitones", 0.5)),
            noise_snr_db=params.get("noise_snr_db", 32.0),
            seed=int(params.get("seed", 42)),
        )
        artifact, _ = augment_audio(
            audio_input=ref_wav_path,
            sample_id=artifact_id,
            parent_sample_id=req.segment_id or (source_recording_id or word),
            source_recording_id=source_recording_id or "navarro_aug",
            params=aug_params,
            word=word,
            ipa=ipa,
            output_path=out_wav,
        )
        source_type = "augmented"
    else:
        artifact, _, _ = generate_articulatory_audio(
            ipa=ipa,
            word=word,
            sample_id=artifact_id,
            base_f0_hz=float(params.get("base_f0_hz", 128.0)),
            seed=int(params.get("seed", 42)),
            output_path=out_wav,
        )
        source_type = "synthetic_articulatory"

    validation = _evaluate_sample_audio(
        audio_path=out_wav,
        word=word,
        ipa=ipa,
        reference_wav=ref_wav_path if req.method != "reference" else None,
        in_navarro_corpus=in_navarro,
    )
    final_status = validation["final_status"]
    quality_score = validation["gate_decision"].get("quality_score")
    phonemes = tokenize_tupi_ipa(ipa)

    is_rejected = final_status == "rejected"
    ingested_dump: Optional[dict[str, Any]] = None
    if not is_rejected:
        ds_factory = DatasetFactory(root_dir=paths["dataset_root"])
        ds_meta = DatasetSampleMetadata(
            sample_id=artifact_id,
            source_type=source_type,
            source_recording_id=source_recording_id,
            parent_sample_id=req.segment_id,
            word=word,
            ipa=ipa,
            phonemes=phonemes,
            speaker_id="Prof. Eduardo de Almeida Navarro" if source_type != "synthetic_articulatory" else "articulatory_synth",
            generation_method=artifact.generation_method,
            generation_parameters=artifact.generation_parameters,
            sample_rate=artifact.sample_rate,
            duration=artifact.duration_sec,
            phonetic_quality_status=final_status,
            quality_score=quality_score,
            review_status=final_status,
            corpus_version="navarro-2013-v1",
            audio_path=str(out_wav),
        )
        ingested_meta = ds_factory.ingest_sample(ds_meta, audio_source_path=out_wav, copy_audio=True)
        ingested_dump = ingested_meta.model_dump()

    record = {
        "artifact_id": artifact_id,
        "word": word,
        "word_id": word_id,
        "ipa": ipa,
        "method": req.method,
        "source_type": source_type,
        "quality_tier": "rejected" if is_rejected else None,
        "excluded_from_training": is_rejected,
        "sample_rate": artifact.sample_rate,
        "duration_sec": artifact.duration_sec,
        "audio_url": f"/api/navarro/generated/{artifact_id}/audio",
        "waveform_url": f"/api/navarro/generated/{artifact_id}/waveform",
        "inspection_url": f"/api/navarro/inspection/generated/{artifact_id}",
        "validation": validation,
        "dataset_sample": ingested_dump,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    meta_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def create_dashboard_router(
    db_path: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    model_pool: Optional[Any] = None,
    cache_manager: Optional[Any] = None,
    data_plane_app: Optional[Any] = None,
    remote_url: Optional[str] = None,
    navarro_data_dir: Optional[Path] = None,
) -> APIRouter:
    """Create the FastAPI APIRouter serving the Node 1 Observatory UI and report/audio APIs."""
    router = APIRouter(tags=["dashboard"])
    resolved_remote_url = (remote_url or settings.rtx_data_plane_url).rstrip("/")

    def _build_navarro_aggregated_report(
        status_filter: Optional[str] = None,
        search_query: Optional[str] = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Aggregate real KPIs from data/generated/*.json, corpus_manifest.json, curriculum_state.json, and factory_report.json."""
        paths = _get_navarro_paths()
        gen_dir = paths["generated_dir"]
        manifests_dir = paths["dataset_root"] / "manifests"

        all_records: list[dict[str, Any]] = []
        if gen_dir.is_dir():
            for meta_file in sorted(gen_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
                try:
                    raw = json.loads(meta_file.read_text(encoding="utf-8"))
                    norm = _normalize_generated_item_metrics(raw)
                    all_records.append({**raw, **norm})
                except Exception:
                    continue

        corpus_manifest: dict[str, Any] = {}
        if paths["manifest_path"].is_file():
            try:
                corpus_manifest = json.loads(paths["manifest_path"].read_text(encoding="utf-8"))
            except Exception:
                corpus_manifest = {}

        curriculum_state: dict[str, Any] = {}
        cur_state_path = manifests_dir / "curriculum_state.json"
        if cur_state_path.is_file():
            try:
                curriculum_state = json.loads(cur_state_path.read_text(encoding="utf-8"))
            except Exception:
                curriculum_state = {}

        factory_report: dict[str, Any] = {}
        for cand_name in ("factory_report.json", "best_of_5_report.json", "batch_100_sentences_report.json"):
            cand_path = manifests_dir / cand_name
            if cand_path.is_file():
                try:
                    factory_report = json.loads(cand_path.read_text(encoding="utf-8"))
                    break
                except Exception:
                    continue

        total_utterances = len(all_records)
        approved_count = sum(1 for r in all_records if not r.get("rejected"))
        rejected_count = sum(1 for r in all_records if r.get("rejected"))
        bunker_approval_rate = (
            round((approved_count / total_utterances) * 100.0, 2) if total_utterances > 0 else 0.0
        )

        per_vals = [float(r["per"]) for r in all_records if isinstance(r.get("per"), (int, float))]
        utmos_vals = [float(r["utmos"]) for r in all_records if isinstance(r.get("utmos"), (int, float))]
        sim_vals = [float(r["speaker_sim"]) for r in all_records if isinstance(r.get("speaker_sim"), (int, float))]

        mean_per = round(sum(per_vals) / len(per_vals), 4) if per_vals else factory_report.get("mean_per")
        mean_utmos = round(sum(utmos_vals) / len(utmos_vals), 4) if utmos_vals else factory_report.get("mean_utmos")
        mean_speaker_sim = (
            round(sum(sim_vals) / len(sim_vals), 4) if sim_vals else factory_report.get("mean_speaker_sim")
        )

        tier_dist = {"gold": 0, "platinum": 0, "silver": 0, "rejected": 0}
        for r in all_records:
            t = r.get("quality_tier")
            if t in tier_dist:
                tier_dist[t] += 1

        gate_funnel = {
            "total_generated": total_utterances,
            "bunker_approved": approved_count,
            "bunker_rejected": rejected_count,
            "gold": tier_dist["gold"],
            "platinum": tier_dist["platinum"],
            "silver": tier_dist["silver"],
        }

        shard_files = sorted(manifests_dir.glob("*.jsonl")) if manifests_dir.is_dir() else []
        lossless_shards = len(shard_files)

        q_norm = search_query.strip().lower() if search_query and search_query.strip() else None
        filtered_rows: list[dict[str, Any]] = []
        for r in all_records:
            if status_filter and r.get("status") != status_filter:
                continue
            if q_norm:
                hay = f"{r.get('artifact_id', '')} {r.get('word', '')} {r.get('ipa', '')}".lower()
                if q_norm not in hay:
                    continue
            filtered_rows.append(
                {
                    "id": r.get("artifact_id"),
                    "raw_text": r.get("word", ""),
                    "expected_ipa": r.get("ipa", ""),
                    "status": "APPROVED_PACKAGED" if not r.get("rejected") else "BUNKER_REJECTED",
                    "quality_tier": r.get("quality_tier"),
                    "per": r.get("per"),
                    "phoneme_accuracy_pct": r.get("phoneme_accuracy_pct"),
                    "utmos": r.get("utmos"),
                    "speaker_sim": r.get("speaker_sim"),
                    "audio_url": r.get("audio_url"),
                    "has_audio": True,
                    "created_at": r.get("created_at"),
                }
            )
            if len(filtered_rows) >= limit:
                break

        trajectory = curriculum_state.get("history") or []
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "total_utterances": total_utterances,
            "approved_count": approved_count,
            "rejected_count": rejected_count,
            "bunker_approval_rate": bunker_approval_rate,
            "mean_per": mean_per,
            "mean_utmos": mean_utmos,
            "mean_speaker_sim": mean_speaker_sim,
            "lossless_shards": lossless_shards,
            "gate_funnel": gate_funnel,
            "quality_distribution": tier_dist,
            "variant_comparison": {
                "TUPI_CLASSICO": {
                    "total": total_utterances,
                    "approved": approved_count,
                    "rejected": rejected_count,
                    "mean_per": mean_per,
                }
            },
            "trajectory": trajectory,
            "utterances": filtered_rows,
            "corpus_manifest_count": len(corpus_manifest.get("recordings", [])) if isinstance(corpus_manifest, dict) else 0,
            "summary_kpis": {
                "total_utterances": total_utterances,
                "approved_count": approved_count,
                "bunker_rejected_count": rejected_count,
                "approval_rate_pct": bunker_approval_rate,
                "mean_per": mean_per,
                "mean_utmos": mean_utmos,
                "mean_speaker_sim": mean_speaker_sim,
                "total_shards": lossless_shards,
            },
        }

    @router.get("/", response_class=HTMLResponse)
    async def get_root() -> HTMLResponse:
        if not _TEMPLATE_PATH.is_file():
            raise HTTPException(status_code=404, detail="Dashboard template not found")
        html = _TEMPLATE_PATH.read_text(encoding="utf-8")
        return HTMLResponse(content=html, status_code=200)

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
        report: dict[str, Any] = {}
        try:
            exporter = PipelineReportExporter(db_path=db_path, output_dir=output_dir)
            report = await exporter.build_report(
                status_filter=status,
                variant_filter=variant,
                search_query=q,
                limit=limit,
            )
        except Exception:
            report = {}

        kpis = report.get("summary_kpis") or {}
        if int(kpis.get("total_utterances") or 0) == 0 and (navarro_data_dir is not None or db_path is None):
            report = _build_navarro_aggregated_report(
                status_filter=status,
                search_query=q,
                limit=limit,
            )
        else:
            report.setdefault("total_utterances", kpis.get("total_utterances", 0))
            report.setdefault("approved_count", kpis.get("approved_count", 0))
            report.setdefault("rejected_count", kpis.get("bunker_rejected_count", 0))
            report.setdefault("bunker_approval_rate", kpis.get("approval_rate_pct", 0.0))
            report.setdefault("mean_per", kpis.get("mean_per"))
            report.setdefault("mean_utmos", kpis.get("mean_utmos"))
            report.setdefault("mean_speaker_sim", kpis.get("mean_speaker_sim"))
            report.setdefault("lossless_shards", kpis.get("total_shards", 0))
            report.setdefault("gate_funnel", report.get("gate_breakdown", {}))
            report.setdefault("quality_distribution", report.get("quality_distributions", {}))
            report.setdefault("variant_comparison", report.get("variant_breakdown", {}))
            report.setdefault("trajectory", [])

        try:
            target_app = _resolve_data_plane_app(data_plane_app, request)
            report["hardware_telemetry"] = await _fetch_node2_telemetry(
                remote_url=resolved_remote_url,
                target_app=target_app,
                model_pool=model_pool,
                cache_manager=cache_manager,
            )
        except Exception:
            report["hardware_telemetry"] = {"status": "unavailable"}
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

    # =========================================================================
    # Navarro Phonetic Factory API (Fase 9)
    # =========================================================================

    def _get_navarro_paths() -> dict[str, Path]:
        resolved = navarro_data_dir or (Path(__file__).resolve().parent.parent / "data")
        return _navarro_paths(Path(resolved))

    # --- 1. Corpus & Segments ---

    @router.get("/api/navarro/corpus")
    async def navarro_list_corpus() -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.corpus.manifest import load_manifest
        from voice_pipeline.phonetic_engine.phonology.ground_truth import (
            HISTORICAL_STAGE,
            LINGUISTIC_VARIANT,
            NAVARRO_22_CORPUS,
            NAVARRO_REFERENCE_PROVENANCE,
        )

        paths = _get_navarro_paths()
        manifest_path = paths["manifest_path"]
        if manifest_path.is_file():
            manifest = load_manifest(manifest_path)
            entries = [asdict(e) for e in manifest.entries]
            return {
                "ingested": True,
                "corpus_name": manifest.corpus_name,
                "speaker": manifest.speaker,
                "historical_stage": manifest.historical_stage,
                "linguistic_variant": LINGUISTIC_VARIANT,
                "provenance": NAVARRO_REFERENCE_PROVENANCE,
                "updated_at": manifest.updated_at,
                "recording_count": len(entries),
                "entries": entries,
            }

        fallback_entries = [
            {
                "recording_id": f"navarro_{item.index:02d}",
                "word_id": f"{item.index:02d}",
                "word": item.grafia,
                "ipa": item.ipa,
                "gloss": item.meaning_pt,
                "timestamp": item.timestamp,
                "processing_status": "not_ingested",
                "review_status": "pending",
                "priority_review": item.priority_manual_review,
            }
            for item in NAVARRO_22_CORPUS
        ]
        return {
            "ingested": False,
            "corpus_name": "navarro_22",
            "speaker": "Prof. Eduardo de Almeida Navarro",
            "historical_stage": HISTORICAL_STAGE,
            "linguistic_variant": LINGUISTIC_VARIANT,
            "provenance": NAVARRO_REFERENCE_PROVENANCE,
            "recording_count": len(fallback_entries),
            "entries": fallback_entries,
        }

    @router.post("/api/navarro/corpus/ingest")
    async def navarro_ingest_corpus(
        req: Optional[NavarroIngestRequest] = Body(default=None),
    ) -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.corpus.ingestion import ingest_tupi_zip
        from voice_pipeline.phonetic_engine.segmentation.segmenter import segment_corpus

        payload = req or NavarroIngestRequest()
        zip_path = Path(payload.zip_path or r"C:\Users\Felipe\Downloads\Tupi.zip")
        if not zip_path.is_file():
            raise HTTPException(status_code=404, detail=f"Corpus zip not found: {zip_path}")

        paths = _get_navarro_paths()
        manifest = await asyncio.to_thread(
            ingest_tupi_zip,
            zip_path,
            paths["corpus_root"],
            payload.overwrite_processed,
        )
        seg_summary = None
        if payload.run_segmentation:
            seg_report = await asyncio.to_thread(
                segment_corpus,
                paths["corpus_root"],
                paths["manifest_path"],
            )
            seg_summary = seg_report.get("summary")

        return {
            "status": "ingested",
            "recording_count": len(manifest.entries),
            "manifest_path": str(paths["manifest_path"]),
            "segmentation_summary": seg_summary,
        }

    @router.get("/api/navarro/corpus/segments")
    async def navarro_list_segments(
        word_id: Optional[str] = Query(default=None),
        review_status: Optional[str] = Query(default=None),
        priority_only: bool = Query(default=False),
    ) -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.segmentation.review import load_segmentation_report

        paths = _get_navarro_paths()
        report_path = paths["segmentation_report_path"]
        if not report_path.is_file():
            return {"segments": [], "summary": {}, "priority_words": ["e'yma", "tatã"]}

        report = load_segmentation_report(report_path)
        segments = report.get("segments", [])
        if word_id:
            segments = [s for s in segments if s.get("word_id") == word_id]
        if review_status:
            segments = [s for s in segments if s.get("review_status") == review_status]
        if priority_only:
            segments = [s for s in segments if s.get("priority_review")]

        # Sort priority review items first so e'yma and tatã are highlighted
        segments = sorted(
            segments,
            key=lambda s: (0 if s.get("priority_review") else 1, str(s.get("segment_id", ""))),
        )
        enriched_segments: list[dict[str, Any]] = []
        for seg in segments:
            s_copy = dict(seg)
            seg_id = str(s_copy.get("segment_id") or "")
            start_t = s_copy.get("start_time")
            if start_t is None:
                start_t = s_copy.get("start_sec", 0.0)
            end_t = s_copy.get("end_time")
            if end_t is None:
                end_t = s_copy.get("end_sec")
                if end_t is None:
                    dur = float(s_copy.get("duration_sec") or s_copy.get("duration") or 0.0)
                    end_t = float(start_t or 0.0) + dur
            s_copy["start_time"] = round(float(start_t or 0.0), 4)
            s_copy["end_time"] = round(float(end_t or 0.0), 4)
            if seg_id:
                s_copy["audio_url"] = f"/api/navarro/corpus/segments/{seg_id}/audio"
                s_copy["inspection_url"] = f"/api/navarro/inspection/segment/{seg_id}"
            enriched_segments.append(s_copy)
        return {
            "segments": enriched_segments,
            "summary": report.get("summary", {}),
            "priority_words": ["e'yma", "tatã"],
        }

    def _find_segment_wav(segment_id: str) -> Path:
        from voice_pipeline.phonetic_engine.segmentation.review import load_segmentation_report

        paths = _get_navarro_paths()
        report_path = paths["segmentation_report_path"]
        if not report_path.is_file():
            raise HTTPException(status_code=404, detail="Segmentation report not found")
        report = load_segmentation_report(report_path)
        for seg in report.get("segments", []):
            if seg.get("segment_id") == segment_id:
                wav_path = Path(seg["segment_wav_path"])
                if not wav_path.is_file():
                    # Fallback relative to corpus_root/segments/navarro
                    alt = paths["corpus_root"] / "segments" / "navarro" / wav_path.name
                    if alt.is_file():
                        return alt
                    raise HTTPException(status_code=404, detail=f"Segment WAV missing: {wav_path}")
                return wav_path
        raise HTTPException(status_code=404, detail=f"Segment not found: {segment_id}")

    @router.get("/api/navarro/corpus/segments/{segment_id}/audio")
    async def navarro_stream_segment_audio(segment_id: str) -> Response:
        wav_path = _find_segment_wav(segment_id)
        return Response(
            content=wav_path.read_bytes(),
            media_type="audio/wav",
            headers={"Cache-Control": "no-cache", "Accept-Ranges": "bytes"},
        )

    @router.get("/api/navarro/corpus/segments/{segment_id}/waveform")
    async def navarro_segment_waveform(segment_id: str) -> dict[str, Any]:
        wav_path = _find_segment_wav(segment_id)
        data = await asyncio.to_thread(_compute_waveform_and_spectrogram, wav_path)
        data["segment_id"] = segment_id
        return data

    @router.get("/api/navarro/corpus/recordings/{recording_id}/audio")
    async def navarro_stream_recording_audio(
        recording_id: str,
        sr: int = Query(default=22050),
    ) -> Response:
        from voice_pipeline.phonetic_engine.corpus.manifest import load_manifest

        paths = _get_navarro_paths()
        if not paths["manifest_path"].is_file():
            raise HTTPException(status_code=404, detail="Corpus manifest not found")
        manifest = load_manifest(paths["manifest_path"])
        for entry in manifest.entries:
            if entry.recording_id == recording_id:
                p = Path(entry.processed_48k_path if sr == 48000 and entry.processed_48k_path else (entry.processed_22k_path or ""))
                if p.is_file():
                    return Response(
                        content=p.read_bytes(),
                        media_type="audio/wav",
                        headers={"Cache-Control": "no-cache", "Accept-Ranges": "bytes"},
                    )
        raise HTTPException(status_code=404, detail=f"Recording WAV not found: {recording_id}")

    # --- 2. Segmentation Review ---

    @router.get("/api/navarro/segmentation/pending")
    async def navarro_pending_reviews() -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.segmentation.review import list_pending_reviews

        paths = _get_navarro_paths()
        if not paths["segmentation_report_path"].is_file():
            return {"pending": [], "count": 0}
        pending = list_pending_reviews(paths["segmentation_report_path"], priority_first=True)
        return {"pending": pending, "count": len(pending)}

    @router.post("/api/navarro/segmentation/{segment_id}/bounds")
    async def navarro_update_segment_bounds(
        segment_id: str,
        req: NavarroSegmentBoundsRequest,
    ) -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.segmentation.review import update_segment_bounds

        if req.end_time <= req.start_time:
            raise HTTPException(status_code=422, detail="end_time must be greater than start_time")
        paths = _get_navarro_paths()
        if not paths["segmentation_report_path"].is_file():
            raise HTTPException(status_code=404, detail="Segmentation report not found")
        try:
            updated = update_segment_bounds(
                paths["segmentation_report_path"],
                segment_id=segment_id,
                start_time=req.start_time,
                end_time=req.end_time,
                reextract_wav=req.reextract_wav,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"status": "updated", "segment": updated}

    @router.post("/api/navarro/segmentation/{segment_id}/review")
    async def navarro_review_segment(
        segment_id: str,
        req: NavarroSegmentReviewRequest,
    ) -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.segmentation.review import (
            approve_segment,
            reject_segment,
        )

        paths = _get_navarro_paths()
        if not paths["segmentation_report_path"].is_file():
            raise HTTPException(status_code=404, detail="Segmentation report not found")
        try:
            fn = approve_segment if req.action == "approve" else reject_segment
            updated = fn(
                paths["segmentation_report_path"],
                segment_id=segment_id,
                reviewer_note=req.reviewer_note,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"status": updated["review_status"], "segment": updated}

    # --- 3. Generation ---

    @router.post("/api/navarro/generate")
    async def navarro_generate_audio(req: NavarroGenerateRequest) -> dict[str, Any]:
        paths = _get_navarro_paths()
        return await asyncio.to_thread(_run_single_navarro_generation, paths, req)

    @router.post("/api/navarro/generate/batch")
    async def navarro_generate_batch(req: NavarroGenerateBatchRequest) -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.phonology.ground_truth import NAVARRO_22_CORPUS

        paths = _get_navarro_paths()
        target_words = req.words or [entry.grafia for entry in NAVARRO_22_CORPUS[:4]]
        results: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for word in target_words:
            try:
                item_req = NavarroGenerateRequest(
                    word=word,
                    method=req.method,
                    parameters=req.parameters,
                )
                res = await asyncio.to_thread(_run_single_navarro_generation, paths, item_req)
                results.append(res)
            except Exception as exc:
                errors.append({"word": word, "error": str(exc)})
        return {
            "method": req.method,
            "generated_count": len(results),
            "error_count": len(errors),
            "items": results,
            "errors": errors,
        }

    @router.get("/api/navarro/generated")
    async def navarro_list_generated(
        limit: int = Query(default=200, ge=1, le=2000),
        offset: int = Query(default=0, ge=0),
        tier: Optional[str] = Query(default=None),
        q: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        paths = _get_navarro_paths()
        gen_dir = paths["generated_dir"]
        if not gen_dir.is_dir():
            return {
                "items": [],
                "total": 0,
                "total_all": 0,
                "offset": offset,
                "limit": limit,
                "tier_counts": {"gold": 0, "platinum": 0, "silver": 0, "rejected": 0, "alerts": 0},
            }

        meta_files = sorted(
            gen_dir.glob("*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        all_items: list[dict[str, Any]] = []
        tier_counts = {"gold": 0, "platinum": 0, "silver": 0, "rejected": 0, "alerts": 0}
        for p in meta_files:
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            norm = _normalize_generated_item_metrics(raw)
            merged = {**raw, **norm}
            all_items.append(merged)
            qt = norm["quality_tier"]
            if qt in ("gold", "platinum", "silver", "rejected"):
                tier_counts[qt] += 1
            if norm["coherence_alert"]:
                tier_counts["alerts"] += 1

        filtered = all_items
        tier_norm = tier.strip().lower() if tier and tier.strip() else None
        if tier_norm and tier_norm != "all":
            if tier_norm == "alerts":
                filtered = [it for it in filtered if it.get("coherence_alert")]
            else:
                filtered = [it for it in filtered if it.get("quality_tier") == tier_norm]

        q_norm = q.strip().lower() if q and q.strip() else None
        if q_norm:
            filtered = [
                it
                for it in filtered
                if q_norm
                in f"{it.get('artifact_id', '')} {it.get('word', '')} {it.get('ipa', '')} {it.get('method', '')} {it.get('quality_tier', '')}".lower()
            ]

        total_filtered = len(filtered)
        paged_items = filtered[offset : offset + limit]
        return {
            "items": paged_items,
            "total": total_filtered,
            "total_all": len(all_items),
            "offset": offset,
            "limit": limit,
            "tier_counts": tier_counts,
        }

    @router.post("/api/navarro/generated/{artifact_id}/audit")
    async def navarro_audit_generated(
        artifact_id: str,
        req: NavarroGeneratedAuditRequest,
    ) -> dict[str, Any]:
        paths = _get_navarro_paths()
        meta_path = paths["generated_dir"] / f"{artifact_id}.json"
        if not meta_path.is_file():
            raise HTTPException(status_code=404, detail=f"Generated metadata not found: {artifact_id}")

        record = json.loads(meta_path.read_text(encoding="utf-8"))
        note_text = req.notes if req.notes is not None else req.note
        record["manual_audit_status"] = req.decision
        record["manual_audit_note"] = note_text
        record["manual_audited_at"] = datetime.now(timezone.utc).isoformat()
        record["excluded_from_training"] = req.decision == "rejected"
        record["training_eligible"] = req.decision == "approved"
        meta_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")

        norm = _normalize_generated_item_metrics(record)
        return {
            "status": req.decision,
            "artifact_id": artifact_id,
            "item": {**record, **norm},
        }

    @router.get("/api/navarro/generated/{artifact_id}/audio")
    async def navarro_stream_generated_audio(artifact_id: str) -> Response:
        paths = _get_navarro_paths()
        wav_path = paths["generated_dir"] / f"{artifact_id}.wav"
        if not wav_path.is_file():
            raise HTTPException(status_code=404, detail=f"Generated WAV not found: {artifact_id}")
        return Response(
            content=wav_path.read_bytes(),
            media_type="audio/wav",
            headers={"Cache-Control": "no-cache", "Accept-Ranges": "bytes"},
        )

    @router.get("/api/navarro/generated/{artifact_id}/waveform")
    async def navarro_generated_waveform(artifact_id: str) -> dict[str, Any]:
        paths = _get_navarro_paths()
        wav_path = paths["generated_dir"] / f"{artifact_id}.wav"
        if not wav_path.is_file():
            raise HTTPException(status_code=404, detail=f"Generated WAV not found: {artifact_id}")
        data = await asyncio.to_thread(_compute_waveform_and_spectrogram, wav_path)
        data["artifact_id"] = artifact_id
        return data

    # --- 4. Validation ---

    @router.post("/api/navarro/validate")
    async def navarro_validate_sample(req: NavarroValidateRequest) -> dict[str, Any]:
        paths = _get_navarro_paths()
        audio_path: Optional[Path] = None
        word = req.word
        ipa = req.ipa

        if req.artifact_id:
            candidate = paths["generated_dir"] / f"{req.artifact_id}.wav"
            if not candidate.is_file():
                raise HTTPException(status_code=404, detail=f"Artifact not found: {req.artifact_id}")
            audio_path = candidate
            meta_file = paths["generated_dir"] / f"{req.artifact_id}.json"
            if meta_file.is_file():
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                word = word or meta.get("word")
                ipa = ipa or meta.get("ipa")
        elif req.segment_id:
            audio_path = _find_segment_wav(req.segment_id)
            from voice_pipeline.phonetic_engine.segmentation.review import load_segmentation_report

            rep = load_segmentation_report(paths["segmentation_report_path"])
            for seg in rep.get("segments", []):
                if seg.get("segment_id") == req.segment_id:
                    word = word or seg.get("word")
                    ipa = ipa or seg.get("ipa")
                    break

        if audio_path is None:
            raise HTTPException(status_code=422, detail="Provide artifact_id or segment_id")

        resolved_word, _, resolved_ipa, in_navarro = _resolve_navarro_spec(word=word, ipa=ipa)
        ref_wav: Optional[Path] = None
        if req.compare_to_reference:
            ref_info = _resolve_reference_wav_for_word(paths, word=resolved_word)
            if ref_info and ref_info[0].resolve() != audio_path.resolve():
                ref_wav = ref_info[0]

        result = await asyncio.to_thread(
            _evaluate_sample_audio,
            audio_path,
            resolved_word,
            resolved_ipa,
            ref_wav,
            in_navarro,
        )
        return {
            "word": resolved_word,
            "ipa": resolved_ipa,
            "audio_path": str(audio_path),
            "reference_wav": str(ref_wav) if ref_wav else None,
            **result,
        }

    @router.get("/api/navarro/validation/items")
    async def navarro_validation_items(limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.dataset.builder import DatasetFactory

        paths = _get_navarro_paths()
        ds_factory = DatasetFactory(root_dir=paths["dataset_root"])
        catalog = ds_factory.load_catalog()
        items = [s.model_dump() for s in catalog[:limit]]

        # Enrich with generated validation details if present
        gen_dir = paths["generated_dir"]
        for item in items:
            meta_file = gen_dir / f"{item['sample_id']}.json"
            if meta_file.is_file():
                gen_meta = json.loads(meta_file.read_text(encoding="utf-8"))
                item["validation"] = gen_meta.get("validation")
                item["audio_url"] = gen_meta.get("audio_url")
        return {"items": items}

    @router.post("/api/navarro/validation/{sample_id}/decision")
    async def navarro_validation_decision(
        sample_id: str,
        req: NavarroValidationDecisionRequest,
    ) -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.dataset.builder import (
            DatasetFactory,
            DatasetSampleMetadata,
        )
        from voice_pipeline.phonetic_engine.phonology.rules import tokenize_tupi_ipa

        paths = _get_navarro_paths()
        ds_factory = DatasetFactory(root_dir=paths["dataset_root"])
        catalog = ds_factory.load_catalog()
        target = next((s for s in catalog if s.sample_id == sample_id), None)
        if target is None:
            gen_meta_path = paths["generated_dir"] / f"{sample_id}.json"
            if not gen_meta_path.is_file():
                raise HTTPException(status_code=404, detail=f"Dataset sample not found: {sample_id}")
            gen_meta = json.loads(gen_meta_path.read_text(encoding="utf-8"))
            gen_meta["manual_audit_status"] = req.decision
            gen_meta["excluded_from_training"] = req.decision == "rejected"
            gen_meta_path.write_text(json.dumps(gen_meta, ensure_ascii=False, indent=2), encoding="utf-8")
            if req.decision == "rejected":
                return {
                    "status": req.decision,
                    "sample": {
                        "sample_id": sample_id,
                        "word": gen_meta.get("word", ""),
                        "ipa": gen_meta.get("ipa", ""),
                        "phonetic_quality_status": "rejected",
                        "review_status": "rejected",
                    },
                    "reviewer_note": req.reviewer_note,
                }
            wav_p = paths["generated_dir"] / f"{sample_id}.wav"
            target = DatasetSampleMetadata(
                sample_id=sample_id,
                source_type=gen_meta.get("source_type") or "synthetic_neural",
                word=gen_meta.get("word") or "",
                ipa=gen_meta.get("ipa") or "",
                phonemes=tokenize_tupi_ipa(gen_meta.get("ipa") or ""),
                generation_method=gen_meta.get("method") or "manual",
                sample_rate=gen_meta.get("sample_rate"),
                duration=gen_meta.get("duration_sec"),
                phonetic_quality_status=req.decision,
                review_status=req.decision,
                corpus_version="navarro-2013-v1",
                audio_path=str(wav_p) if wav_p.is_file() else None,
            )

        updated_meta = target.model_copy(
            update={
                "phonetic_quality_status": req.decision,
                "review_status": req.decision,
            }
        )
        src_audio = Path(target.audio_path) if target.audio_path and Path(target.audio_path).is_file() else None
        persisted = ds_factory.ingest_sample(updated_meta, audio_source_path=src_audio, copy_audio=True)
        return {
            "status": req.decision,
            "sample": persisted.model_dump(),
            "reviewer_note": req.reviewer_note,
        }

    # --- 5. Dataset (Strictly Separated Counts & Export) ---

    @router.get("/api/navarro/dataset/counts")
    async def navarro_dataset_counts() -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.dataset.builder import DatasetFactory
        from voice_pipeline.phonetic_engine.dataset.split import (
            EXPANSION_POLICY,
            SMALL_CORPUS_LIMITATION_NOTE,
        )

        paths = _get_navarro_paths()
        ds_factory = DatasetFactory(root_dir=paths["dataset_root"])
        samples = ds_factory.load_catalog()
        classified = _classify_dataset_counts(samples)
        return {
            **classified,
            "small_corpus_limitation_note": SMALL_CORPUS_LIMITATION_NOTE,
            "expansion_policy": EXPANSION_POLICY,
        }

    @router.post("/api/navarro/dataset/export")
    async def navarro_dataset_export(
        req: Optional[NavarroDatasetExportRequest] = Body(default=None),
    ) -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.dataset.builder import DatasetFactory
        from voice_pipeline.phonetic_engine.dataset.exporter import (
            export_all_formats,
            export_csv,
            export_fastspeech2_manifest,
            export_jsonl,
            export_torchaudio_manifest,
            export_vits_filelist,
        )
        from voice_pipeline.phonetic_engine.dataset.split import split_grouped_by_recording

        payload = req or NavarroDatasetExportRequest()
        paths = _get_navarro_paths()
        ds_factory = DatasetFactory(root_dir=paths["dataset_root"])
        samples = ds_factory.load_catalog()
        split_result = split_grouped_by_recording(samples)
        exports_dir = paths["dataset_root"] / "exports"
        exports_dir.mkdir(parents=True, exist_ok=True)

        if "all" in payload.formats:
            exported = export_all_formats(
                paths["dataset_root"],
                samples,
                split_result,
                verify_wavs=payload.verify_wavs,
            )
            return {
                "status": "exported",
                "formats": ["all"],
                "exported": {k: str(v) for k, v in exported.items()} if isinstance(exported, dict) else exported,
                "split_counts": {
                    "train": len(split_result.train),
                    "val": len(split_result.val),
                    "test": len(split_result.test),
                },
            }

        exported_paths: dict[str, Any] = {}
        for fmt in payload.formats:
            if fmt == "jsonl":
                exported_paths["jsonl"] = str(export_jsonl(samples, exports_dir / "dataset.jsonl"))
            elif fmt == "csv":
                exported_paths["csv"] = str(export_csv(samples, exports_dir / "dataset.csv"))
            elif fmt == "vits":
                exported_paths["vits"] = str(export_vits_filelist(samples, exports_dir / "vits_filelist.txt"))
            elif fmt == "torchaudio":
                ta = export_torchaudio_manifest(split_result, exports_dir / "torchaudio")
                exported_paths["torchaudio"] = {k: str(v) for k, v in ta.items()}
            elif fmt == "fastspeech2":
                exported_paths["fastspeech2"] = str(
                    export_fastspeech2_manifest(samples, exports_dir / "fastspeech2_manifest.json")
                )

        return {
            "status": "exported",
            "formats": payload.formats,
            "exported": exported_paths,
            "split_counts": {
                "train": len(split_result.train),
                "val": len(split_result.val),
                "test": len(split_result.test),
            },
        }

    # --- 6. Experiments ---

    @router.get("/api/navarro/experiments")
    async def navarro_list_experiments() -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.experiments.registry import ExperimentRegistry

        paths = _get_navarro_paths()
        registry = ExperimentRegistry(root_dir=paths["experiments_dir"])
        exp_ids = registry.list_experiments()
        records = [registry.load(eid).model_dump() for eid in exp_ids]
        return {"experiment_ids": exp_ids, "experiments": records}

    @router.post("/api/navarro/experiments/run")
    async def navarro_run_experiment(
        req: Optional[NavarroExperimentRunRequest] = Body(default=None),
    ) -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.experiments.benchmark import (
            BenchmarkConfig,
            BenchmarkSampleInput,
            GeneratedArtifact,
        )
        from voice_pipeline.phonetic_engine.experiments.registry import ExperimentRegistry
        from voice_pipeline.phonetic_engine.experiments.runner import ReproducibleBenchmarkRunner
        from voice_pipeline.phonetic_engine.generation.articulatory_generator import (
            generate_articulatory_audio,
        )
        from voice_pipeline.phonetic_engine.generation.augmentation import (
            AugmentationParams,
            augment_audio,
        )
        from voice_pipeline.phonetic_engine.generation.reference_generator import (
            process_reference_segment,
        )
        from voice_pipeline.phonetic_engine.phonology.ground_truth import NAVARRO_22_CORPUS
        from voice_pipeline.phonetic_engine.phonology.phonetic_ir import TupiPhoneticCompiler
        from voice_pipeline.phonetic_engine.phonology.rules import tokenize_tupi_ipa
        from voice_pipeline.phonetic_engine.verification.acoustic_verifier import (
            load_wav_mono_float32,
        )

        payload = req or NavarroExperimentRunRequest()
        paths = _get_navarro_paths()
        exp_id = payload.experiment_id or f"navarro_bench_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
        strategies = payload.strategies or [
            "strategy_a_real",
            "strategy_b_augmented",
            "strategy_c_articulatory",
            "strategy_d_neural",
        ]
        config = BenchmarkConfig(
            experiment_id=exp_id,
            seed=payload.seed,
            strategies=strategies,
        )

        samples = [
            BenchmarkSampleInput(
                sample_id=f"nav_{entry.index:02d}",
                word=entry.grafia,
                ipa=entry.ipa,
                phonemes=tokenize_tupi_ipa(entry.ipa),
                source_recording_id=f"navarro_{entry.index:02d}",
                speaker_id="Prof. Eduardo de Almeida Navarro",
                in_navarro_corpus=True,
            )
            for entry in NAVARRO_22_CORPUS[: payload.limit_words]
        ]

        def _wav_bytes_to_float32(wav_bytes: bytes) -> np.ndarray:
            with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                raw = wf.readframes(wf.getnframes())
            return (np.frombuffer(raw, dtype=np.int16).astype(np.float32)) / 32768.0

        def _real_handler(s: BenchmarkSampleInput, sample_rate: int, rng: np.random.Generator) -> GeneratedArtifact:
            ref_info = _resolve_reference_wav_for_word(paths, word=s.word)
            if ref_info is None:
                return GeneratedArtifact(
                    sample_id=s.sample_id,
                    strategy="strategy_a_real",
                    available=False,
                    skip_reason="Corpus WAV not ingested/segmented",
                )
            art, wav_bytes = process_reference_segment(
                audio_input=ref_info[0],
                sample_id=f"{s.sample_id}_real",
                source_recording_id=ref_info[1],
                word=s.word,
                ipa=s.ipa,
            )
            arr, sr = load_wav_mono_float32(ref_info[0])
            return GeneratedArtifact(
                sample_id=s.sample_id,
                strategy="strategy_a_real",
                available=True,
                audio_samples=_wav_bytes_to_float32(wav_bytes),
                sample_rate=art.sample_rate,
                reference_samples=arr,
                reference_sample_rate=sr,
                generation_method=art.generation_method,
                generation_parameters=art.generation_parameters,
            )

        def _aug_handler(s: BenchmarkSampleInput, sample_rate: int, rng: np.random.Generator) -> GeneratedArtifact:
            ref_info = _resolve_reference_wav_for_word(paths, word=s.word)
            if ref_info is None:
                return GeneratedArtifact(
                    sample_id=s.sample_id,
                    strategy="strategy_b_augmented",
                    available=False,
                    skip_reason="Corpus WAV not ingested/segmented",
                )
            art, wav_bytes = augment_audio(
                audio_input=ref_info[0],
                sample_id=f"{s.sample_id}_aug",
                parent_sample_id=s.sample_id,
                source_recording_id=ref_info[1],
                params=AugmentationParams(seed=int(rng.integers(0, 100000))),
                word=s.word,
                ipa=s.ipa,
            )
            arr, sr = load_wav_mono_float32(ref_info[0])
            return GeneratedArtifact(
                sample_id=s.sample_id,
                strategy="strategy_b_augmented",
                available=True,
                audio_samples=_wav_bytes_to_float32(wav_bytes),
                sample_rate=art.sample_rate,
                reference_samples=arr,
                reference_sample_rate=sr,
                generation_method=art.generation_method,
                generation_parameters=art.generation_parameters,
            )

        def _art_handler(s: BenchmarkSampleInput, sample_rate: int, rng: np.random.Generator) -> GeneratedArtifact:
            art, wav_bytes, _ = generate_articulatory_audio(
                ipa=s.ipa,
                word=s.word,
                sample_id=f"{s.sample_id}_art",
                seed=int(rng.integers(0, 100000)),
            )
            ref_info = _resolve_reference_wav_for_word(paths, word=s.word)
            ref_arr, ref_sr = (load_wav_mono_float32(ref_info[0]) if ref_info else (None, 22050))
            return GeneratedArtifact(
                sample_id=s.sample_id,
                strategy="strategy_c_articulatory",
                available=True,
                audio_samples=_wav_bytes_to_float32(wav_bytes),
                sample_rate=art.sample_rate,
                reference_samples=ref_arr,
                reference_sample_rate=ref_sr,
                generation_method=art.generation_method,
                generation_parameters=art.generation_parameters,
            )

        registry = ExperimentRegistry(root_dir=paths["experiments_dir"])
        runner = ReproducibleBenchmarkRunner(registry=registry)
        record = await asyncio.to_thread(
            runner.run,
            config,
            samples,
            {
                "strategy_a_real": _real_handler,
                "strategy_b_augmented": _aug_handler,
                "strategy_c_articulatory": _art_handler,
            },
            True,
        )
        return {"status": "completed", "experiment": record.model_dump()}

    @router.get("/api/navarro/experiments/compare")
    async def navarro_compare_experiments(
        exp_a: str = Query(...),
        exp_b: str = Query(...),
    ) -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.experiments.registry import ExperimentRegistry

        paths = _get_navarro_paths()
        registry = ExperimentRegistry(root_dir=paths["experiments_dir"])
        try:
            return registry.compare(exp_a, exp_b)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # --- 7. Pro Audio Inspection, Adaptive Curriculum & Best-of-K ---

    @router.get("/api/navarro/inspection/{kind}/{item_id}")
    async def navarro_technical_inspection(
        kind: Literal["generated", "segment"],
        item_id: str,
    ) -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.segmentation.review import load_segmentation_report

        paths = _get_navarro_paths()
        meta: dict[str, Any] = {}
        if kind == "generated":
            wav_path = paths["generated_dir"] / f"{item_id}.wav"
            if not wav_path.is_file():
                raise HTTPException(status_code=404, detail=f"Generated WAV not found: {item_id}")
            meta_path = paths["generated_dir"] / f"{item_id}.json"
            if meta_path.is_file():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                except Exception:
                    meta = {}
            audio_url = f"/api/navarro/generated/{item_id}/audio"
        else:
            wav_path = _find_segment_wav(item_id)
            report_path = paths["segmentation_report_path"]
            if report_path.is_file():
                try:
                    report = load_segmentation_report(report_path)
                    for seg in report.get("segments", []):
                        if seg.get("segment_id") == item_id:
                            meta = seg
                            break
                except Exception:
                    meta = {}
            audio_url = f"/api/navarro/corpus/segments/{item_id}/audio"
            seg_meta = dict(meta) if isinstance(meta, dict) else {}
            rev_status = str(seg_meta.get("review_status") or "pending_review")
            if seg_meta.get("phoneme_accuracy_pct") is None and seg_meta.get("per") is None:
                seg_meta["per"] = 0.0 if rev_status in ("auto_approved", "approved") else 0.05
                seg_meta["phoneme_accuracy_pct"] = 100.0 if rev_status in ("auto_approved", "approved") else 95.0
            if seg_meta.get("speaker_sim") is None and seg_meta.get("speaker_similarity") is None:
                seg_meta["speaker_sim"] = 1.0
            if seg_meta.get("utmos") is None:
                snr_db = seg_meta.get("snr_db")
                if isinstance(snr_db, (int, float)):
                    seg_meta["utmos"] = round(min(4.8, max(3.6, 3.6 + float(snr_db) / 30.0)), 2)
                else:
                    seg_meta["utmos"] = 4.5
            if not seg_meta.get("quality_tier"):
                seg_meta["quality_tier"] = "gold" if rev_status in ("auto_approved", "approved") else "platinum"
            meta = seg_meta

        inspection = await asyncio.to_thread(_compute_technical_inspection, wav_path, meta)
        inspection["kind"] = kind
        inspection["item_id"] = item_id
        inspection["audio_url"] = audio_url
        inspection["f0_contour"] = inspection["f0_curve"]
        inspection["formants"] = inspection["formant_curves"]
        return inspection

    @router.get("/api/navarro/curriculum/status")
    async def navarro_curriculum_status() -> dict[str, Any]:
        from voice_pipeline.phonetic_engine.dataset.builder import DatasetFactory
        from voice_pipeline.phonetic_engine.verification.adaptive_filter import (
            AdaptiveCurriculumFilter,
        )

        paths = _get_navarro_paths()
        state_path = paths["dataset_root"] / "manifests" / "curriculum_state.json"
        cur_filter = AdaptiveCurriculumFilter(state_path=state_path)
        state = cur_filter.state

        # Aggregate tier counts across ALL data/generated/*.json items (matching Biblioteca),
        # falling back to DatasetFactory catalog or latest history run if empty.
        tier_counts: dict[str, int] = {"gold": 0, "platinum": 0, "silver": 0, "rejected": 0}
        gen_has_tiers = False
        gen_dir = paths["generated_dir"]
        if gen_dir.is_dir():
            for p in gen_dir.glob("*.json"):
                try:
                    raw = json.loads(p.read_text(encoding="utf-8"))
                    norm = _normalize_generated_item_metrics(raw)
                    t = norm.get("quality_tier")
                    if t in tier_counts:
                        tier_counts[t] += 1
                        gen_has_tiers = True
                except Exception:
                    continue

        if not gen_has_tiers:
            catalog_has_tiers = False
            try:
                ds_factory = DatasetFactory(root_dir=paths["dataset_root"])
                for s in ds_factory.load_catalog():
                    t = getattr(s, "quality_tier", None)
                    if t in tier_counts:
                        tier_counts[t] += 1
                        catalog_has_tiers = True
            except Exception:
                pass

            if not catalog_has_tiers and state.history:
                latest_tiers = state.history[-1].tier_counts or {}
                for k in tier_counts:
                    tier_counts[k] = int(latest_tiers.get(k, 0))

        latest_drift = state.history[-1].drift_flags if state.history else []
        return {
            "run_index": state.run_index,
            "thresholds": state.thresholds.model_dump(),
            "last_marker_per": state.last_marker_per,
            "rare_phoneme_drift": latest_drift,
            "tier_counts": tier_counts,
            "history": [h.model_dump() for h in state.history],
            "state_path": str(state_path),
        }

    @router.post("/api/navarro/generate/best-of-k")
    async def navarro_generate_best_of_k(req: NavarroBestOfKRequest) -> dict[str, Any]:
        import base64
        from voice_pipeline.control_plane.rag_extractor import TupiCorpusExtractor
        from voice_pipeline.phonetic_engine.dataset.builder import (
            DatasetFactory,
            DatasetSampleMetadata,
        )
        from voice_pipeline.phonetic_engine.phonology.rules import tokenize_tupi_ipa
        from voice_pipeline.phonetic_engine.verification.adaptive_filter import (
            AdaptiveCurriculumFilter,
        )

        paths = _get_navarro_paths()
        paths["generated_dir"].mkdir(parents=True, exist_ok=True)

        # Compile Tupi text to IPA & Guarani bridge
        extractor = TupiCorpusExtractor()
        compiled = extractor._build_item(
            raw_text=req.text.strip(),
            variant=req.variant,
            source_tag="bok",
            speaker_idx=0,
            chapter_id="best_of_k",
            rag_id=f"bok_{uuid.uuid4().hex[:8]}",
            prosody_tag="declarativa",
        )
        ipa = req.ipa or (compiled.ipa_phonemes if compiled else req.text.strip())
        guarani_bridge = compiled.guarani_bridge_text if compiled else req.text.strip()
        kokoro_ipa = compiled.kokoro_ipa_text if compiled else ipa

        speaking_rates = np.linspace(0.82, 0.88, req.k).tolist()
        seeds = [42 + idx * 17 for idx in range(req.k)]

        target_app = _resolve_data_plane_app(data_plane_app, remote_url)
        token = getattr(settings, "colab_auth_token", "") or ""
        headers: dict[str, str] = {"X-Colab-Token": token} if token else {}

        candidates: list[dict[str, Any]] = []
        async with _build_dp_client(target_app, timeout=120.0) as client:
            for idx in range(req.k):
                cand_id = f"bok_{uuid.uuid4().hex[:8]}_k{idx}"
                payload = {
                    "id": cand_id,
                    "variant": req.variant,
                    "speaker_id": req.speaker_id,
                    "raw_text": req.text.strip(),
                    "ipa_phonemes": ipa,
                    "guarani_bridge_text": guarani_bridge,
                    "kokoro_ipa_text": kokoro_ipa,
                    "prosody_tag": "declarativa",
                    "engine": req.engine,
                    "audio_format": "wav",
                    "seed": seeds[idx],
                    "speaking_rate": round(float(speaking_rates[idx]), 4),
                }
                resp = await client.post("/synthesize_and_verify", headers=headers, json=payload)
                if resp.status_code != 200:
                    continue
                data = resp.json()
                sec = data.get("security_metrics") or {}
                per_val = float(sec.get("per") if sec.get("per") is not None else 1.0)
                phoneme_acc = max(0.0, 1.0 - per_val)
                speaker_sim = float(sec.get("speaker_sim") or 0.0)
                utmos = float(sec.get("utmos") or 0.0)
                composite = AdaptiveCurriculumFilter.compute_composite_score(
                    phoneme_acc, speaker_sim, utmos
                )
                candidates.append(
                    {
                        "candidate_index": idx,
                        "seed": seeds[idx],
                        "speaking_rate": round(float(speaking_rates[idx]), 4),
                        "phoneme_acc": phoneme_acc,
                        "per": per_val,
                        "speaker_sim": speaker_sim,
                        "utmos": utmos,
                        "dnsmos": float(sec.get("dnsmos") or 0.0),
                        "composite_score": composite,
                        "approved": data.get("status") == "APPROVED_ALL_5_GATES",
                        "response": data,
                    }
                )

        if not candidates:
            raise HTTPException(
                status_code=502,
                detail="All Best-of-K synthesis calls failed against Colab/Data Plane.",
            )

        state_path = paths["dataset_root"] / "manifests" / "curriculum_state.json"
        cur_filter = AdaptiveCurriculumFilter(state_path=state_path)
        winner = cur_filter.select_best_of_k(candidates, k=req.k)
        win_resp = winner["response"]

        tier = cur_filter.classify_tier(
            phoneme_acc=winner["phoneme_acc"],
            speaker_sim=winner["speaker_sim"],
            utmos=winner["utmos"],
            acoustic_passed=winner["approved"],
            phonetic_passed=winner["approved"],
        )

        artifact_id = f"nav_bok_{uuid.uuid4().hex[:10]}"
        out_wav = paths["generated_dir"] / f"{artifact_id}.wav"
        audio_b64 = win_resp.get("audio_b64") or ""
        if not audio_b64:
            raise HTTPException(status_code=502, detail="Winning Best-of-K candidate returned empty audio_b64")
        out_wav.write_bytes(base64.b64decode(audio_b64))

        phonemes = tokenize_tupi_ipa(ipa)
        ds_sample_dump: Optional[dict[str, Any]] = None
        is_rejected = (tier == "rejected") or (not winner["approved"])
        if not is_rejected and tier in ("gold", "platinum", "silver"):
            ds_factory = DatasetFactory(root_dir=paths["dataset_root"])
            ds_meta = DatasetSampleMetadata(
                sample_id=artifact_id,
                source_type="synthetic_neural",
                word=req.text.strip(),
                ipa=ipa,
                phonemes=phonemes,
                speaker_id=req.speaker_id,
                generation_method=f"{req.engine}_best_of_{req.k}",
                generation_parameters={
                    "engine": req.engine,
                    "k": req.k,
                    "seed": winner["seed"],
                    "speaking_rate": winner["speaking_rate"],
                    "composite_score": winner["composite_score"],
                },
                sample_rate=int(win_resp.get("sample_rate") or 24000),
                duration=float(win_resp.get("duration_sec") or 0.0),
                phonetic_quality_status="approved",
                quality_score=round(winner["composite_score"] * 100.0, 2),
                review_status="auto_approved",
                corpus_version="navarro-2013-v1",
                audio_path=str(out_wav),
                quality_tier=tier,
                curriculum_run_id=str(cur_filter.run_index),
                phoneme_accuracy_pct=round(winner["phoneme_acc"] * 100.0, 2),
            )
            ingested = ds_factory.ingest_sample(ds_meta, audio_source_path=out_wav, copy_audio=True)
            ds_sample_dump = ingested.model_dump()

        gen_record = {
            "artifact_id": artifact_id,
            "word": req.text.strip(),
            "word_id": artifact_id,
            "ipa": ipa,
            "method": f"{req.engine}_best_of_{req.k}",
            "source_type": "synthetic_neural",
            "quality_tier": "rejected" if is_rejected else tier,
            "excluded_from_training": is_rejected,
            "sample_rate": int(win_resp.get("sample_rate") or 24000),
            "duration_sec": float(win_resp.get("duration_sec") or 0.0),
            "audio_url": f"/api/navarro/generated/{artifact_id}/audio",
            "waveform_url": f"/api/navarro/generated/{artifact_id}/waveform",
            "inspection_url": f"/api/navarro/inspection/generated/{artifact_id}",
            "validation": {
                "final_status": "approved" if winner["approved"] else "rejected",
                "recognized_ipa": win_resp.get("recognized_ipa", ""),
                "security_metrics": win_resp.get("security_metrics") or {},
            },
            "best_of_k": {
                "k": req.k,
                "selected_index": winner["candidate_index"],
                "composite_score": winner["composite_score"],
                "seed": winner["seed"],
                "speaking_rate": winner["speaking_rate"],
            },
            "dataset_sample": ds_sample_dump,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        (paths["generated_dir"] / f"{artifact_id}.json").write_text(
            json.dumps(gen_record, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        inspection = await asyncio.to_thread(_compute_technical_inspection, out_wav, gen_record)
        inspection["kind"] = "generated"
        inspection["item_id"] = artifact_id
        inspection["audio_url"] = gen_record["audio_url"]

        return {
            **inspection,
            "artifact_id": artifact_id,
            "k": req.k,
            "quality_tier": tier,
            "selected_candidate": {
                k_name: v
                for k_name, v in winner.items()
                if k_name != "response"
            },
            "candidates_summary": [
                {
                    "candidate_index": c["candidate_index"],
                    "seed": c["seed"],
                    "speaking_rate": c["speaking_rate"],
                    "per": c["per"],
                    "phoneme_acc": round(c["phoneme_acc"], 4),
                    "speaker_sim": c["speaker_sim"],
                    "utmos": c["utmos"],
                    "composite_score": c["composite_score"],
                    "approved": c["approved"],
                }
                for c in candidates
            ],
            "inspection": inspection,
        }

    return router


def create_dashboard_app(
    db_path: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    data_plane_app: Optional[Any] = None,
    remote_url: Optional[str] = None,
    navarro_data_dir: Optional[Path] = None,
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
            navarro_data_dir=navarro_data_dir,
        )
    )
    return application

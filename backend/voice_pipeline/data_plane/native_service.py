"""In-process GPU synthesis & 5-Gate Acoustic Bunker service (no HTTP/FastAPI)."""

from __future__ import annotations

import asyncio
import base64
from typing import Any, Optional

from voice_pipeline.config import settings
from voice_pipeline.data_plane.audio_packager import LosslessAudioPackager
from voice_pipeline.data_plane.bunker.bunker_runner import SecurityBunkerRunner
from voice_pipeline.data_plane.colab_trainer import ColabTupiVITSTrainer
from voice_pipeline.data_plane.stage1_synthesizer import Stage1RawSynthesizer
from voice_pipeline.data_plane.stage2_enhancer import Stage2AcousticEnhancer
from voice_pipeline.data_plane.vram_pool import RTX5060ModelPool
from voice_pipeline.phonetic_engine import (
    TupiGroundTruthRegistry,
    TupiPhoneticCompiler,
)
from voice_pipeline.phonetic_engine.fidelity_score import compute_phonetic_fidelity_score
from voice_pipeline.phonetic_engine.phonetic_verifier import AcousticPhoneticAnalyzer
from voice_pipeline.schemas import SynthesizeAndVerifyRequest, SynthesizeAndVerifyResponse

_NEURAL_MODES = frozenset({"REMOTE_GPU", "NEURAL_LOCAL", "REAL"})


class NativeSynthesisService:
    """In-process synthesis + 5-Gate Bunker service for native Colab execution."""

    def __init__(
        self,
        mode: Optional[str] = None,
        trainer: Optional[ColabTupiVITSTrainer] = None,
        *,
        model_pool: Optional[RTX5060ModelPool] = None,
        stage1_synthesizer: Optional[Stage1RawSynthesizer] = None,
        stage2_enhancer: Optional[Stage2AcousticEnhancer] = None,
        bunker_runner: Optional[SecurityBunkerRunner] = None,
        audio_packager: Optional[LosslessAudioPackager] = None,
        ground_truth_registry: Optional[TupiGroundTruthRegistry] = None,
        phonetic_compiler: Optional[TupiPhoneticCompiler] = None,
        phonetic_analyzer: Optional[AcousticPhoneticAnalyzer] = None,
        studio_v2: bool = False,
    ) -> None:
        self.effective_mode = mode or settings.execution_mode
        self.studio_v2 = bool(studio_v2)
        self.model_pool = model_pool or RTX5060ModelPool()
        if model_pool is None:
            self.model_pool.ensure_initialized(mode=self.effective_mode)
        self.stage1_synthesizer = stage1_synthesizer or Stage1RawSynthesizer(mode=self.effective_mode)
        self.stage2_enhancer = stage2_enhancer or Stage2AcousticEnhancer(mode=self.effective_mode)
        self.bunker_runner = bunker_runner or SecurityBunkerRunner(mode=self.effective_mode)
        self.audio_packager = audio_packager or LosslessAudioPackager()
        self.trainer = trainer or ColabTupiVITSTrainer()
        self.ground_truth_registry = ground_truth_registry or TupiGroundTruthRegistry()
        self.phonetic_compiler = phonetic_compiler or TupiPhoneticCompiler()
        self.phonetic_analyzer = phonetic_analyzer or AcousticPhoneticAnalyzer(mode=self.effective_mode)

    def ensure_shared_registry(self) -> None:
        if self.effective_mode in _NEURAL_MODES:
            registry = self.model_pool.get_engine_registry()
            self.stage1_synthesizer.set_engine_registry(registry)
            self.bunker_runner.set_engine_registry(registry)

    async def warmup(self) -> None:
        self.model_pool.ensure_initialized(mode=self.effective_mode)
        if self.effective_mode in _NEURAL_MODES:
            await asyncio.to_thread(
                self.model_pool.warmup_neural_models,
                bunker_runner=self.bunker_runner,
            )
            self.ensure_shared_registry()

    def reload_checkpoint(self, checkpoint_name: Optional[str] = None) -> bool:
        """Force reload of the latest trained VITS checkpoint into mms_grn_direct."""
        if self.effective_mode not in _NEURAL_MODES:
            return False
        self.ensure_shared_registry()
        ckpt_path = (
            self.trainer.resolve_checkpoint_path(checkpoint_name)
            if checkpoint_name
            else self.trainer.resolve_checkpoint_path()
        )
        if not ckpt_path.is_file():
            return False
        registry = self.model_pool.get_engine_registry()
        mms_engine = getattr(registry, "_engines", {}).get("mms_grn_direct")
        if mms_engine is not None and hasattr(mms_engine, "load_checkpoint"):
            mms_engine._checkpoint_loaded = False
            mms_engine.load_checkpoint(ckpt_path)
            return True
        return False

    def _compile_phonetic_metadata(
        self,
        raw_text: str,
        variant: str,
    ) -> tuple[Optional[Any], dict[str, Any]]:
        clean_text = (raw_text or "").strip()
        if not clean_text:
            return None, {
                "phonetic_ir": None,
                "needs_human_review": False,
            }
        try:
            variante_conv = (
                "TUPI_REVITALIZADO"
                if variant == "TUPI_REVITALIZADO"
                else "TUPI_ANTIGO_CLASSICO"
            )
            record = self.ground_truth_registry.analyze_word(
                clean_text,
                variante_convencao=variante_conv,
            )
            ir = self.phonetic_compiler.compile(record)
            ir_summary = {
                "record_id": ir.record_id,
                "ipa_canonica": ir.ipa_canonica,
                "guarani_bridge_sequence": ir.guarani_bridge_sequence,
                "espeak_ipa_sequence": ir.espeak_ipa_sequence,
                "num_segments": len(ir.segments),
                "diacritics_preserved": ir.diacritics_preserved,
                "ambiguous_segments": list(ir.ambiguous_segments),
            }
            return ir, {
                "phonetic_ir": ir_summary,
                "needs_human_review": bool(record.needs_human_review),
            }
        except Exception:
            return None, {
                "phonetic_ir": None,
                "needs_human_review": False,
            }

    def _evaluate_phonetic_fidelity(
        self,
        audio_bytes: bytes,
        ir: Optional[Any],
        *,
        recognized_ipa: Optional[str] = None,
        bunker_metrics: Optional[dict[str, Any]] = None,
    ) -> Optional[dict[str, Any]]:
        if ir is None or not audio_bytes:
            return None
        try:
            measurements = self.phonetic_analyzer.analyze(
                audio_bytes,
                ir,
                recognized_ipa=recognized_ipa,
                bunker_metrics=bunker_metrics,
            )
            report = compute_phonetic_fidelity_score(measurements, ir)
            return {
                "global_score": report.global_score,
                "approved": report.approved,
                "critical_failures": list(report.critical_failures),
                "confidence": report.confidence,
            }
        except Exception:
            return None

    async def synthesize_and_verify(
        self,
        req: SynthesizeAndVerifyRequest,
        *,
        record_sample: bool = True,
        noise_scale: Optional[float] = None,
        speaking_rate_delta: Optional[float] = None,
    ) -> dict[str, Any]:
        """Single-pass neural TTS synthesis, studio normalization, lossless packaging & 5-Gate Bunker."""
        if self.effective_mode in _NEURAL_MODES:
            self.ensure_shared_registry()
            ckpt_path = self.trainer.resolve_checkpoint_path()
            if ckpt_path.is_file():
                registry = self.model_pool.get_engine_registry()
                mms_engine = getattr(registry, "_engines", {}).get("mms_grn_direct")
                if (
                    mms_engine is not None
                    and hasattr(mms_engine, "load_checkpoint")
                    and not getattr(mms_engine, "_checkpoint_loaded", False)
                ):
                    await asyncio.to_thread(mms_engine.load_checkpoint, ckpt_path)

        synth_kwargs: dict[str, Any] = {
            "guarani_bridge_text": req.guarani_bridge_text,
            "kokoro_ipa_text": req.kokoro_ipa_text,
            "engine": req.engine,
        }
        if noise_scale is not None:
            synth_kwargs["noise_scale"] = noise_scale
        if speaking_rate_delta is not None:
            synth_kwargs["speaking_rate_delta"] = speaking_rate_delta

        async with self.model_pool.stage1_lock:
            try:
                st1 = await asyncio.to_thread(
                    self.stage1_synthesizer.synthesize_waveform,
                    req.ipa_phonemes,
                    req.speaker_id,
                    req.variant,
                    req.raw_text,
                    **synth_kwargs,
                )
            except TypeError:
                st1 = await asyncio.to_thread(
                    self.stage1_synthesizer.synthesize_waveform,
                    req.ipa_phonemes,
                    req.speaker_id,
                    req.variant,
                    req.raw_text,
                    guarani_bridge_text=req.guarani_bridge_text,
                    kokoro_ipa_text=req.kokoro_ipa_text,
                    engine=req.engine,
                )

        if self.effective_mode in _NEURAL_MODES:
            self.model_pool.mark_slot_loaded("stage1_engine", True)

        async with self.model_pool.stage2_lock:
            conditioned, _, out_sr = await asyncio.to_thread(
                self.stage2_enhancer.condition_waveform,
                st1.samples,
                st1.sample_rate,
            )
            packed = await self.audio_packager.package_async(
                conditioned,
                out_sr,
                audio_format=req.audio_format,
                normalize=False,
            )
            if self.effective_mode in _NEURAL_MODES:
                self.model_pool.mark_slot_loaded("stage2_enhancer", True)

        async with self.model_pool.bunker_lock:
            eval_res = await asyncio.to_thread(
                self.bunker_runner.evaluate_detailed,
                packed.audio_bytes,
                req.ipa_phonemes,
                req.speaker_id,
                req.variant,
                engine_used=st1.engine_used,
            )
            if self.effective_mode in _NEURAL_MODES:
                for slot in ("gate2_xlsr", "gate3_dnsmos", "gate4_ecapa", "gate5_silero"):
                    self.model_pool.mark_slot_loaded(slot, True)

        ir, phonetic_meta = await asyncio.to_thread(
            self._compile_phonetic_metadata,
            req.raw_text,
            req.variant,
        )
        fidelity_summary = await asyncio.to_thread(
            self._evaluate_phonetic_fidelity,
            packed.audio_bytes,
            ir,
            recognized_ipa=eval_res.recognized_ipa,
            bunker_metrics=eval_res.security_metrics.model_dump(),
        )
        diagnostics = {
            **phonetic_meta,
            "phonetic_fidelity": fidelity_summary,
            "phrase_completeness": getattr(getattr(eval_res, "gate2", None), "phrase_completeness", None),
        }

        if not eval_res.approved:
            rejected_audio_b64 = base64.b64encode(packed.audio_bytes).decode("ascii")
            resp = SynthesizeAndVerifyResponse(
                id=req.id,
                status="REJECTED",
                failed_gate=eval_res.failed_gate,  # type: ignore[arg-type]
                failure_reason=eval_res.failure_reason,
                engine_used=st1.engine_used,
                recognized_ipa=eval_res.recognized_ipa,
                sample_rate=packed.sample_rate,
                audio_format=req.audio_format,
                duration_sec=packed.duration_sec,
                audio_b64=rejected_audio_b64,
                security_metrics=eval_res.security_metrics,
            )
            payload = resp.model_dump()
            payload["security_metrics"]["diagnostics"] = diagnostics
            payload.update(diagnostics)
            return payload

        if record_sample:
            await asyncio.to_thread(
                self.trainer.record_approved_sample,
                req.id,
                req.raw_text,
                req.guarani_bridge_text or "",
                req.ipa_phonemes,
                req.speaker_id,
                packed.audio_bytes,
                req.audio_format,
                packed.sample_rate,
            )

        audio_b64 = base64.b64encode(packed.audio_bytes).decode("ascii")
        resp = SynthesizeAndVerifyResponse(
            id=req.id,
            status="APPROVED_ALL_5_GATES",
            failed_gate=None,
            failure_reason=None,
            engine_used=st1.engine_used,
            recognized_ipa=eval_res.recognized_ipa,
            sample_rate=packed.sample_rate,
            audio_format=req.audio_format,
            duration_sec=packed.duration_sec,
            audio_b64=audio_b64,
            security_metrics=eval_res.security_metrics,
        )
        payload = resp.model_dump()
        payload["security_metrics"]["diagnostics"] = diagnostics
        payload.update(diagnostics)
        return payload

    def _apply_studio_v2_postprocess(
        self,
        audio_bytes: bytes,
        audio_format: str,
    ) -> tuple[bytes, int, float, Optional[dict[str, Any]]]:
        """Apply Studio v2 audio mastering and spectrogram audit metrics on winning audio."""
        decoded = self.audio_packager.decode(audio_bytes)
        samples = decoded.samples
        sr = int(decoded.sample_rate)

        try:
            from voice_pipeline.audio import audio_mastering as _am  # type: ignore[import-not-found]

            for fn_name in ("master_audio", "master_waveform", "apply_mastering"):
                fn = getattr(_am, fn_name, None)
                if callable(fn):
                    try:
                        out = fn(samples, sample_rate=sr)
                    except TypeError:
                        out = fn(samples, sr)
                    if isinstance(out, tuple):
                        samples = out[0]
                        if len(out) > 1 and isinstance(out[1], dict) and out[1].get("sample_rate"):
                            sr = int(out[1]["sample_rate"])
                        else:
                            sr = 16000
                    else:
                        samples = out
                        sr = 16000
                    break
        except Exception:
            pass

        if sr != 16000:
            import math
            import numpy as np
            from scipy.signal import resample_poly

            g = math.gcd(16000, sr)
            samples = resample_poly(np.asarray(samples, dtype=np.float64), 16000 // g, sr // g)
            sr = 16000

        spectral_metrics: Optional[dict[str, Any]] = None
        try:
            from voice_pipeline.audio import spectrogram_auditor as _sa  # type: ignore[import-not-found]

            for fn_name in ("audit_waveform", "audit_audio", "extract_spectral_metrics", "analyze_spectrogram", "audit_spectrogram"):
                fn = getattr(_sa, fn_name, None)
                if callable(fn):
                    try:
                        res = fn(samples, sample_rate=sr)
                    except TypeError:
                        res = fn(samples, sr)
                    if isinstance(res, dict):
                        spectral_metrics = res
                    elif hasattr(res, "to_dict"):
                        spectral_metrics = res.to_dict()
                    elif hasattr(res, "model_dump"):
                        spectral_metrics = res.model_dump()
                    elif hasattr(res, "__dict__"):
                        spectral_metrics = dict(vars(res))
                    break
        except Exception:
            spectral_metrics = None

        mastered_bytes = self.audio_packager.encode(
            samples,
            16000,
            audio_format=audio_format,
            bits_per_sample=16,
        )
        duration_sec = float(len(samples) / 16000.0)
        return mastered_bytes, 16000, duration_sec, spectral_metrics

    async def synthesize_best_of_k(
        self,
        req: SynthesizeAndVerifyRequest,
        k: int = 3,
        studio_v2: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Generate up to `k` candidates, pick highest composite score, and record only winner."""
        use_studio_v2 = self.studio_v2 if studio_v2 is None else bool(studio_v2)
        attempts = max(1, int(k))
        best_payload: Optional[dict[str, Any]] = None
        best_score = -1.0
        best_approved = False
        cands_run = 0

        candidate_profiles = [
            (0.60, 0.0),
            (0.50, -0.03),
            (0.72, 0.02),
        ]
        for idx in range(attempts):
            ns, srd = candidate_profiles[idx % len(candidate_profiles)]
            try:
                cand = await self.synthesize_and_verify(
                    req,
                    record_sample=False,
                    noise_scale=ns,
                    speaking_rate_delta=srd,
                )
            except TypeError:
                cand = await self.synthesize_and_verify(req, record_sample=False)
            cands_run += 1
            sec = cand.get("security_metrics") or {}
            per = sec.get("per")
            acc = max(0.0, 1.0 - float(per)) if isinstance(per, (int, float)) else 0.0
            sim = float(sec.get("speaker_sim") or 0.0)
            utmos = float(sec.get("utmos") or 0.0)
            score = 0.5 * acc + 0.3 * sim + 0.2 * min(1.0, utmos / 5.0)
            approved = cand.get("status") == "APPROVED_ALL_5_GATES"

            if best_payload is None or (approved and not best_approved) or (approved == best_approved and score > best_score):
                best_payload = cand
                best_score = score
                best_approved = approved

            if approved and acc >= 0.98:
                break

        assert best_payload is not None
        if best_approved and best_payload.get("audio_b64"):
            audio_bytes = base64.b64decode(best_payload["audio_b64"])
            sample_rate = int(best_payload.get("sample_rate") or 24000)
            if use_studio_v2:
                audio_bytes, sample_rate, duration_sec, spectral_metrics = await asyncio.to_thread(
                    self._apply_studio_v2_postprocess,
                    audio_bytes,
                    req.audio_format,
                )
                best_payload["audio_b64"] = base64.b64encode(audio_bytes).decode("ascii")
                best_payload["sample_rate"] = sample_rate
                best_payload["duration_sec"] = round(duration_sec, 4)
                best_payload["studio_v2_mastered"] = True
                if spectral_metrics is not None:
                    best_payload["spectral_metrics"] = spectral_metrics
                    sec_metrics = best_payload.get("security_metrics")
                    if isinstance(sec_metrics, dict):
                        sec_metrics.setdefault("diagnostics", {})["spectral_metrics"] = spectral_metrics
            await asyncio.to_thread(
                self.trainer.record_approved_sample,
                req.id,
                req.raw_text,
                req.guarani_bridge_text or "",
                req.ipa_phonemes,
                req.speaker_id,
                audio_bytes,
                req.audio_format,
                sample_rate,
            )
        best_payload["best_of_k"] = {
            "k": attempts,
            "attempts": cands_run,
            "winner_score": round(best_score, 4),
        }
        return best_payload

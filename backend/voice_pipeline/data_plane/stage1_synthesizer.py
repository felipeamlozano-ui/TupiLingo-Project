"""Stage 1 neural speech synthesizer delegating to Node2EngineRegistry (or TEST_MOCK DSP)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np

from voice_pipeline.config import settings
from voice_pipeline.control_plane.g2p.fst_compiler import TupiG2PCompiler
from voice_pipeline.data_plane.audio_packager import decode_audio_bytes, encode_wav_pcm
from voice_pipeline.data_plane.bunker.gate4_speaker import speaker_f0_hz
from voice_pipeline.schemas import TupiVariant

_EDGE_SILENCE_MS = 120.0
_NEURAL_MODES = frozenset({"REMOTE_GPU", "NEURAL_LOCAL", "REAL"})


@dataclass(frozen=True)
class Stage1WaveformResult:
    """Raw mono waveform and metadata returned by Stage 1 neural or mock synthesis."""

    samples: np.ndarray
    sample_rate: int
    engine_used: str
    voice_id: str
    latency_ms: float
    metadata: dict[str, Any] = field(default_factory=dict)


def compute_speaker_f0(speaker_id: str) -> float:
    """Return studio manifest F0 (Hz) if available, else deterministic speaker hash F0."""
    return speaker_f0_hz(speaker_id)


def encode_pcm16_wav(samples: np.ndarray, sample_rate: int) -> bytes:
    """Encode float64 waveform in [-1, 1] as clean 16-bit PCM mono WAV without 'TUPI' chunk."""
    return encode_wav_pcm(samples, sample_rate, bits_per_sample=16)


def decode_wav_mono_float(wav_bytes: bytes) -> tuple[np.ndarray, int]:
    """Decode WAV or FLAC payload into mono float64 samples and sample rate."""
    decoded = decode_audio_bytes(wav_bytes)
    return decoded.samples, decoded.sample_rate


class Stage1RawSynthesizer:
    """Synthesizes 24 kHz mono speech via Node2EngineRegistry (MMS-GRN / Kokoro / Seed-VC)."""

    def __init__(
        self,
        mode: Optional[str] = None,
        sample_rate: Optional[int] = None,
        g2p: Optional[TupiG2PCompiler] = None,
        engine_registry: Any = None,
    ) -> None:
        self._mode_override = mode
        self.sample_rate = int(sample_rate or settings.target_sample_rate)
        self._g2p = g2p or TupiG2PCompiler()
        self._engine_registry = engine_registry

    @property
    def mode(self) -> str:
        return self._mode_override or settings.execution_mode

    @property
    def is_neural(self) -> bool:
        return self.mode in _NEURAL_MODES

    def set_engine_registry(self, registry: Any) -> None:
        self._engine_registry = registry

    def _get_registry(self) -> Any:
        if self._engine_registry is None:
            from voice_pipeline.data_plane.node2_engines import Node2EngineRegistry

            self._engine_registry = Node2EngineRegistry()
        return self._engine_registry

    def _synthesize_real(
        self,
        ipa_phonemes: str,
        speaker_id: str,
        variant: TupiVariant | str,
        raw_text: str,
        *,
        guarani_bridge_text: str = "",
        kokoro_ipa_text: str = "",
        engine: str = "auto",
        target_sample_rate: Optional[int] = None,
    ) -> Stage1WaveformResult:
        """Delegate synthesis to the empirically selected Node 2 neural engine."""
        if (engine or "").strip().lower() == "test_mock":
            raise ValueError("test_mock engine is strictly prohibited in neural GPU modes.")
        sr = int(target_sample_rate or self.sample_rate)
        registry = self._get_registry()
        res = registry.synthesize(
            engine=engine or settings.synthesis_engine or "auto",
            raw_text=raw_text,
            ipa_phonemes=ipa_phonemes,
            guarani_bridge_text=guarani_bridge_text,
            kokoro_ipa_text=kokoro_ipa_text,
            speaker_id=speaker_id,
            variant=variant,  # type: ignore[arg-type]
            target_sample_rate=sr,
        )
        return Stage1WaveformResult(
            samples=np.asarray(res.audio, dtype=np.float64).reshape(-1),
            sample_rate=int(res.sample_rate),
            engine_used=str(res.engine_used),
            voice_id=str(res.voice_id),
            latency_ms=float(res.latency_ms),
            metadata=dict(res.metadata or {}),
        )

    def _build_phoneme_timeline(
        self,
        bridge: dict[str, Any],
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Build sample-level (F1, F2, F3, amplitude_envelope) arrays for TEST_MOCK fixtures."""
        entries = list(bridge.get("phonemes") or [])
        if not entries:
            entries = [
                {
                    "symbol": "a",
                    "category": "vowel",
                    "voiced": True,
                    "f1_hz": 730.0,
                    "f2_hz": 1180.0,
                    "f3_hz": 2450.0,
                    "duration_ms": 95.0,
                    "glottal_closure_ms": 0.0,
                    "nasal_murmur_ms": 0.0,
                }
            ]

        sr = self.sample_rate
        f1_chunks: list[np.ndarray] = []
        f2_chunks: list[np.ndarray] = []
        f3_chunks: list[np.ndarray] = []
        amp_chunks: list[np.ndarray] = []

        for entry in entries:
            symbol = str(entry.get("symbol", "a"))
            category = str(entry.get("category", "vowel"))
            dur_ms = float(np.clip(float(entry.get("duration_ms") or 90.0), 80.0, 115.0))
            n_samples = max(int(round(sr * (dur_ms / 1000.0))), 64)

            f1 = float(entry.get("f1_hz") or 0.0)
            f2 = float(entry.get("f2_hz") or 0.0)
            f3 = float(entry.get("f3_hz") or 0.0)
            f1 = f1 if f1 > 50.0 else 380.0
            f2 = f2 if f2 > 100.0 else 1450.0
            f3 = f3 if f3 > 100.0 else 2400.0

            glottal_ms = float(entry.get("glottal_closure_ms") or 0.0)
            nasal_murmur_ms = float(entry.get("nasal_murmur_ms") or 0.0)

            f1_seg = np.full(n_samples, f1, dtype=np.float64)
            f2_seg = np.full(n_samples, f2, dtype=np.float64)
            f3_seg = np.full(n_samples, f3, dtype=np.float64)
            amp_seg = np.ones(n_samples, dtype=np.float64)

            if symbol == "ʔ" or glottal_ms > 0.0:
                closure_ms = max(45.0, glottal_ms)
                closure_n = min(
                    n_samples - max(16, n_samples // 4), int(round(sr * (closure_ms / 1000.0)))
                )
                ramp_n = max(4, min(closure_n // 5, int(round(sr * 0.005))))
                zero_start = ramp_n
                zero_end = max(zero_start + 1, closure_n - ramp_n)

                amp_seg[:ramp_n] = 0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, ramp_n)))
                amp_seg[zero_start:zero_end] = 0.0
                up_n = min(ramp_n, n_samples - zero_end)
                if up_n > 0:
                    amp_seg[zero_end : zero_end + up_n] = 0.5 * (
                        1.0 - np.cos(np.linspace(0.0, np.pi, up_n))
                    )
                    amp_seg[zero_end + up_n :] = 0.85
                f1_seg[:] = 420.0
                f2_seg[:] = 1350.0
                f3_seg[:] = 2350.0
            elif nasal_murmur_ms > 0.0:
                murmur_n = min(n_samples - 16, int(round(sr * (nasal_murmur_ms / 1000.0))))
                if murmur_n > 0:
                    f1_seg[:murmur_n] = 250.0
                    f2_seg[:murmur_n] = 1000.0
                    f3_seg[:murmur_n] = 2200.0
                    amp_seg[:murmur_n] = 0.65
                    amp_seg[murmur_n:] = 0.92
            elif category in {"plosive", "labialized_plosive"} and not bool(entry.get("voiced", True)):
                burst_n = max(8, min(n_samples // 3, int(round(sr * 0.022))))
                amp_seg[:burst_n] = 0.40
                amp_seg[burst_n:] = 0.82
            elif category in {"fricative", "affricate"}:
                amp_seg[:] = 0.78
            else:
                amp_seg[:] = 0.96

            f1_chunks.append(f1_seg)
            f2_chunks.append(f2_seg)
            f3_chunks.append(f3_seg)
            amp_chunks.append(amp_seg)

        f1_arr = np.concatenate(f1_chunks)
        f2_arr = np.concatenate(f2_chunks)
        f3_arr = np.concatenate(f3_chunks)
        amp_arr = np.concatenate(amp_chunks)

        smooth_n = max(3, int(round(sr * 0.010)))
        if len(f1_arr) > smooth_n:
            kernel = np.ones(smooth_n, dtype=np.float64) / float(smooth_n)
            f1_arr = np.convolve(np.pad(f1_arr, smooth_n // 2, mode="edge"), kernel, mode="valid")[
                : len(f1_arr)
            ]
            f2_arr = np.convolve(np.pad(f2_arr, smooth_n // 2, mode="edge"), kernel, mode="valid")[
                : len(f2_arr)
            ]
            f3_arr = np.convolve(np.pad(f3_arr, smooth_n // 2, mode="edge"), kernel, mode="valid")[
                : len(f3_arr)
            ]

        return f1_arr, f2_arr, f3_arr, amp_arr

    def _synthesize_test_mock(
        self,
        ipa_phonemes: str,
        speaker_id: str,
        variant: TupiVariant | str,
        raw_text: str = "",
    ) -> Stage1WaveformResult:
        """Offline TEST_MOCK formant waveform generator without any RIFF 'TUPI' chunk."""
        src_ipa = (ipa_phonemes or "").strip() or self._g2p.grapheme_to_ipa(raw_text, variant)  # type: ignore[arg-type]
        bridge = self._g2p.synthesize_phonetic_bridge(src_ipa, variant)  # type: ignore[arg-type]
        f1_arr, f2_arr, f3_arr, amp_arr = self._build_phoneme_timeline(bridge)

        sr = self.sample_rate
        n_active = len(amp_arr)
        f0_base = compute_speaker_f0(speaker_id)
        t_norm = np.linspace(0.0, 1.0, n_active, endpoint=False, dtype=np.float64)
        inst_f0 = f0_base * (1.0 + 0.012 * np.sin(np.pi * t_norm) - 0.006 * t_norm)
        phase = 2.0 * np.pi * np.cumsum(inst_f0) / float(sr)

        max_harmonic = max(2, min(14, int(min(4400.0, 0.42 * sr) // max(f0_base, 80.0))))
        upper_gains: list[np.ndarray] = []
        upper_waves: list[np.ndarray] = []

        for k in range(2, max_harmonic + 1):
            fk = float(k) * inst_f0
            res1 = 1.00 * np.exp(-0.5 * ((fk - f1_arr) / 130.0) ** 2)
            res2 = 1.25 * np.exp(-0.5 * ((fk - f2_arr) / 190.0) ** 2)
            res3 = 0.25 * np.exp(-0.5 * ((fk - f3_arr) / 240.0) ** 2)
            gain_k = (0.18 + res1 + res2 + res3) / (float(k) ** 0.72)
            upper_gains.append(gain_k)
            upper_waves.append(gain_k * np.sin(float(k) * phase))

        upper_gain_sum = np.sum(upper_gains, axis=0)
        upper_wave_sum = np.sum(upper_waves, axis=0)
        g1_base = 0.35 + np.exp(-0.5 * ((inst_f0 - f1_arr) / 160.0) ** 2)
        g1 = np.maximum(g1_base, 0.65 * upper_gain_sum)
        total_gain = np.maximum(g1 + upper_gain_sum, 1e-6)
        active = ((g1 * np.sin(phase) + upper_wave_sum) / total_gain) * amp_arr

        fade_n = min(n_active // 4, int(round(sr * 0.012)))
        if fade_n > 1:
            fade_in = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, fade_n)))
            fade_out = 0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, fade_n)))
            active[:fade_n] *= fade_in
            active[-fade_n:] *= fade_out

        nonzero_mask = np.abs(amp_arr) > 1e-6
        if np.any(nonzero_mask):
            active[nonzero_mask] -= float(np.mean(active[nonzero_mask]))
            if fade_n > 1:
                active[:fade_n] *= fade_in
                active[-fade_n:] *= fade_out

        peak = float(np.max(np.abs(active)))
        if peak > 1e-9:
            active = active * (0.72 / peak)

        edge_n = int(round(sr * (_EDGE_SILENCE_MS / 1000.0)))
        edge_zeros = np.zeros(edge_n, dtype=np.float64)
        waveform = np.concatenate([edge_zeros, active, edge_zeros])
        return Stage1WaveformResult(
            samples=waveform,
            sample_rate=sr,
            engine_used="test_mock",
            voice_id=speaker_id,
            latency_ms=1.0,
            metadata={"mode": self.mode},
        )

    def synthesize_waveform(
        self,
        ipa_phonemes: str,
        speaker_id: str,
        variant: TupiVariant | str = "TUPI_CLASSICO",
        raw_text: str = "",
        *,
        guarani_bridge_text: str = "",
        kokoro_ipa_text: str = "",
        engine: str = "auto",
        target_sample_rate: Optional[int] = None,
    ) -> Stage1WaveformResult:
        """Synthesize mono waveform via real Node 2 neural engine or TEST_MOCK fixture."""
        if self.is_neural:
            return self._synthesize_real(
                ipa_phonemes=ipa_phonemes,
                speaker_id=speaker_id,
                variant=variant,
                raw_text=raw_text,
                guarani_bridge_text=guarani_bridge_text,
                kokoro_ipa_text=kokoro_ipa_text,
                engine=engine,
                target_sample_rate=target_sample_rate,
            )
        return self._synthesize_test_mock(ipa_phonemes, speaker_id, variant, raw_text=raw_text)

    def synthesize(
        self,
        ipa_phonemes: str,
        speaker_id: str,
        variant: TupiVariant | str = "TUPI_CLASSICO",
        raw_text: str = "",
        *,
        guarani_bridge_text: str = "",
        kokoro_ipa_text: str = "",
        engine: str = "auto",
    ) -> bytes:
        """Synthesize 24 kHz 16-bit PCM mono WAV (no RIFF 'TUPI' chunk)."""
        res = self.synthesize_waveform(
            ipa_phonemes=ipa_phonemes,
            speaker_id=speaker_id,
            variant=variant,
            raw_text=raw_text,
            guarani_bridge_text=guarani_bridge_text,
            kokoro_ipa_text=kokoro_ipa_text,
            engine=engine,
        )
        return encode_wav_pcm(res.samples, res.sample_rate, bits_per_sample=16)

    async def synthesize_async(
        self,
        ipa_phonemes: str,
        speaker_id: str,
        variant: TupiVariant | str = "TUPI_CLASSICO",
        raw_text: str = "",
    ) -> bytes:
        """Async wrapper executing Stage 1 synthesis off the event loop."""
        return await asyncio.to_thread(self.synthesize, ipa_phonemes, speaker_id, variant, raw_text)

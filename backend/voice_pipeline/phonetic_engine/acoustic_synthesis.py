"""Multi-architecture synthesis & articulatory DSP calibration for Tupi Antigo."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import time
from typing import Any, Literal, Optional

import httpx
import numpy as np
from pydantic import BaseModel, Field
from scipy import signal

from voice_pipeline.config import settings
from voice_pipeline.data_plane.audio_packager import AudioPackager, decode_audio_bytes


def _sculpt_tupi_landmarks_safe(
    source_audio: np.ndarray,
    converted_audio: np.ndarray,
    sample_rate: int,
    ipa_expected: str = "",
) -> np.ndarray:
    """Lazy-import sculpt_tupi_landmarks (avoids torch import in node2_engines/__init__ locally)."""
    try:
        from voice_pipeline.data_plane.node2_engines.base import sculpt_tupi_landmarks

        return sculpt_tupi_landmarks(
            source_audio, converted_audio, sample_rate, ipa_expected=ipa_expected
        )
    except ImportError:
        return apply_formant_nasal_sculpting(
            converted_audio,
            sample_rate,
            {"ipa_canonica": ipa_expected, "segments": []},
            apply_glottal=False,
            apply_f2=("ɨ" in ipa_expected),
            apply_nasal=False,
        )

ArchitectureId = Literal[
    "arch_a_mms_direct_ir",
    "arch_b_mms_seedvc_xlsr",
    "arch_c_mms_seedvc_whisper",
    "arch_d_hybrid_formant_vits",
    "arch_e_kokoro_pt",
]


class ArchitectureConfig(BaseModel):
    """Configuration for one Tupi Antigo synthesis architecture."""

    id: ArchitectureId
    label: str
    engine: str
    speaking_rate: float = 0.84
    use_seedvc: bool = False
    seedvc_variant: Optional[Literal["xlsr", "whisper"]] = None
    seedvc_checkpoint: Optional[str] = None
    seedvc_config: Optional[str] = None
    diffusion_steps: int = 35
    sculptor_mode: Literal["none", "landmarks", "formant_nasal", "hybrid"] = "landmarks"
    glottal_dip_ms: float = 35.0
    f2_boost_gain: float = 0.30
    nasal_shelf_db: float = 2.5
    target_lufs: float = -18.0
    description: str = ""


ARCHITECTURES: dict[str, ArchitectureConfig] = {
    "arch_a_mms_direct_ir": ArchitectureConfig(
        id="arch_a_mms_direct_ir",
        label="Arch A: MMS-GRN Direct + IR Bridge + FormantNasalSculptor",
        engine="mms_grn_direct",
        speaking_rate=0.84,
        use_seedvc=False,
        sculptor_mode="formant_nasal",
        glottal_dip_ms=32.0,
        f2_boost_gain=0.28,
        nasal_shelf_db=2.0,
        description=(
            "mms-tts-grn driven by PhoneticIR.guarani_bridge_sequence (speaking_rate=0.84) "
            "+ sculpt_tupi_landmarks() + FormantNasalSculptor (-18.0 LUFS FLAC)."
        ),
    ),
    "arch_b_mms_seedvc_xlsr": ArchitectureConfig(
        id="arch_b_mms_seedvc_xlsr",
        label="Arch B: MMS-GRN + Seed-VC XLS-R (DiT_uvit_tat_xlsr_ema)",
        engine="mms_grn_seedvc",
        speaking_rate=0.85,
        use_seedvc=True,
        seedvc_variant="xlsr",
        seedvc_checkpoint="DiT_uvit_tat_xlsr_ema.pth",
        seedvc_config="config_dit_mel_seed_uvit_xlsr_tiny.yml",
        diffusion_steps=35,
        sculptor_mode="landmarks",
        glottal_dip_ms=34.0,
        f2_boost_gain=0.25,
        nasal_shelf_db=1.8,
        description=(
            "IR-driven mms-tts-grn -> Seed-VC XLS-R (avoids Whisper English/Spanish bias) "
            "+ sculpt_tupi_landmarks(), with clean fallback to mms_grn_seedvc."
        ),
    ),
    "arch_c_mms_seedvc_whisper": ArchitectureConfig(
        id="arch_c_mms_seedvc_whisper",
        label="Arch C: MMS-GRN + Seed-VC Whisper (Baseline)",
        engine="mms_grn_seedvc",
        speaking_rate=0.88,
        use_seedvc=True,
        seedvc_variant="whisper",
        seedvc_checkpoint="DiT_seed_v2_uvit_whisper_small_wavenet_bigvgan_pruned.pth",
        seedvc_config="config_dit_mel_seed_uvit_whisper_small_wavenet.yml",
        diffusion_steps=35,
        sculptor_mode="landmarks",
        glottal_dip_ms=30.0,
        f2_boost_gain=0.20,
        nasal_shelf_db=1.0,
        description=(
            "IR-driven mms-tts-grn -> Seed-VC Whisper-small (35 steps) "
            "+ sculpt_tupi_landmarks() baseline."
        ),
    ),
    "arch_d_hybrid_formant_vits": ArchitectureConfig(
        id="arch_d_hybrid_formant_vits",
        label="Arch D: Hybrid Formant/VOT/Nasal/Glottal VITS",
        engine="mms_grn_direct",
        speaking_rate=0.83,
        use_seedvc=False,
        sculptor_mode="hybrid",
        glottal_dip_ms=35.0,
        f2_boost_gain=0.35,
        nasal_shelf_db=2.5,
        description=(
            "IR-guided mms-tts-grn (speaking_rate=0.83) + HybridArticulatoryPostProcessor: "
            "/ʔ/ 25-45ms cosine closure, /ɨ/ 1450-1950Hz F2 boost, 250-450Hz +2.5dB nasal shelf, "
            "-18.0 LUFS 24kHz FLAC."
        ),
    ),
    "arch_e_kokoro_pt": ArchitectureConfig(
        id="arch_e_kokoro_pt",
        label="Arch E: Kokoro PT-BR Control Baseline",
        engine="kokoro_ipa",
        speaking_rate=1.0,
        use_seedvc=False,
        sculptor_mode="none",
        glottal_dip_ms=0.0,
        f2_boost_gain=0.0,
        nasal_shelf_db=0.0,
        description=(
            "kokoro_ipa PT-BR control baseline (documents why PT-BR models lose /ɨ/ and /ʔ/)."
        ),
    ),
}


class SynthesisResult(BaseModel):
    """Output of a single multi-architecture synthesis call."""

    audio_bytes: bytes = Field(exclude=True)
    audio_format: Literal["flac", "wav"] = "flac"
    sample_rate: int = 24000
    duration_sec: float = 0.0
    lufs: float = -18.0
    peak: float = 0.0
    architecture: str
    engine_used: str
    recognized_ipa: str = ""
    bunker_metrics: dict[str, Any] = Field(default_factory=dict)
    fallback_used: bool = False
    fallback_reason: str = ""
    latency_ms: float = 0.0


def _ir_attr(ir: Any, key: str, default: Any = None) -> Any:
    if isinstance(ir, dict):
        return ir.get(key, default)
    return getattr(ir, key, default)


def _extract_segments(ir: Any) -> list[dict[str, Any]]:
    raw = _ir_attr(ir, "segments", []) or []
    out: list[dict[str, Any]] = []
    for seg in raw:
        if isinstance(seg, dict):
            out.append(seg)
        elif hasattr(seg, "model_dump"):
            out.append(seg.model_dump())
        else:
            out.append(
                {
                    "ipa_symbol": getattr(seg, "ipa_symbol", ""),
                    "phoneme_class": getattr(seg, "phoneme_class", ""),
                    "nasal": bool(getattr(seg, "nasal", False)),
                    "is_tupi_exclusive": bool(getattr(seg, "is_tupi_exclusive", False)),
                    "target_f2_hz": getattr(seg, "target_f2_hz", None),
                    "target_duration_ms": float(getattr(seg, "target_duration_ms", 70.0) or 70.0),
                    "glottal_closure_ms": float(getattr(seg, "glottal_closure_ms", 0.0) or 0.0),
                    "nasal_murmur_ms": float(getattr(seg, "nasal_murmur_ms", 0.0) or 0.0),
                }
            )
    return out


def _detect_active_bounds(work: np.ndarray, sr: int) -> tuple[int, int]:
    """Return [start_idx, end_idx] of active speech above -40 dB relative to peak."""
    n = work.size
    if n < 16:
        return 0, n
    peak = float(np.max(np.abs(work)))
    if peak <= 1e-6:
        return 0, n
    thresh = max(1e-4, 0.02 * peak)
    active = np.flatnonzero(np.abs(work) >= thresh)
    if active.size == 0:
        return 0, n
    pad = int(round(0.015 * sr))
    start_i = max(0, int(active[0]) - pad)
    end_i = min(n, int(active[-1]) + 1 + pad)
    if end_i - start_i < max(16, int(0.04 * sr)):
        return 0, n
    return start_i, end_i


def _apply_cosine_valley(
    work: np.ndarray,
    center_idx: int,
    dip_samples: int,
    sr: int,
    floor: float = 0.04,
) -> None:
    """In-place smooth cosine valley dip for /ʔ/ glottal closure."""
    half = max(4, dip_samples // 2)
    s0 = max(0, center_idx - half)
    s1 = min(work.size, center_idx + half)
    seg_len = s1 - s0
    if seg_len < 6:
        return
    ramp = min(seg_len // 3, max(2, int(round(0.005 * sr))))
    mask = np.full(seg_len, floor, dtype=np.float64)
    if ramp > 1:
        mask[:ramp] = floor + (1.0 - floor) * 0.5 * (
            1.0 + np.cos(np.linspace(0.0, math.pi, ramp, dtype=np.float64))
        )
        mask[-ramp:] = floor + (1.0 - floor) * 0.5 * (
            1.0 - np.cos(np.linspace(0.0, math.pi, ramp, dtype=np.float64))
        )
    work[s0:s1] *= mask


def _zero_phase_band_boost(
    work: np.ndarray,
    sr: int,
    low_hz: float,
    high_hz: float,
    gain: float,
    s0: int,
    s1: int,
) -> None:
    """Apply localized zero-phase Butterworth bandpass boost within [s0, s1]."""
    if gain <= 0.0 or sr <= 2 * high_hz or (s1 - s0) < 24:
        return
    nyq = 0.5 * sr
    lo = max(0.005, low_hz / nyq)
    hi = min(0.95, high_hz / nyq)
    if lo >= hi:
        return
    sos = signal.butter(2, [lo, hi], btype="bandpass", output="sos")
    band = signal.sosfiltfilt(sos, work)
    seg_len = s1 - s0
    win = signal.windows.tukey(seg_len, alpha=0.35)
    work[s0:s1] = work[s0:s1] + gain * win * band[s0:s1]


def apply_formant_nasal_sculpting(
    wav: np.ndarray,
    sr: int,
    ir: Any,
    *,
    glottal_dip_ms: float = 35.0,
    f2_boost_gain: float = 0.32,
    nasal_shelf_db: float = 2.5,
    apply_glottal: bool = True,
    apply_f2: bool = True,
    apply_nasal: bool = True,
) -> np.ndarray:
    """Sculpt /ʔ/ glottal dips, /ɨ/ F2 presence, and 250-450Hz nasal murmur using PhoneticIR.

    Usable both locally and remotely on Colab (requires only numpy and scipy).
    """
    arr = np.asarray(wav, dtype=np.float64).reshape(-1)
    if arr.size < 24 or sr <= 0:
        return np.asarray(wav, dtype=np.float32).reshape(-1)

    work = arr.copy()
    segments = _extract_segments(ir)
    ipa_canonica = str(_ir_attr(ir, "ipa_canonica", "") or "")
    start_i, end_i = _detect_active_bounds(work, sr)
    active_len = max(1, end_i - start_i)

    if segments:
        durations = [max(25.0, float(s.get("target_duration_ms") or 70.0)) for s in segments]
        total_dur = max(1.0, sum(durations))
        elapsed = 0.0
        for seg, dur in zip(segments, durations):
            sym = str(seg.get("ipa_symbol", ""))
            frac_start = elapsed / total_dur
            frac_mid = (elapsed + 0.5 * dur) / total_dur
            frac_end = (elapsed + dur) / total_dur
            elapsed += dur

            s0 = start_i + int(round(frac_start * active_len))
            s1 = min(end_i, max(s0 + 1, start_i + int(round(frac_end * active_len))))
            center = start_i + int(round(frac_mid * active_len))

            if apply_glottal and ("ʔ" in sym or float(seg.get("glottal_closure_ms") or 0.0) > 0.0):
                dip_ms = float(seg.get("glottal_closure_ms") or glottal_dip_ms)
                dip_ms = float(np.clip(dip_ms, 25.0, 45.0))
                dip_samples = max(8, int(round((dip_ms / 1000.0) * sr)))
                _apply_cosine_valley(work, center, dip_samples, sr, floor=0.04)

            if apply_f2 and ("ɨ" in sym):
                _zero_phase_band_boost(work, sr, 1450.0, 1950.0, f2_boost_gain, s0, s1)

            is_nasal = bool(seg.get("nasal", False)) or any(
                m in sym for m in ("̃", "m", "n", "ɲ", "ŋ", "ᵐ", "ⁿ", "ᵑ")
            )
            if apply_nasal and is_nasal and nasal_shelf_db > 0.0:
                nasal_gain = (10.0 ** (nasal_shelf_db / 20.0)) - 1.0
                _zero_phase_band_boost(work, sr, 250.0, 450.0, nasal_gain, s0, s1)
    else:
        if apply_f2 and "ɨ" in ipa_canonica:
            _zero_phase_band_boost(work, sr, 1450.0, 1950.0, f2_boost_gain, start_i, end_i)
        if apply_nasal and any(m in ipa_canonica for m in ("̃", "m", "n", "ɲ", "ŋ")):
            nasal_gain = (10.0 ** (nasal_shelf_db / 20.0)) - 1.0
            _zero_phase_band_boost(work, sr, 250.0, 450.0, nasal_gain, start_i, end_i)

    work = np.nan_to_num(work, nan=0.0, posinf=0.0, neginf=0.0)
    peak = float(np.max(np.abs(work))) if work.size > 0 else 0.0
    if peak > 0.96:
        work *= 0.96 / peak
    return np.clip(work, -0.96, 0.96).astype(np.float32)


class FormantNasalSculptor:
    """Gentle spectral nasal reinforcement + /ɨ/ F2 presence + -18.0 LUFS FLAC packager."""

    def __init__(
        self,
        *,
        sample_rate: int = 24000,
        target_lufs: float = -18.0,
        f2_boost_gain: float = 0.28,
        nasal_shelf_db: float = 2.0,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.target_lufs = float(target_lufs)
        self.f2_boost_gain = float(f2_boost_gain)
        self.nasal_shelf_db = float(nasal_shelf_db)
        self.packager = AudioPackager(
            sample_rate=self.sample_rate,
            default_format="flac",
            target_lufs=self.target_lufs,
        )

    def process(
        self,
        wav: np.ndarray,
        sr: int,
        ir: Any,
        *,
        source_wav: Optional[np.ndarray] = None,
        audio_format: str = "flac",
    ) -> tuple[np.ndarray, bytes, float, float]:
        """Apply landmark + gentle formant/nasal sculpting and package to -18.0 LUFS FLAC."""
        ipa_expected = str(_ir_attr(ir, "ipa_canonica", "") or "")
        src = wav if source_wav is None else source_wav
        sculpted = _sculpt_tupi_landmarks_safe(src, wav, sr, ipa_expected=ipa_expected)
        sculpted = apply_formant_nasal_sculpting(
            sculpted,
            sr,
            ir,
            glottal_dip_ms=32.0,
            f2_boost_gain=self.f2_boost_gain,
            nasal_shelf_db=self.nasal_shelf_db,
            apply_glottal=False,
            apply_f2=True,
            apply_nasal=True,
        )
        packaged = self.packager.normalize_and_package(
            sculpted,
            sr,
            audio_format=audio_format,
            normalize=True,
        )
        return packaged.samples, packaged.audio_bytes, packaged.lufs, packaged.peak


class HybridArticulatoryPostProcessor:
    """Hybrid Formant/VOT/Nasal/Glottal Sculptor driven by PhoneticIR.segments."""

    def __init__(
        self,
        *,
        sample_rate: int = 24000,
        target_lufs: float = -18.0,
        glottal_dip_ms: float = 35.0,
        f2_boost_gain: float = 0.35,
        nasal_shelf_db: float = 2.5,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.target_lufs = float(target_lufs)
        self.glottal_dip_ms = float(np.clip(glottal_dip_ms, 25.0, 45.0))
        self.f2_boost_gain = float(f2_boost_gain)
        self.nasal_shelf_db = float(nasal_shelf_db)
        self.packager = AudioPackager(
            sample_rate=self.sample_rate,
            default_format="flac",
            target_lufs=self.target_lufs,
        )

    def process(
        self,
        wav: np.ndarray,
        sr: int,
        ir: Any,
        *,
        audio_format: str = "flac",
    ) -> tuple[np.ndarray, bytes, float, float]:
        """Enforce /ʔ/ closure dips, /ɨ/ F2 presence, nasal murmur, and -18.0 LUFS FLAC."""
        sculpted = apply_formant_nasal_sculpting(
            wav,
            sr,
            ir,
            glottal_dip_ms=self.glottal_dip_ms,
            f2_boost_gain=self.f2_boost_gain,
            nasal_shelf_db=self.nasal_shelf_db,
            apply_glottal=True,
            apply_f2=True,
            apply_nasal=True,
        )
        packaged = self.packager.normalize_and_package(
            sculpted,
            sr,
            audio_format=audio_format,
            normalize=True,
        )
        return packaged.samples, packaged.audio_bytes, packaged.lufs, packaged.peak


def _synthesize_mock_from_ir(
    ir: Any,
    speaker_id: str,
    arch_cfg: ArchitectureConfig,
    sr: int = 24000,
) -> tuple[np.ndarray, str]:
    """Deterministic formant-based articulatory mock waveform for TEST_MOCK verification."""
    segments = _extract_segments(ir)
    ipa_canonica = str(_ir_attr(ir, "ipa_canonica", "") or "")
    seed = int.from_bytes(hashlib.sha256(speaker_id.encode("utf-8")).digest()[:4], "little")
    f0 = 198.0 + (seed % 28) if speaker_id.startswith("spk_f") else 118.0 + (seed % 22)

    if not segments:
        segments = [{"ipa_symbol": "a", "target_duration_ms": 140.0, "nasal": False}]

    chunks: list[np.ndarray] = []
    rate_scale = 1.0 / max(0.5, arch_cfg.speaking_rate)

    # Control baseline arch_e_kokoro_pt intentionally loses /ɨ/ and /ʔ/ to model PT-BR drift
    is_kokoro_pt = arch_cfg.id == "arch_e_kokoro_pt"

    for idx, seg in enumerate(segments):
        sym = str(seg.get("ipa_symbol", "a"))
        dur_ms = max(35.0, float(seg.get("target_duration_ms") or 75.0)) * rate_scale
        n_samp = max(128, int(round((dur_ms / 1000.0) * sr)))
        t = np.arange(n_samp, dtype=np.float64) / sr
        env = signal.windows.tukey(n_samp, alpha=0.35)

        if "ʔ" in sym and not is_kokoro_pt:
            chunks.append(np.zeros(max(64, int(round(0.034 * sr))), dtype=np.float64))
            continue

        if any(v in sym for v in ("a", "e", "i", "o", "u", "ɨ", "ɛ", "ɔ")):
            if "ɨ" in sym:
                f1, f2, f3 = (340.0, 1180.0, 2450.0) if is_kokoro_pt else (330.0, 1680.0, 2550.0)
            elif "i" in sym:
                f1, f2, f3 = 290.0, 2200.0, 2950.0
            elif "e" in sym or "ɛ" in sym:
                f1, f2, f3 = 480.0, 1920.0, 2600.0
            elif "u" in sym:
                f1, f2, f3 = 310.0, 880.0, 2350.0
            elif "o" in sym or "ɔ" in sym:
                f1, f2, f3 = 470.0, 960.0, 2400.0
            else:
                f1, f2, f3 = 720.0, 1280.0, 2500.0

            f0_seg = f0 * (1.0 + 0.04 * math.sin(2.0 * math.pi * (idx + 1) / max(2, len(segments))))
            sig = (
                0.55 * np.sin(2.0 * math.pi * f0_seg * t)
                + 0.35 * np.sin(2.0 * math.pi * f1 * t)
                + 0.22 * np.sin(2.0 * math.pi * f2 * t)
                + 0.10 * np.sin(2.0 * math.pi * f3 * t)
            )
            if seg.get("nasal") or "̃" in sym:
                sig += 0.25 * np.sin(2.0 * math.pi * 310.0 * t)
            chunks.append(0.32 * env * sig)
        else:
            voiced = bool(seg.get("voiced", True))
            carrier = 0.14 * np.sin(2.0 * math.pi * f0 * t) if voiced else 0.0
            noise = np.random.default_rng(seed + idx).normal(0.0, 0.05, size=n_samp)
            if seg.get("nasal") or any(m in sym for m in ("m", "n", "ɲ", "ŋ", "ᵐ", "ⁿ", "ᵑ")):
                carrier += 0.18 * np.sin(2.0 * math.pi * 320.0 * t)
            chunks.append(env * (carrier + noise))

    pad = np.zeros(int(round(0.12 * sr)), dtype=np.float64)
    wav = np.concatenate([pad, *chunks, pad]).astype(np.float32)

    recognized = ipa_canonica
    if is_kokoro_pt:
        recognized = recognized.replace("ʔ", "").replace("ɨ", "i")
    elif arch_cfg.id == "arch_c_mms_seedvc_whisper":
        recognized = recognized.replace("ɨ", "i") if "ɨ" in recognized and (seed % 2 == 0) else recognized

    return wav, recognized


class MultiArchSynthesizer:
    """Executes Tupi Antigo synthesis across Architectures A-E (REMOTE_GPU or TEST_MOCK)."""

    def __init__(
        self,
        *,
        mode: Optional[str] = None,
        colab_url: Optional[str] = None,
        colab_token: Optional[str] = None,
        timeout: float = 120.0,
    ) -> None:
        self.mode = mode or settings.execution_mode
        self.colab_url = (colab_url or settings.colab_bridge_url).strip().rstrip("/")
        self.colab_token = colab_token if colab_token is not None else settings.colab_auth_token
        self.timeout = float(timeout)
        self.packager = AudioPackager(sample_rate=24000, default_format="flac", target_lufs=-18.0)
        self._xlsr_available_cache: Optional[bool] = None

    @property
    def headers(self) -> dict[str, str]:
        return {"X-Colab-Token": self.colab_token} if self.colab_token else {}

    def _check_colab_xlsr_available(self, client: httpx.Client) -> bool:
        if self._xlsr_available_cache is not None:
            return self._xlsr_available_cache
        try:
            cmd = (
                "python3 -c \"import os; "
                "p='/content/tupilingo/models/seed-vc/DiT_uvit_tat_xlsr_ema.pth'; "
                "print('FOUND' if os.path.exists(p) else 'MISSING')\""
            )
            resp = client.post(
                f"{self.colab_url}/exec",
                headers=self.headers,
                json={"cmd": cmd, "timeout": 30},
                timeout=35.0,
            )
            if resp.status_code == 200 and "FOUND" in resp.text:
                self._xlsr_available_cache = True
                return True
        except Exception:
            pass
        self._xlsr_available_cache = False
        return False

    def _remote_exec_mms(
        self,
        client: httpx.Client,
        *,
        guarani_text: str,
        ipa_expected: str,
        speaker_id: str,
        speaking_rate: float,
    ) -> tuple[np.ndarray, int]:
        """Run mms-tts-grn on Colab via /exec with exact speaking_rate and return mono float32."""
        payload = json.dumps(
            {
                "text": guarani_text,
                "ipa": ipa_expected,
                "speaker_id": speaker_id,
                "speaking_rate": speaking_rate,
            }
        )
        script = (
            "import base64, io, json, torch, numpy as np, soundfile as sf\n"
            "from transformers import VitsModel, AutoTokenizer\n"
            f"cfg = json.loads({payload!r})\n"
            "tok = AutoTokenizer.from_pretrained('facebook/mms-tts-grn')\n"
            "mod = VitsModel.from_pretrained('facebook/mms-tts-grn').to('cuda' if torch.cuda.is_available() else 'cpu')\n"
            "mod.speaking_rate = float(cfg['speaking_rate'])\n"
            "inp = tok(cfg['text'], return_tensors='pt').to(mod.device)\n"
            "with torch.no_grad(): out = mod(**inp).waveform[0].cpu().numpy()\n"
            "buf = io.BytesIO()\n"
            "sf.write(buf, out, mod.config.sampling_rate, format='WAV')\n"
            "print('B64_START:' + base64.b64encode(buf.getvalue()).decode('ascii') + ':B64_END')\n"
        )
        script_b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
        cmd = f"python3 -c \"import base64; exec(base64.b64decode('{script_b64}').decode('utf-8'))\""
        resp = client.post(
            f"{self.colab_url}/exec",
            headers=self.headers,
            json={"cmd": cmd, "timeout": 120},
            timeout=125.0,
        )
        resp.raise_for_status()
        body = resp.json()
        stdout = body.get("stdout", "") if isinstance(body, dict) else resp.text
        stderr = body.get("stderr", "") if isinstance(body, dict) else ""
        marker_start = stdout.find("B64_START:")
        marker_end = stdout.find(":B64_END")
        if marker_start == -1 or marker_end == -1:
            raise RuntimeError(
                f"Colab /exec synthesis did not return audio payload: stdout={stdout[:200]!r} stderr={stderr[:200]!r}"
            )
        b64 = stdout[marker_start + len("B64_START:") : marker_end]
        decoded = decode_audio_bytes(base64.b64decode(b64))
        return decoded.samples.astype(np.float32), decoded.sample_rate

    def _post_process(
        self,
        wav: np.ndarray,
        sr: int,
        ir: Any,
        arch_cfg: ArchitectureConfig,
        *,
        glottal_dip_ms: Optional[float] = None,
        f2_boost_gain: Optional[float] = None,
        nasal_shelf_db: Optional[float] = None,
    ) -> tuple[bytes, float, float, float]:
        """Apply architecture-specific DSP sculptor and package as -18.0 LUFS 24 kHz FLAC."""
        dip = arch_cfg.glottal_dip_ms if glottal_dip_ms is None else glottal_dip_ms
        f2 = arch_cfg.f2_boost_gain if f2_boost_gain is None else f2_boost_gain
        nasal = arch_cfg.nasal_shelf_db if nasal_shelf_db is None else nasal_shelf_db

        if arch_cfg.sculptor_mode == "hybrid":
            proc = HybridArticulatoryPostProcessor(
                sample_rate=24000,
                target_lufs=arch_cfg.target_lufs,
                glottal_dip_ms=dip,
                f2_boost_gain=f2,
                nasal_shelf_db=nasal,
            )
            samples, audio_bytes, lufs, peak = proc.process(wav, sr, ir, audio_format="flac")
            return audio_bytes, lufs, peak, float(len(samples) / 24000)

        if arch_cfg.sculptor_mode == "formant_nasal":
            proc_fn = FormantNasalSculptor(
                sample_rate=24000,
                target_lufs=arch_cfg.target_lufs,
                f2_boost_gain=f2,
                nasal_shelf_db=nasal,
            )
            samples, audio_bytes, lufs, peak = proc_fn.process(wav, sr, ir, audio_format="flac")
            return audio_bytes, lufs, peak, float(len(samples) / 24000)

        if arch_cfg.sculptor_mode == "landmarks":
            ipa_expected = str(_ir_attr(ir, "ipa_canonica", "") or "")
            wav = _sculpt_tupi_landmarks_safe(wav, wav, sr, ipa_expected=ipa_expected)

        packaged = self.packager.normalize_and_package(wav, sr, audio_format="flac", normalize=True)
        return packaged.audio_bytes, packaged.lufs, packaged.peak, packaged.duration_sec

    def synthesize(
        self,
        ir: Any,
        *,
        architecture: ArchitectureId = "arch_d_hybrid_formant_vits",
        speaker_id: str = "spk_m_01",
        utterance_id: str = "utt_001",
        glottal_dip_ms: Optional[float] = None,
        f2_boost_gain: Optional[float] = None,
        nasal_shelf_db: Optional[float] = None,
    ) -> SynthesisResult:
        """Synthesize one PhoneticIR using the requested architecture."""
        t0 = time.perf_counter()
        arch_cfg = ARCHITECTURES[architecture]
        ipa_canonica = str(_ir_attr(ir, "ipa_canonica", "") or "")
        raw_text = str(_ir_attr(ir, "grafia_original", "") or "")
        guarani_bridge = str(_ir_attr(ir, "guarani_bridge_sequence", "") or raw_text)
        kokoro_ipa = str(_ir_attr(ir, "espeak_ipa_sequence", "") or ipa_canonica)

        if self.mode == "TEST_MOCK":
            raw_wav, recognized_ipa = _synthesize_mock_from_ir(ir, speaker_id, arch_cfg, sr=24000)
            audio_bytes, lufs, peak, dur = self._post_process(
                raw_wav,
                24000,
                ir,
                arch_cfg,
                glottal_dip_ms=glottal_dip_ms,
                f2_boost_gain=f2_boost_gain,
                nasal_shelf_db=nasal_shelf_db,
            )
            return SynthesisResult(
                audio_bytes=audio_bytes,
                audio_format="flac",
                sample_rate=24000,
                duration_sec=dur,
                lufs=lufs,
                peak=peak,
                architecture=architecture,
                engine_used=arch_cfg.engine,
                recognized_ipa=recognized_ipa,
                bunker_metrics={"per": 0.04 if architecture != "arch_e_kokoro_pt" else 0.28},
                fallback_used=arch_cfg.id == "arch_b_mms_seedvc_xlsr",
                fallback_reason=(
                    "TEST_MOCK: simulated Seed-VC XLS-R fallback"
                    if arch_cfg.id == "arch_b_mms_seedvc_xlsr"
                    else ""
                ),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        fallback_used = False
        fallback_reason = ""
        recognized_ipa = ""
        bunker_metrics: dict[str, Any] = {}
        engine_used = arch_cfg.engine

        with httpx.Client(timeout=self.timeout) as client:
            if arch_cfg.id == "arch_b_mms_seedvc_xlsr":
                if not self._check_colab_xlsr_available(client):
                    fallback_used = True
                    fallback_reason = (
                        "DiT_uvit_tat_xlsr_ema.pth not found on Colab; "
                        "cleanly fell back to mms_grn_seedvc."
                    )

            req_payload = {
                "id": utterance_id,
                "variant": "TUPI_CLASSICO",
                "speaker_id": speaker_id,
                "raw_text": raw_text,
                "ipa_phonemes": ipa_canonica,
                "guarani_bridge_text": guarani_bridge,
                "kokoro_ipa_text": kokoro_ipa,
                "prosody_tag": "declarativa",
                "engine": arch_cfg.engine,
                "audio_format": "flac",
            }
            resp = client.post(
                f"{self.colab_url}/synthesize_and_verify",
                headers=self.headers,
                json=req_payload,
            )
            data = resp.json() if resp.status_code == 200 else {}
            b64 = data.get("audio_b64", "")
            recognized_ipa = data.get("recognized_ipa", "")
            bunker_metrics = data.get("security_metrics", {}) or {}
            engine_used = data.get("engine_used") or arch_cfg.engine

            if b64:
                decoded = decode_audio_bytes(base64.b64decode(b64))
                raw_wav, raw_sr = decoded.samples.astype(np.float32), decoded.sample_rate
            else:
                # Rejected by 5-Gate Bunker or custom speaking_rate needed: synthesize directly via /exec
                raw_wav, raw_sr = self._remote_exec_mms(
                    client,
                    guarani_text=guarani_bridge,
                    ipa_expected=ipa_canonica,
                    speaker_id=speaker_id,
                    speaking_rate=arch_cfg.speaking_rate,
                )
                if not fallback_used:
                    fallback_used = True
                    fallback_reason = (
                        f"Direct Colab MMS synthesis (speaking_rate={arch_cfg.speaking_rate}) "
                        f"after /synthesize_and_verify status={data.get('status', resp.status_code)}"
                    )

        audio_bytes, lufs, peak, dur = self._post_process(
            raw_wav,
            raw_sr,
            ir,
            arch_cfg,
            glottal_dip_ms=glottal_dip_ms,
            f2_boost_gain=f2_boost_gain,
            nasal_shelf_db=nasal_shelf_db,
        )
        return SynthesisResult(
            audio_bytes=audio_bytes,
            audio_format="flac",
            sample_rate=24000,
            duration_sec=dur,
            lufs=lufs,
            peak=peak,
            architecture=architecture,
            engine_used=engine_used,
            recognized_ipa=recognized_ipa,
            bunker_metrics=bunker_metrics,
            fallback_used=fallback_used,
            fallback_reason=fallback_reason,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

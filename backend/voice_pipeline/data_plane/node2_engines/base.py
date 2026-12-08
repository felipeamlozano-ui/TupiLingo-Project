"""Shared types, weight resolution, and DSP helpers for Node 2 GPU neural TTS engines."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from math import gcd
from pathlib import Path
from typing import Any, Optional

import numpy as np
from scipy import signal

from voice_pipeline.config import settings


@dataclass(frozen=True)
class EngineSynthesisResult:
    """Output waveform and telemetry produced by a Node 2 neural TTS engine."""

    audio: np.ndarray
    sample_rate: int
    engine_used: str
    voice_id: str
    latency_ms: float
    metadata: dict[str, Any] = field(default_factory=dict)


def resolve_device(preferred: Optional[str] = None) -> str:
    """Return CUDA device string when available on Node 2, otherwise CPU."""
    if preferred:
        return preferred
    try:
        import torch

        if torch.cuda.is_available():
            return "cuda:0"
    except Exception:
        pass
    return "cpu"


def resolve_weights_subdir(subdir: str, explicit_dir: Optional[Path] = None) -> Optional[Path]:
    """Locate pre-downloaded Node 2 local weights directory if available on disk."""
    candidates: list[Path] = []
    if explicit_dir is not None:
        exp = Path(explicit_dir)
        candidates.append(exp / subdir)
        candidates.append(exp)
    env_root = os.environ.get("TUPI_NODE2_WEIGHTS_DIR", "").strip()
    if env_root:
        candidates.append(Path(env_root) / subdir)
    repo_root = Path(__file__).resolve().parents[4]
    candidates.extend(
        [
            Path("/content/tupilingo/models") / subdir,
            Path("/content/tupilingo/weights") / subdir,
            repo_root / "weights" / subdir,
            Path(r"C:\TupiLingoNode2\weights") / subdir,
            Path("/app/weights") / subdir,
            Path.home() / "tupilingo_weights" / subdir,
        ]
    )
    for cand in candidates:
        if cand.exists() and cand.is_dir():
            return cand
    return None


def load_speaker_manifest(reference_speakers_dir: Optional[Path] = None) -> dict[str, dict[str, Any]]:
    """Load `speakers_manifest.json` keyed by `speaker_id` for voice pairing and VC targets."""
    search_dirs: list[Path] = []
    if reference_speakers_dir is not None:
        search_dirs.append(Path(reference_speakers_dir))
    search_dirs.extend(
        [
            Path("/content/tupilingo/voice_pipeline/reference_speakers"),
            Path(settings.reference_speakers_dir),
            Path(r"C:\TupiLingoNode2\reference_speakers"),
        ]
    )
    for spk_dir in search_dirs:
        manifest_path = spk_dir / "speakers_manifest.json"
        if not manifest_path.exists():
            continue
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        entries = payload.get("speakers", payload) if isinstance(payload, dict) else payload
        if isinstance(entries, list):
            result: dict[str, dict[str, Any]] = {}
            for entry in entries:
                if isinstance(entry, dict) and entry.get("speaker_id"):
                    sid = str(entry["speaker_id"]).strip()
                    result[sid] = {**entry, "_dir": str(spk_dir)}
            if result:
                return result
        if isinstance(entries, dict):
            return {
                str(k): {**v, "_dir": str(spk_dir)}
                for k, v in entries.items()
                if isinstance(v, dict)
            }
    return {}


def resample_mono_float32(audio: np.ndarray, orig_sr: int, target_sr: int) -> np.ndarray:
    """Resample 1-D mono waveform cleanly using polyphase filtering."""
    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
    if arr.size == 0 or int(orig_sr) == int(target_sr):
        return arr
    common = gcd(int(target_sr), int(orig_sr))
    up = int(target_sr) // common
    down = int(orig_sr) // common
    return signal.resample_poly(arr.astype(np.float64), up, down).astype(np.float32)


def clean_studio_waveform(
    audio: np.ndarray,
    sample_rate: int,
    *,
    pad_ms: int = 120,
    target_rms: float = 0.13,
    peak_limit: float = 0.90,
) -> np.ndarray:
    """Remove DC offset, normalize RMS safely below clipping, and apply clean edge pads."""
    arr = np.asarray(audio, dtype=np.float64).reshape(-1)
    if arr.size == 0:
        return np.zeros(int(sample_rate * 0.25), dtype=np.float32)
    arr = arr - float(np.mean(arr))
    peak = float(np.max(np.abs(arr)))
    if peak > 1e-6:
        mask = np.abs(arr) > (peak * 0.015)
        if np.any(mask):
            idx = np.flatnonzero(mask)
            pre = max(0, int(idx[0]) - int(0.03 * sample_rate))
            post = min(arr.size, int(idx[-1]) + int(0.04 * sample_rate))
            arr = arr[pre:post]
        fade = min(arr.size // 4, int(0.010 * sample_rate))
        if fade > 1:
            arr[:fade] *= np.linspace(0.0, 1.0, fade)
            arr[-fade:] *= np.linspace(1.0, 0.0, fade)
        rms = float(np.sqrt(np.mean(arr**2))) + 1e-8
        gain = min(target_rms / rms, peak_limit / float(np.max(np.abs(arr))))
        arr = arr * gain
    pad_samples = max(0, int(round(sample_rate * (pad_ms / 1000.0))))
    if pad_samples > 0:
        pad = np.zeros(pad_samples, dtype=np.float64)
        arr = np.concatenate([pad, arr, pad])
    return np.clip(arr, -0.99, 0.99).astype(np.float32)


_NASAL_VOWEL_MARKERS = ("ã", "ẽ", "ĩ", "õ", "ũ", "ɨ̃", "\u0303")


def has_tupi_landmark_targets(ipa_expected: str = "") -> bool:
    """Return True when IPA contains Tupi glottal stop (/ʔ/), central vowel (/ɨ/), or nasal vowels."""
    if not ipa_expected:
        return False
    return (
        "ʔ" in ipa_expected
        or "ɨ" in ipa_expected
        or any(marker in ipa_expected for marker in _NASAL_VOWEL_MARKERS)
    )


def sculpt_tupi_landmarks(
    source_audio: np.ndarray,
    converted_audio: np.ndarray,
    sample_rate: int,
    ipa_expected: str = "",
) -> np.ndarray:
    """Preserve Tupi glottal stops (/ʔ/), central vowel (/ɨ/), and nasal vowel cues tuned to Navarro."""
    out = np.asarray(converted_audio, dtype=np.float32).reshape(-1)
    if out.size == 0 or not has_tupi_landmark_targets(ipa_expected):
        return out

    sr = int(sample_rate)
    work = out.astype(np.float64, copy=True)

    if "ʔ" in ipa_expected and sr > 0:
        src = np.asarray(source_audio, dtype=np.float64).reshape(-1)
        if src.size > 1:
            if src.size != work.size:
                src_aligned = np.interp(
                    np.linspace(0.0, float(src.size - 1), work.size),
                    np.arange(src.size, dtype=np.float64),
                    src,
                )
            else:
                src_aligned = src

            win = max(1, int(round(0.010 * sr)))
            hop = max(1, int(round(0.0025 * sr)))
            if src_aligned.size >= win:
                n_frames = 1 + (src_aligned.size - win) // hop
                rms = np.empty(n_frames, dtype=np.float64)
                for i in range(n_frames):
                    start = i * hop
                    frame = src_aligned[start : start + win]
                    rms[i] = float(np.sqrt(np.mean(frame * frame)))

                max_rms = float(np.max(rms)) if n_frames > 0 else 0.0
                active_thresh = max(1e-4, 0.05 * max_rms)
                active_frames = np.flatnonzero(rms >= active_thresh)
                if active_frames.size > 0:
                    active_median_rms = float(np.median(rms[active_frames]))
                    valley_thresh = 0.10 * active_median_rms
                    first_active = int(active_frames[0])
                    last_active = int(active_frames[-1])

                    min_frames = max(1, int(round(0.020 / 0.0025)))
                    max_frames = max(min_frames, int(round(0.095 / 0.0025)))
                    ramp_samples = max(1, int(round(0.004 * sr)))
                    floor = 0.28
                    mask = np.ones(work.size, dtype=np.float64)

                    valleys: list[tuple[float, int, int]] = []
                    i = first_active + 1
                    while i < last_active:
                        if rms[i] < valley_thresh:
                            j = i
                            while j < last_active and rms[j] < valley_thresh:
                                j += 1
                            run_len = j - i
                            if min_frames <= run_len <= max_frames:
                                s_start = max(0, i * hop)
                                s_end = min(work.size, j * hop + win // 2)
                                if (s_end - s_start) > 2:
                                    min_val_rms = float(np.min(rms[i:j]))
                                    valleys.append((min_val_rms, s_start, s_end))
                            i = j
                        else:
                            i += 1

                    max_glottals = max(0, ipa_expected.count("ʔ"))
                    valleys.sort(key=lambda v: v[0])
                    for _, s_start, s_end in valleys[:max_glottals]:
                        seg_len = s_end - s_start
                        r = min(ramp_samples, seg_len // 2)
                        seg_mask = np.full(seg_len, floor, dtype=np.float64)
                        if r > 0:
                            down = floor + (1.0 - floor) * 0.5 * (
                                1.0 + np.cos(np.linspace(0.0, np.pi, r, dtype=np.float64))
                            )
                            up = floor + (1.0 - floor) * 0.5 * (
                                1.0 - np.cos(np.linspace(0.0, np.pi, r, dtype=np.float64))
                            )
                            seg_mask[:r] = down
                            seg_mask[-r:] = up
                        mask[s_start:s_end] = np.minimum(mask[s_start:s_end], seg_mask)

                    work *= mask

    if "ɨ" in ipa_expected and sr > 4000 and work.size > 15:
        nyq = 0.5 * sr
        low = 1450.0 / nyq
        high = min(0.95, 1950.0 / nyq)
        if 0.0 < low < high < 1.0:
            sos = signal.butter(2, [low, high], btype="bandpass", output="sos")
            band_signal = signal.sosfiltfilt(sos, work)
            work = work + 0.25 * band_signal

    if any(marker in ipa_expected for marker in _NASAL_VOWEL_MARKERS) and sr > 4000 and work.size > 15:
        nyq = 0.5 * sr
        nasal_low = 260.0 / nyq
        nasal_high = min(0.95, 440.0 / nyq)
        if 0.0 < nasal_low < nasal_high < 1.0:
            sos_nasal = signal.butter(2, [nasal_low, nasal_high], btype="bandpass", output="sos")
            nasal_band = signal.sosfiltfilt(sos_nasal, work)
            work = work + 0.18 * nasal_band

    work = np.nan_to_num(work, nan=0.0, posinf=0.0, neginf=0.0)
    peak = float(np.max(np.abs(work))) if work.size > 0 else 0.0
    if peak > 0.96:
        work *= 0.96 / peak
    return np.clip(work, -0.96, 0.96).astype(np.float32)

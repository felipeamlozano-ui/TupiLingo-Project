"""Unified acoustic feature extraction for Tupi Antigo phonetic analysis.

Extracts:
- Temporal & prosodic metrics (duration, pauses, speech rate, F0 contour, HNR, centroid, energy)
- Strictly vocalic-only formants (F1/F2/F3) and multi-cue nasalization index
- Phonetic cues: voicing, occlusion/burst, frication, transitions, and glottal stop /ʔ/ evidence
  with explicit confidence (never claims certain glottal stop when evidence is weak).
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Literal, Optional, Union
import wave

import numpy as np
from pydantic import BaseModel, Field

from voice_pipeline.phonetic_engine.acoustic.formants import (
    FormantAnalysisResult,
    NasalizationResult,
    compute_multi_cue_nasalization,
    extract_vocalic_formants,
)
from voice_pipeline.phonetic_engine.acoustic.prosody import (
    ProsodyTemporalResult,
    analyze_prosody_and_temporal,
)

try:
    import soundfile as sf  # type: ignore[import-not-found]
    _HAS_SOUNDFILE = True
except ImportError:
    sf = None
    _HAS_SOUNDFILE = False


class GlottalStopEvidence(BaseModel):
    """Acoustic evidence for glottal stop /ʔ/ with calibrated confidence."""

    detected: bool = False
    evidence_level: Literal["strong", "moderate", "weak", "absent"] = "absent"
    confidence: float = 0.0
    energy_dip_depth: float = 0.0
    closure_duration_ms: float = 0.0
    f0_irregularity: float = 0.0
    recovery_transient: float = 0.0
    timestamp_sec: Optional[float] = None
    notes: str = ""


class PhoneticCuesResult(BaseModel):
    """Phonetic-acoustic cues extracted from the waveform."""

    voicing_ratio: float = 0.0
    occlusion_events: list[dict[str, float]] = Field(default_factory=list)
    frication_ratio: float = 0.0
    frication_peak_hz: float = 0.0
    nasality: NasalizationResult = Field(default_factory=NasalizationResult)
    transition_flux_peaks_sec: list[float] = Field(default_factory=list)
    glottal_stop: GlottalStopEvidence = Field(default_factory=GlottalStopEvidence)


class AcousticFeatureBundle(BaseModel):
    """Complete acoustic feature profile for one utterance or segment."""

    sample_rate: int
    extractor_backend: str
    prosody: ProsodyTemporalResult
    formants: FormantAnalysisResult
    cues: PhoneticCuesResult


def load_audio_mono(
    audio_input: Union[str, Path, bytes, np.ndarray],
    sr: Optional[int] = None,
) -> tuple[np.ndarray, int]:
    """Load audio from path, bytes, or numpy array into float32 mono [-1, 1]."""
    if isinstance(audio_input, np.ndarray):
        if sr is None or sr <= 0:
            raise ValueError("sample_rate `sr` must be provided when passing a numpy array.")
        arr = np.asarray(audio_input, dtype=np.float32)
        if arr.ndim > 1:
            arr = np.mean(arr, axis=1).astype(np.float32)
        return (arr, int(sr))

    raw_bytes: bytes
    if isinstance(audio_input, (str, Path)):
        raw_bytes = Path(audio_input).read_bytes()
    else:
        raw_bytes = audio_input

    if _HAS_SOUNDFILE and sf is not None:
        try:
            data, file_sr = sf.read(io.BytesIO(raw_bytes), dtype="float32", always_2d=False)
            arr = np.asarray(data, dtype=np.float32)
            if arr.ndim > 1:
                arr = np.mean(arr, axis=1).astype(np.float32)
            return (arr, int(file_sr))
        except Exception:
            pass

    with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        file_sr = wf.getframerate()
        n_frames = wf.getnframes()
        pcm = wf.readframes(n_frames)

    if sampwidth == 2:
        arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    elif sampwidth == 4:
        arr = np.frombuffer(pcm, dtype=np.int32).astype(np.float32) / 2147483648.0
    elif sampwidth == 1:
        arr = (np.frombuffer(pcm, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth} bytes")

    if n_channels > 1:
        arr = arr.reshape(-1, n_channels).mean(axis=1).astype(np.float32)
    return (arr, int(file_sr))


def _detect_occlusions_and_bursts(
    norm: np.ndarray,
    sr: int,
    hop_ms: float = 5.0,
) -> list[dict[str, float]]:
    """Detect stop-like low-energy occlusions followed by broadband release bursts."""
    hop_len = max(16, int(sr * hop_ms / 1000.0))
    win_len = max(32, hop_len * 2)
    if len(norm) < win_len * 4:
        return []

    rms_env: list[float] = []
    hf_env: list[float] = []
    for start in range(0, len(norm) - win_len + 1, hop_len):
        seg = norm[start : start + win_len]
        rms_env.append(float(np.sqrt(np.mean(seg * seg))))
        spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2
        freqs = np.fft.rfftfreq(len(seg), d=1.0 / sr)
        hf_env.append(float(np.sum(spec[freqs >= 1500.0])))

    rms_arr = np.asarray(rms_env, dtype=np.float32)
    hf_arr = np.asarray(hf_env, dtype=np.float32)
    med_rms = float(np.median(rms_arr[rms_arr > 0.01])) if np.any(rms_arr > 0.01) else 0.1
    occ_thresh = max(0.012, med_rms * 0.22)

    events: list[dict[str, float]] = []
    in_occ = False
    occ_start = 0
    for i, val in enumerate(rms_arr):
        if val < occ_thresh and not in_occ:
            in_occ = True
            occ_start = i
        elif val >= occ_thresh and in_occ:
            in_occ = False
            dur_ms = (i - occ_start) * hop_ms
            if 18.0 <= dur_ms <= 180.0 and occ_start > 1 and i + 2 < len(rms_arr):
                burst_hf = float(np.max(hf_arr[i : min(len(hf_arr), i + 4)]))
                pre_hf = float(np.mean(hf_arr[occ_start:i])) + 1e-12
                burst_ratio = burst_hf / pre_hf
                if burst_ratio > 3.5:
                    events.append(
                        {
                            "start_sec": round(occ_start * hop_ms / 1000.0, 4),
                            "end_sec": round(i * hop_ms / 1000.0, 4),
                            "duration_ms": round(dur_ms, 1),
                            "burst_strength": round(min(1.0, float(np.log10(burst_ratio) / 2.5)), 3),
                        }
                    )
    return events


def _detect_frication(
    norm: np.ndarray,
    sr: int,
    frame_ms: float = 20.0,
    hop_ms: float = 10.0,
) -> tuple[float, float]:
    """Measure fraction of active frames with frication and peak frication frequency."""
    frame_len = max(64, int(sr * frame_ms / 1000.0))
    hop_len = max(32, int(sr * hop_ms / 1000.0))
    if len(norm) < frame_len:
        return (0.0, 0.0)

    active_count = 0
    fric_count = 0
    fric_peaks: list[float] = []

    for start in range(0, len(norm) - frame_len + 1, hop_len):
        seg = norm[start : start + frame_len]
        rms = float(np.sqrt(np.mean(seg * seg)))
        if rms < 0.015:
            continue
        active_count += 1
        zcr = float(np.mean(np.abs(np.diff(np.signbit(seg)))))
        win = seg * np.hanning(len(seg))
        mag = np.abs(np.fft.rfft(win))
        freqs = np.fft.rfftfreq(len(seg), d=1.0 / sr)
        low_e = float(np.sum((mag[freqs < 1800.0]) ** 2))
        high_e = float(np.sum((mag[freqs >= 2400.0]) ** 2))
        if zcr >= 0.22 and high_e > low_e * 0.8:
            fric_count += 1
            hf_mask = freqs >= 2000.0
            if np.any(hf_mask):
                hf_freqs = freqs[hf_mask]
                hf_mag = mag[hf_mask]
                fric_peaks.append(float(hf_freqs[int(np.argmax(hf_mag))]))

    ratio = fric_count / max(active_count, 1)
    peak_hz = float(np.median(fric_peaks)) if fric_peaks else 0.0
    return (round(ratio, 4), round(peak_hz, 1))


def _detect_transition_flux_peaks(
    norm: np.ndarray,
    sr: int,
    frame_ms: float = 20.0,
    hop_ms: float = 10.0,
) -> list[float]:
    """Detect spectral flux peaks corresponding to phoneme transitions."""
    frame_len = max(64, int(sr * frame_ms / 1000.0))
    hop_len = max(32, int(sr * hop_ms / 1000.0))
    if len(norm) < frame_len + hop_len:
        return []

    prev_mag: Optional[np.ndarray] = None
    flux_vals: list[float] = []
    times: list[float] = []

    for start in range(0, len(norm) - frame_len + 1, hop_len):
        seg = norm[start : start + frame_len]
        win = seg * np.hanning(len(seg))
        mag = np.abs(np.fft.rfft(win))
        norm_mag = mag / (float(np.sum(mag)) + 1e-9)
        if prev_mag is not None:
            diff = np.maximum(0.0, norm_mag - prev_mag)
            flux_vals.append(float(np.sum(diff)))
            times.append(round((start + frame_len * 0.5) / float(sr), 4))
        prev_mag = norm_mag

    if len(flux_vals) < 3:
        return []

    flux_arr = np.asarray(flux_vals, dtype=np.float32)
    thresh = float(np.mean(flux_arr) + 1.0 * np.std(flux_arr))
    peaks: list[float] = []
    for i in range(1, len(flux_arr) - 1):
        if flux_arr[i] > thresh and flux_arr[i] >= flux_arr[i - 1] and flux_arr[i] >= flux_arr[i + 1]:
            if not peaks or (times[i] - peaks[-1]) >= 0.025:
                peaks.append(times[i])
    return peaks


def evaluate_glottal_stop_evidence(
    norm: np.ndarray,
    sr: int,
    f0_contour_hz: list[float],
    expected_glottal: Optional[bool] = None,
) -> GlottalStopEvidence:
    """Evaluate acoustic evidence for glottal stop /ʔ/ with calibrated confidence.

    Never claims a certain glottal stop when evidence is weak:
    `detected` is True ONLY when `confidence >= 0.60`.
    """
    hop_ms = 5.0
    hop_len = max(16, int(sr * hop_ms / 1000.0))
    win_len = max(32, hop_len * 2)
    if len(norm) < win_len * 6:
        return GlottalStopEvidence(notes="Signal too short for glottal stop evaluation.")

    rms_env = np.asarray(
        [float(np.sqrt(np.mean(norm[i : i + win_len] ** 2))) for i in range(0, len(norm) - win_len + 1, hop_len)],
        dtype=np.float32,
    )
    active = np.where(rms_env >= 0.05)[0]
    if len(active) < 4:
        return GlottalStopEvidence(notes="Insufficient active speech frames.")

    first_act, last_act = int(active[0]), int(active[-1])
    speech_rms = rms_env[first_act : last_act + 1]

    # Case 1: Intervocalic / medial glottal dip
    best_dip_depth = 0.0
    best_closure_ms = 0.0
    best_recovery = 0.0
    best_time_sec: Optional[float] = None

    # Scan for local valley surrounded by vocalic energy
    for i in range(2, len(speech_rms) - 2):
        left_peak = float(np.max(speech_rms[max(0, i - 8) : i]))
        right_peak = float(np.max(speech_rms[i + 1 : min(len(speech_rms), i + 9)]))
        if left_peak < 0.08 or right_peak < 0.08:
            continue
        valley = float(speech_rms[i])
        flank_min = min(left_peak, right_peak)
        dip_depth = max(0.0, (flank_min - valley) / max(flank_min, 1e-6))
        if dip_depth > best_dip_depth:
            best_dip_depth = dip_depth
            # Measure closure width (< 30% of flank_min)
            thresh = flank_min * 0.30
            l_idx, r_idx = i, i
            while l_idx > 0 and speech_rms[l_idx - 1] < thresh:
                l_idx -= 1
            while r_idx < len(speech_rms) - 1 and speech_rms[r_idx + 1] < thresh:
                r_idx += 1
            best_closure_ms = (r_idx - l_idx + 1) * hop_ms
            # Recovery slope after valley
            post_slice = speech_rms[i : min(len(speech_rms), i + 5)]
            best_recovery = float(np.max(post_slice) - valley) / max(flank_min, 1e-6)
            best_time_sec = round((first_act + i) * hop_ms / 1000.0, 4)

    # Case 2: Word-initial glottal onset (sharp rise from silence < 15 ms with transient)
    onset_sharpness = 0.0
    if first_act + 5 < len(rms_env):
        rise = float(rms_env[first_act + 2] - rms_env[max(0, first_act - 2)])
        onset_sharpness = float(np.clip(rise / max(float(np.max(speech_rms)), 1e-6), 0.0, 1.0))

    # F0 irregularity / creakiness cue
    voiced = [f for f in f0_contour_hz if f > 0.0]
    f0_irreg = 0.0
    if len(voiced) >= 4:
        diffs = np.abs(np.diff(voiced))
        f0_irreg = float(np.clip(np.percentile(diffs, 85) / 45.0, 0.0, 1.0))

    # Combine cues
    closure_score = 1.0 if 12.0 <= best_closure_ms <= 95.0 else (0.45 if 5.0 <= best_closure_ms <= 140.0 else 0.0)
    medial_conf = 0.45 * best_dip_depth + 0.25 * closure_score + 0.15 * best_recovery + 0.15 * f0_irreg
    initial_conf = 0.55 * onset_sharpness + 0.25 * f0_irreg if best_dip_depth < 0.35 else 0.0

    confidence = float(np.clip(max(medial_conf, initial_conf), 0.0, 1.0))

    if confidence >= 0.72:
        level: Literal["strong", "moderate", "weak", "absent"] = "strong"
        detected = True
    elif confidence >= 0.60:
        level = "moderate"
        detected = True
    elif confidence >= 0.30:
        level = "weak"
        detected = False
    else:
        level = "absent"
        detected = False

    note_parts = [f"evidence={level} (conf={confidence:.2f})"]
    if not detected and expected_glottal:
        note_parts.append("Expected /ʔ/ but acoustic evidence is weak/absent; not claiming certain detection.")

    return GlottalStopEvidence(
        detected=detected,
        evidence_level=level,
        confidence=round(confidence, 3),
        energy_dip_depth=round(best_dip_depth, 3),
        closure_duration_ms=round(best_closure_ms, 1),
        f0_irregularity=round(f0_irreg, 3),
        recovery_transient=round(best_recovery, 3),
        timestamp_sec=best_time_sec if best_dip_depth >= 0.35 else round(first_act * hop_ms / 1000.0, 4),
        notes="; ".join(note_parts),
    )


def extract_acoustic_features(
    audio_input: Union[str, Path, bytes, np.ndarray],
    sr: Optional[int] = None,
    syllable_count: Optional[int] = None,
    phoneme_count: Optional[int] = None,
    vocalic_intervals: Optional[list[tuple[float, float]]] = None,
    expected_glottal: Optional[bool] = None,
) -> AcousticFeatureBundle:
    """Run full acoustic feature extraction on an audio file, bytes, or numpy array."""
    samples, sample_rate = load_audio_mono(audio_input, sr=sr)
    peak = float(np.max(np.abs(samples))) if len(samples) > 0 else 0.0
    norm = samples / peak if peak > 1e-6 else samples

    prosody = analyze_prosody_and_temporal(
        samples,
        sample_rate,
        syllable_count=syllable_count,
        phoneme_count=phoneme_count,
    )
    formants = extract_vocalic_formants(
        samples,
        sample_rate,
        vocalic_intervals=vocalic_intervals,
    )
    nasality = compute_multi_cue_nasalization(
        samples,
        sample_rate,
        vocalic_intervals=vocalic_intervals,
    )

    occlusions = _detect_occlusions_and_bursts(norm, sample_rate) if peak > 1e-6 else []
    fric_ratio, fric_peak = _detect_frication(norm, sample_rate) if peak > 1e-6 else (0.0, 0.0)
    flux_peaks = _detect_transition_flux_peaks(norm, sample_rate) if peak > 1e-6 else []
    glottal = evaluate_glottal_stop_evidence(
        norm,
        sample_rate,
        prosody.f0_contour_hz,
        expected_glottal=expected_glottal,
    ) if peak > 1e-6 else GlottalStopEvidence()

    cues = PhoneticCuesResult(
        voicing_ratio=prosody.voiced_fraction,
        occlusion_events=occlusions,
        frication_ratio=fric_ratio,
        frication_peak_hz=fric_peak,
        nasality=nasality,
        transition_flux_peaks_sec=flux_peaks,
        glottal_stop=glottal,
    )

    return AcousticFeatureBundle(
        sample_rate=sample_rate,
        extractor_backend=formants.method,
        prosody=prosody,
        formants=formants,
        cues=cues,
    )

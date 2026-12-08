"""Hybrid acoustic VAD: short-term energy, ZCR, spectral flux, pause detection, and transient inspection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

import numpy as np
from scipy import signal


@dataclass
class FrameFeatures:
    times: np.ndarray
    rms: np.ndarray
    rms_db: np.ndarray
    zcr: np.ndarray
    spectral_flux: np.ndarray
    hop_sec: float
    frame_sec: float


@dataclass
class SpeechRegion:
    start_time: float
    end_time: float
    peak_db: float
    mean_db: float
    mean_zcr: float
    peak_flux: float
    onset_transient_strength: float
    offset_transient_strength: float


def extract_frame_features(
    samples: np.ndarray,
    sr: int,
    frame_ms: float = 20.0,
    hop_ms: float = 10.0,
) -> FrameFeatures:
    """Compute short-term RMS energy, ZCR, and STFT spectral flux."""
    mono = samples if samples.ndim == 1 else np.mean(samples, axis=1)
    mono = mono.astype(np.float32)

    frame_len = max(16, int(round(sr * frame_ms / 1000.0)))
    hop_len = max(8, int(round(sr * hop_ms / 1000.0)))

    if len(mono) < frame_len:
        mono = np.pad(mono, (0, frame_len - len(mono)))

    n_frames = 1 + (len(mono) - frame_len) // hop_len
    idx = np.arange(frame_len)[None, :] + np.arange(n_frames)[:, None] * hop_len
    frames = mono[idx]

    rms = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-12)
    rms_db = 20.0 * np.log10(np.maximum(rms, 1e-9))

    # Zero-crossing rate per frame
    signs = np.signbit(frames)
    zcr = np.mean(signs[:, 1:] != signs[:, :-1], axis=1).astype(np.float32)

    # STFT spectrogram & positive L2 spectral flux
    nfft = 1 << (frame_len - 1).bit_length()
    _, _, zxx = signal.stft(
        mono,
        fs=sr,
        window="hann",
        nperseg=frame_len,
        noverlap=frame_len - hop_len,
        nfft=nfft,
        boundary=None,
        padded=False,
    )
    mag = np.abs(zxx)
    if mag.shape[1] < n_frames:
        mag = np.pad(mag, ((0, 0), (0, n_frames - mag.shape[1])))
    elif mag.shape[1] > n_frames:
        mag = mag[:, :n_frames]

    # Normalize each frame's spectrum by median energy to keep flux comparable
    diff = np.diff(mag, axis=1, prepend=mag[:, :1])
    pos_diff = np.maximum(diff, 0.0)
    spectral_flux = np.sqrt(np.sum(pos_diff ** 2, axis=0)).astype(np.float32)

    times = (np.arange(n_frames) * hop_len + frame_len / 2.0) / float(sr)
    return FrameFeatures(
        times=times,
        rms=rms,
        rms_db=rms_db,
        zcr=zcr,
        spectral_flux=spectral_flux,
        hop_sec=hop_len / float(sr),
        frame_sec=frame_len / float(sr),
    )


def detect_speech_regions(
    samples: np.ndarray,
    sr: int,
    min_pause_ms: float = 220.0,
    min_segment_ms: float = 160.0,
    pad_ms: float = 35.0,
) -> Tuple[List[SpeechRegion], FrameFeatures, float]:
    """Detect speech islands using adaptive energy hysteresis, ZCR, spectral flux, and transient inspection.

    Returns (regions, features, noise_floor_db).
    """
    mono = samples if samples.ndim == 1 else np.mean(samples, axis=1)
    total_dur = len(mono) / float(sr)
    feats = extract_frame_features(mono, sr)

    noise_floor_db = float(np.percentile(feats.rms_db, 15))
    peak_db = float(np.percentile(feats.rms_db, 96))
    snr_db = max(peak_db - noise_floor_db, 1.0)

    onset_db = min(peak_db - 4.0, max(noise_floor_db + 0.28 * snr_db, noise_floor_db + 10.0))
    offset_db = min(onset_db - 2.0, max(noise_floor_db + 0.14 * snr_db, noise_floor_db + 5.0))
    flux_thresh = float(np.percentile(feats.spectral_flux, 75)) * 0.65

    # Hysteresis state machine over frames
    active = np.zeros(len(feats.rms_db), dtype=bool)
    in_speech = False
    for i in range(len(feats.rms_db)):
        e_db = feats.rms_db[i]
        flx = feats.spectral_flux[i]
        z = feats.zcr[i]
        if not in_speech:
            # Onset via strong energy OR transient flux + elevated energy/frication
            if e_db >= onset_db or (e_db >= offset_db + 2.0 and (flx >= flux_thresh or z >= 0.18)):
                in_speech = True
                active[i] = True
        else:
            if e_db >= offset_db or (e_db >= noise_floor_db + 3.0 and z >= 0.22):
                active[i] = True
            else:
                in_speech = False

    # Convert boolean mask to frame intervals
    raw_intervals: List[Tuple[int, int]] = []
    start_idx = None
    for i, val in enumerate(active):
        if val and start_idx is None:
            start_idx = i
        elif not val and start_idx is not None:
            raw_intervals.append((start_idx, i - 1))
            start_idx = None
    if start_idx is not None:
        raw_intervals.append((start_idx, len(active) - 1))

    if not raw_intervals:
        return [], feats, noise_floor_db

    # Merge intervals separated by short pauses (< min_pause_ms) to keep word-internal stops/glottals intact
    min_pause_frames = int(round((min_pause_ms / 1000.0) / feats.hop_sec))
    merged: List[Tuple[int, int]] = [raw_intervals[0]]
    for s, e in raw_intervals[1:]:
        prev_s, prev_e = merged[-1]
        if (s - prev_e) <= min_pause_frames:
            merged[-1] = (prev_s, e)
        else:
            merged.append((s, e))

    # Filter out tiny bursts (< min_segment_ms)
    min_seg_frames = max(1, int(round((min_segment_ms / 1000.0) / feats.hop_sec)))
    filtered = [(s, e) for (s, e) in merged if (e - s + 1) >= min_seg_frames]

    # Boundary refinement + padding (clamped so adjacent segments never overlap)
    pad_sec = pad_ms / 1000.0
    regions: List[SpeechRegion] = []
    for idx, (s, e) in enumerate(filtered):
        # Refine onset outward if preceding 1-3 frames have frication/flux above floor
        while s > 0 and feats.rms_db[s - 1] > noise_floor_db + 3.0 and (
            feats.zcr[s - 1] > 0.15 or feats.spectral_flux[s - 1] > flux_thresh * 0.5
        ):
            s -= 1
        while e < len(feats.rms_db) - 1 and feats.rms_db[e + 1] > noise_floor_db + 3.0 and (
            feats.zcr[e + 1] > 0.15 or feats.spectral_flux[e + 1] > flux_thresh * 0.5
        ):
            e += 1

        t_start = max(0.0, float(feats.times[s]) - feats.frame_sec / 2.0 - pad_sec)
        t_end = min(total_dur, float(feats.times[e]) + feats.frame_sec / 2.0 + pad_sec)

        if idx > 0 and t_start < regions[-1].end_time:
            mid = 0.5 * (regions[-1].end_time + t_start)
            regions[-1].end_time = round(mid, 4)
            t_start = mid

        seg_flux = feats.spectral_flux[s : e + 1]
        onset_tr = float(np.max(seg_flux[: min(5, len(seg_flux))]))
        offset_tr = float(np.max(seg_flux[max(0, len(seg_flux) - 5) :]))

        regions.append(
            SpeechRegion(
                start_time=round(t_start, 4),
                end_time=round(t_end, 4),
                peak_db=round(float(np.max(feats.rms_db[s : e + 1])), 2),
                mean_db=round(float(np.mean(feats.rms_db[s : e + 1])), 2),
                mean_zcr=round(float(np.mean(feats.zcr[s : e + 1])), 4),
                peak_flux=round(float(np.max(seg_flux)), 4),
                onset_transient_strength=round(onset_tr, 4),
                offset_transient_strength=round(offset_tr, 4),
            )
        )

    return regions, feats, noise_floor_db

"""Gate 3: ONNX DNSMOS (P.808 + P.835) & Glottal-Safe Acoustic Clarity Judge."""

from __future__ import annotations

from dataclasses import dataclass
from math import gcd
from pathlib import Path
import threading
from typing import Optional

import numpy as np
from scipy.signal import resample_poly, stft

from voice_pipeline.config import settings
from voice_pipeline.data_plane.audio_packager import DecodedAudio, decode_audio_bytes
from voice_pipeline.data_plane.bunker.gate1_dsp import (
    compute_active_speech_mask,
    resolve_weights_subdir,
)

_NEURAL_MODES = frozenset({"REMOTE_GPU", "NEURAL_LOCAL", "REAL"})
_DNSMOS_SR = 16000
_DNSMOS_LEN = 144160  # 9.01 s @ 16 kHz


@dataclass(frozen=True)
class Gate3Result:
    """Outcome and perceptual MOS scores from Gate 3."""

    passed: bool
    utmos: float
    dnsmos: float
    hnr_db: float
    spectral_flatness: float
    reason: str
    dnsmos_p808: float = 0.0
    dnsmos_sig: float = 0.0
    dnsmos_bak: float = 0.0
    dnsmos_ovr_raw: float = 0.0


def _slaney_mel_filterbank(sr: int = 16000, n_fft: int = 321, n_mels: int = 120) -> np.ndarray:
    """Pure-NumPy Slaney mel filterbank matching librosa default melspectrogram."""
    f_min, f_max = 0.0, sr / 2.0

    def _hz_to_mel(f: np.ndarray | float) -> np.ndarray:
        f_arr = np.asanyarray(f, dtype=np.float64)
        f_sp = 200.0 / 3.0
        min_log_hz = 1000.0
        min_log_mel = min_log_hz / f_sp
        logstep = np.log(6.4) / 27.0
        return np.where(
            f_arr >= min_log_hz,
            min_log_mel + np.log(np.maximum(f_arr, 1e-12) / min_log_hz) / logstep,
            f_arr / f_sp,
        )

    def _mel_to_hz(m: np.ndarray | float) -> np.ndarray:
        m_arr = np.asanyarray(m, dtype=np.float64)
        f_sp = 200.0 / 3.0
        min_log_hz = 1000.0
        min_log_mel = min_log_hz / f_sp
        logstep = np.log(6.4) / 27.0
        return np.where(
            m_arr >= min_log_mel,
            min_log_hz * np.exp(logstep * (m_arr - min_log_mel)),
            f_sp * m_arr,
        )

    fftfreqs = np.linspace(0.0, sr / 2.0, 1 + n_fft // 2)
    mel_f = _mel_to_hz(np.linspace(_hz_to_mel(f_min), _hz_to_mel(f_max), n_mels + 2))
    fdiff = np.diff(mel_f)
    ramps = np.subtract.outer(mel_f, fftfreqs)
    weights = np.zeros((n_mels, len(fftfreqs)), dtype=np.float64)
    for i in range(n_mels):
        lower = -ramps[i] / fdiff[i]
        upper = ramps[i + 2] / fdiff[i + 1]
        weights[i] = np.maximum(0.0, np.minimum(lower, upper))
    enorm = 2.0 / (mel_f[2 : n_mels + 2] - mel_f[:n_mels])
    weights *= enorm[:, np.newaxis]
    return weights


def _compute_p808_melspec(wav_16k_tiled: np.ndarray) -> np.ndarray:
    """Compute (900, 120) normalized log-mel spectrogram expected by DNSMOS `model_v8.onnx`."""
    try:
        import librosa  # type: ignore[import-not-found]

        mel = librosa.feature.melspectrogram(
            y=wav_16k_tiled.astype(np.float32),
            sr=_DNSMOS_SR,
            n_fft=321,
            hop_length=160,
            n_mels=120,
        )
        db = librosa.power_to_db(mel, ref=np.max)
        feat = ((db[:, :900].T + 40.0) / 40.0).astype(np.float32)
    except ImportError:
        win = np.hanning(322)[:-1]
        _, _, z = stft(
            wav_16k_tiled,
            fs=_DNSMOS_SR,
            window=win,
            nperseg=321,
            noverlap=321 - 160,
            nfft=321,
            boundary="zeros",
            scaling="spectrum",
        )
        pwr = np.abs(z * win.sum()) ** 2
        fb = _slaney_mel_filterbank(_DNSMOS_SR, 321, 120)
        mel = (fb @ pwr)[:, :900].T
        max_mel = max(float(np.max(mel)), 1e-10)
        db = np.maximum(
            10.0 * np.log10(np.maximum(mel, 1e-10)) - 10.0 * np.log10(max_mel),
            -80.0,
        )
        feat = ((db + 40.0) / 40.0).astype(np.float32)

    if feat.shape[0] < 900:
        pad_rows = 900 - feat.shape[0]
        feat = np.pad(feat, ((0, pad_rows), (0, 0)), mode="edge")
    return feat[:900, :120]


class Gate3MOSJudge:
    """Gate 3: Evaluates ONNX DNSMOS (max(P808, raw_OVR)) + glottal-safe HNR acoustic clarity."""

    def __init__(self, mode: Optional[str] = None) -> None:
        self._mode_override = mode
        self._lock = threading.Lock()
        self._p835_session = None
        self._p808_session = None

    @property
    def mode(self) -> str:
        return self._mode_override or settings.execution_mode

    @property
    def is_neural(self) -> bool:
        return self.mode in _NEURAL_MODES

    def warmup(self) -> None:
        """Eagerly load ONNX DNSMOS sessions once when in neural mode."""
        if not self.is_neural:
            return
        self._ensure_sessions()

    def _resolve_onnx_path(self, filename: str) -> Path:
        for subdir in ("dnsmos", "dnsmos-onnx"):
            local_dir = resolve_weights_subdir(subdir)
            if local_dir is not None and (local_dir / filename).is_file():
                return local_dir / filename
        from huggingface_hub import hf_hub_download

        return Path(hf_hub_download(settings.model_dnsmos_repo, filename))

    def _ensure_sessions(self) -> None:
        if self._p835_session is not None and self._p808_session is not None:
            return
        with self._lock:
            if self._p835_session is not None and self._p808_session is not None:
                return
            try:
                import onnxruntime as ort
            except ImportError as exc:
                raise RuntimeError("Neural Gate 3 requires 'onnxruntime' installed.") from exc

            avail = ort.get_available_providers()
            providers = (
                ["CUDAExecutionProvider", "CPUExecutionProvider"]
                if "CUDAExecutionProvider" in avail
                else ["CPUExecutionProvider"]
            )
            p835_path = self._resolve_onnx_path("sig_bak_ovr.onnx")
            p808_path = self._resolve_onnx_path("model_v8.onnx")
            self._p835_session = ort.InferenceSession(str(p835_path), providers=providers)
            self._p808_session = ort.InferenceSession(str(p808_path), providers=providers)

    @staticmethod
    def _resample_16k(samples: np.ndarray, sample_rate: int) -> np.ndarray:
        if sample_rate == _DNSMOS_SR:
            return samples.astype(np.float32, copy=False)
        common = gcd(_DNSMOS_SR, sample_rate)
        return resample_poly(
            samples.astype(np.float64), _DNSMOS_SR // common, sample_rate // common
        ).astype(np.float32)

    @staticmethod
    def _tile_active_to_dnsmos(wav_16k: np.ndarray) -> np.ndarray:
        """Trim outer silence (-60 dB) and crossfade-tile active speech to 144,160 samples."""
        peak = float(np.max(np.abs(wav_16k))) if wav_16k.size > 0 else 0.0
        if peak <= 1e-6:
            return np.zeros(_DNSMOS_LEN, dtype=np.float32)

        thresh = max(1e-4, 0.001 * peak)
        idx = np.flatnonzero(np.abs(wav_16k) >= thresh)
        seg = wav_16k[int(idx[0]) : int(idx[-1]) + 1] if idx.size > 0 else wav_16k
        if len(seg) >= _DNSMOS_LEN:
            return seg[:_DNSMOS_LEN].astype(np.float32, copy=False)

        fade = min(len(seg) // 4, int(0.015 * _DNSMOS_SR))
        out = np.zeros(_DNSMOS_LEN, dtype=np.float32)
        pos = 0
        while pos < _DNSMOS_LEN:
            rem = _DNSMOS_LEN - pos
            take = min(len(seg), rem)
            chunk = seg[:take].copy()
            if pos > 0 and fade > 1 and take > fade:
                w = np.linspace(0.0, 1.0, fade, dtype=np.float32)
                out[pos : pos + fade] = out[pos : pos + fade] * (1.0 - w) + chunk[:fade] * w
                out[pos + fade : pos + take] = chunk[fade:]
                pos += take - fade
            else:
                out[pos : pos + take] = chunk
                pos += take
            if take < len(seg):
                break
        return out

    def _score_real_onnx(self, audio: DecodedAudio) -> tuple[float, float, float, float, float]:
        """Execute ONNX DNSMOS P.835 & P.808 and return (dnsmos, p808, sig, bak, ovr_raw)."""
        self._ensure_sessions()
        wav_16k = self._resample_16k(audio.samples, audio.sample_rate)
        tiled = self._tile_active_to_dnsmos(wav_16k)
        if float(np.max(np.abs(tiled))) <= 1e-6:
            return 1.0, 1.0, 1.0, 1.0, 1.0

        melspec = _compute_p808_melspec(tiled)
        with self._lock:
            p835_in = self._p835_session.get_inputs()[0].name
            p835_out = self._p835_session.run(None, {p835_in: tiled[None, :]})[0][0]
            p808_in = self._p808_session.get_inputs()[0].name
            p808_out = self._p808_session.run(None, {p808_in: melspec[None, :, :]})[0][0]

        sig_raw = float(p835_out[0])
        bak_raw = float(p835_out[1])
        ovr_raw = float(p835_out[2])
        p808_score = float(np.asarray(p808_out).reshape(-1)[0])
        combined_dnsmos = float(np.clip(max(p808_score, ovr_raw), 1.0, 5.0))
        return (
            round(combined_dnsmos, 4),
            round(float(np.clip(p808_score, 1.0, 5.0)), 4),
            round(sig_raw, 4),
            round(bak_raw, 4),
            round(ovr_raw, 4),
        )

    def _score_dsp_clarity(
        self, audio: DecodedAudio
    ) -> tuple[float, float, float, float, float]:
        """Glottal-safe HNR/flatness/clipping estimator; returns (utmos, dnsmos, hnr_db, sfm, clip_pen)."""
        mask10, frame_len10, active_sec = compute_active_speech_mask(
            audio.samples, audio.sample_rate, frame_ms=10.0, bridge_gap_frames=12
        )
        if active_sec <= 0.0 or not np.any(mask10):
            return 1.0, 1.0, -20.0, 1.0, 0.0

        active_indices = np.flatnonzero(mask10)
        start_idx = int(active_indices[0]) * frame_len10
        end_idx = min(len(audio.samples), (int(active_indices[-1]) + 1) * frame_len10)
        active = audio.samples[start_idx:end_idx]

        sr = audio.sample_rate
        win_len = max(64, int(round(sr * 0.025)))
        hop_len = max(32, int(round(sr * 0.010)))
        if len(active) < win_len:
            active = np.pad(active, (0, win_len - len(active)))

        min_lag = max(2, int(sr // 380))
        max_lag = min(win_len // 2, int(sr // 65))
        if max_lag <= min_lag:
            return 1.0, 1.0, -20.0, 1.0, 0.0

        active_rms = float(np.sqrt(np.mean(active**2)) + 1e-12)
        # Skip silent / glottal-closure (/ʔ/) frames so legitimate stops never tank HNR.
        voiced_rms_floor = max(0.004, 0.08 * active_rms)

        hann = np.hanning(win_len)
        freqs = np.fft.rfftfreq(win_len, d=1.0 / sr)
        band_mask = (freqs >= 70.0) & (freqs <= min(8000.0, 0.45 * sr))

        frame_r_max: list[float] = []
        frame_sfm: list[float] = []

        for pos in range(0, len(active) - win_len + 1, hop_len):
            seg = active[pos : pos + win_len]
            seg_rms = float(np.sqrt(np.mean(seg**2)))
            if seg_rms < voiced_rms_floor:
                continue

            seg_zm = seg - np.mean(seg)
            n_fft = 1 << (2 * win_len - 1).bit_length()
            fft_seg = np.fft.rfft(seg_zm, n=n_fft)
            acf = np.fft.irfft(np.abs(fft_seg) ** 2, n=n_fft)[:win_len]

            sq = seg_zm**2
            csum = np.concatenate(([0.0], np.cumsum(sq)))
            lags = np.arange(min_lag, max_lag + 1)
            e1 = csum[win_len - lags]
            e2 = csum[win_len] - csum[lags]
            denom = np.sqrt(np.maximum(e1 * e2, 1e-18))
            norm_acf = acf[lags] / denom
            r_peak = float(np.clip(np.max(norm_acf), 0.0, 0.9999))
            frame_r_max.append(r_peak)

            pwr = np.abs(np.fft.rfft(seg_zm * hann)) ** 2 + 1e-18
            band_pwr = pwr[band_mask] if np.any(band_mask) else pwr
            sfm = float(np.exp(np.mean(np.log(band_pwr))) / np.mean(band_pwr))
            frame_sfm.append(sfm)

        if not frame_r_max:
            return 1.0, 1.0, -20.0, 1.0, 0.0

        r_arr = np.asarray(frame_r_max, dtype=np.float64)
        sfm_arr = np.asarray(frame_sfm, dtype=np.float64)
        r_voiced = float(np.percentile(r_arr, 75))
        voiced_select = r_arr >= np.percentile(r_arr, 50)
        sfm_voiced = float(np.median(sfm_arr[voiced_select]))

        hnr_db = float(
            10.0 * np.log10(np.clip(r_voiced, 1e-6, 0.9999) / (1.0 - np.clip(r_voiced, 1e-6, 0.9999)))
        )
        hnr_norm = float(np.clip((hnr_db - 2.0) / 13.0, 0.0, 1.0))
        sfm_penalty = float(np.clip((sfm_voiced - 0.08) * 3.5, 0.0, 1.6))

        active_peak = float(np.max(np.abs(active)))
        crest = active_peak / active_rms
        plateau_frac = float(np.mean(np.abs(active) >= 0.998 * active_peak)) if active_peak > 0 else 0.0
        clip_penalty = 1.4 if (crest < 1.30 or plateau_frac > 0.10) else 0.0

        diff_rms = float(np.sqrt(np.mean(np.diff(active) ** 2))) / active_rms if len(active) > 1 else 0.0
        rough_penalty = float(np.clip((diff_rms - 0.85) * 1.6, 0.0, 1.2))

        utmos = float(np.clip(2.05 + 2.55 * hnr_norm - sfm_penalty - clip_penalty - rough_penalty, 1.0, 5.0))
        dnsmos = float(
            np.clip(1.95 + 2.45 * hnr_norm - 1.1 * sfm_penalty - clip_penalty - 0.9 * rough_penalty, 1.0, 5.0)
        )
        return round(utmos, 4), round(dnsmos, 4), round(hnr_db, 2), round(sfm_voiced, 4), clip_penalty

    def evaluate(
        self,
        audio_bytes: bytes,
        decoded: Optional[DecodedAudio] = None,
    ) -> Gate3Result:
        """Evaluate ONNX DNSMOS + acoustic clarity and enforce settings MOS floors."""
        audio = decoded if decoded is not None else decode_audio_bytes(audio_bytes)
        dsp_utmos, dsp_dnsmos, hnr_db, sfm, clip_pen = self._score_dsp_clarity(audio)

        if self.is_neural:
            dnsmos, p808, sig_raw, bak_raw, ovr_raw = self._score_real_onnx(audio)
            # Short utterances (< 1.2 s) suffer periodic tiling artifacts in 9.01s DNSMOS models;
            # blend clean HNR/flatness DSP score mildly ONLY when ONNX confirms non-noisy audio.
            _, _, active_sec = compute_active_speech_mask(
                audio.samples, audio.sample_rate, frame_ms=10.0, bridge_gap_frames=12
            )
            if active_sec < 1.20 and dnsmos >= 2.30 and clip_pen == 0.0:
                dnsmos = round(float(np.clip(0.68 * dnsmos + 0.32 * dsp_dnsmos, 1.0, 5.0)), 4)
            if clip_pen > 0.0:
                dnsmos = float(np.clip(dnsmos - clip_pen, 1.0, 5.0))
            utmos = float(np.clip(0.65 * dnsmos + 0.35 * dsp_utmos, 1.0, 5.0))
            utmos = round(utmos, 4)
        else:
            dnsmos = dsp_dnsmos
            utmos = dsp_utmos
            p808, sig_raw, bak_raw, ovr_raw = dsp_dnsmos, 0.0, 0.0, dsp_dnsmos

        passed = (utmos >= settings.bunker_min_utmos) and (dnsmos >= settings.bunker_min_dnsmos)
        reason = (
            f"UTMOS {utmos:.2f} >= {settings.bunker_min_utmos}, DNSMOS {dnsmos:.2f} >= {settings.bunker_min_dnsmos}"
            if passed
            else (
                f"Quality below MOS floor (UTMOS={utmos:.2f}/{settings.bunker_min_utmos}, "
                f"DNSMOS={dnsmos:.2f}/{settings.bunker_min_dnsmos})"
            )
        )
        return Gate3Result(
            passed=passed,
            utmos=utmos,
            dnsmos=dnsmos,
            hnr_db=hnr_db,
            spectral_flatness=sfm,
            reason=reason,
            dnsmos_p808=p808,
            dnsmos_sig=sig_raw,
            dnsmos_bak=bak_raw,
            dnsmos_ovr_raw=ovr_raw,
        )

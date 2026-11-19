"""Gate 5: Silero VAD (ONNX) & DSP Edge Inspector checking leading and trailing margins."""

from __future__ import annotations

from dataclasses import dataclass
from math import gcd
import threading
from typing import Optional

import numpy as np
from scipy.signal import resample_poly

from voice_pipeline.config import settings
from voice_pipeline.data_plane.audio_packager import DecodedAudio, decode_audio_bytes
from voice_pipeline.data_plane.bunker.gate1_dsp import resolve_weights_subdir

_NEURAL_MODES = frozenset({"REMOTE_GPU", "NEURAL_LOCAL", "REAL"})
_SILERO_SR = 16000
_SILERO_CHUNK = 512


@dataclass(frozen=True)
class Gate5Result:
    """Outcome and Silero/DSP edge diagnostics from Gate 5."""

    passed: bool
    leading_max_rms: float
    trailing_max_rms: float
    max_edge_rms: float
    max_edge_peak: float
    reason: str
    leading_speech_prob: float = 0.0
    trailing_speech_prob: float = 0.0
    vad_edge_clean: bool = True


class Gate5VADEdgeInspector:
    """Gate 5: Rejects leading/trailing edge speech, clicks, or cutoffs via Silero ONNX + DSP."""

    EDGE_RMS_THRESHOLD = 0.004
    EDGE_PEAK_THRESHOLD = 0.015
    ZCR_ENERGY_THRESHOLD = 0.0015
    ZCR_RATE_THRESHOLD = 0.35
    SILERO_SPEECH_PROB_THRESHOLD = 0.50

    def __init__(self, mode: Optional[str] = None) -> None:
        self._mode_override = mode
        self._silero_model = None
        self._ort_session = None
        self._ort_is_v5: bool = True
        self._ort_use_context: bool = False
        self._lock = threading.Lock()

    @property
    def mode(self) -> str:
        return self._mode_override or settings.execution_mode

    @property
    def is_neural(self) -> bool:
        return self.mode in _NEURAL_MODES

    def warmup(self) -> None:
        """Eagerly load Silero VAD ONNX model (zero torch.hub) when in neural mode."""
        if not self.is_neural:
            return
        self._get_silero_model()

    @staticmethod
    def _resolve_local_onnx() -> Optional[str]:
        local_dir = resolve_weights_subdir("silero")
        if local_dir is not None:
            cand = local_dir / "silero_vad.onnx"
            if cand.is_file():
                return str(cand)
        return None

    def _get_silero_model(self):
        with self._lock:
            if self._ort_session is not None:
                return self._ort_session
            if self._silero_model is not None:
                return self._silero_model

            resolved_onnx = self._resolve_local_onnx()
            if resolved_onnx is not None:
                try:
                    import onnxruntime as ort

                    opts = ort.SessionOptions()
                    opts.inter_op_num_threads = 1
                    opts.intra_op_num_threads = 1
                    sess = ort.InferenceSession(
                        resolved_onnx,
                        sess_options=opts,
                        providers=["CPUExecutionProvider"],
                    )
                    inputs = sess.get_inputs()
                    in_names = {inp.name for inp in inputs}
                    self._ort_is_v5 = "state" in in_names
                    in_shape = inputs[0].shape if inputs else []
                    last_dim = in_shape[-1] if len(in_shape) >= 2 else None
                    self._ort_use_context = bool(
                        self._ort_is_v5 and (last_dim == 576 or not isinstance(last_dim, int))
                    )
                    self._ort_session = sess
                    return self._ort_session
                except Exception as exc:
                    raise RuntimeError(f"Failed to load local Silero VAD ONNX ({resolved_onnx}): {exc}") from exc

            try:
                from silero_vad import load_silero_vad  # type: ignore[import-not-found]
            except ImportError as exc:
                raise RuntimeError(
                    "Neural Gate 5 requires local 'silero/silero_vad.onnx' or 'silero-vad' installed."
                ) from exc
            try:
                self._silero_model = load_silero_vad(onnx=True)
            except Exception as exc:
                raise RuntimeError(f"Failed to load Silero VAD ONNX model: {exc}") from exc
            return self._silero_model

    @staticmethod
    def _resample_to_16k(samples: np.ndarray, sample_rate: int) -> np.ndarray:
        if sample_rate == _SILERO_SR:
            return samples.astype(np.float32, copy=False)
        common = gcd(_SILERO_SR, sample_rate)
        up = _SILERO_SR // common
        down = sample_rate // common
        return resample_poly(samples, up, down).astype(np.float32)

    def _inspect_edge_windows(self, segment: np.ndarray, sample_rate: int) -> tuple[float, float, bool]:
        """Measure max 10 ms window RMS, peak, and high-ZCR speech activity flag in an edge."""
        win_len = max(1, int(round(sample_rate * 0.010)))
        n_win = len(segment) // win_len
        if n_win == 0:
            rms = float(np.sqrt(np.mean(segment**2))) if len(segment) > 0 else 0.0
            peak = float(np.max(np.abs(segment))) if len(segment) > 0 else 0.0
            return rms, peak, False

        wins = segment[: n_win * win_len].reshape(n_win, win_len)
        win_rms = np.sqrt(np.mean(wins**2, axis=1))
        max_rms = float(np.max(win_rms))
        max_peak = float(np.max(np.abs(segment)))

        zcr_triggered = False
        for idx in range(n_win):
            if float(win_rms[idx]) > self.ZCR_ENERGY_THRESHOLD:
                signs = wins[idx] >= 0.0
                zcr = float(np.mean(signs[1:] != signs[:-1])) if win_len > 1 else 0.0
                if zcr > self.ZCR_RATE_THRESHOLD:
                    zcr_triggered = True
                    break

        return max_rms, max_peak, zcr_triggered

    def _inspect_real_silero(
        self,
        samples: np.ndarray,
        sample_rate: int,
        edge_ms: int,
    ) -> tuple[float, float]:
        """Run bundled or local Silero VAD ONNX at 16 kHz across the utterance and return edge speech probs."""
        model = self._get_silero_model()
        wav_16k = self._resample_to_16k(samples, sample_rate)
        if len(wav_16k) < _SILERO_CHUNK:
            return 1.0, 1.0

        # Pad trailing zeros to full 512-sample frame so integer chunking never shifts into trailing speech.
        rem = len(wav_16k) % _SILERO_CHUNK
        if rem:
            wav_16k = np.pad(wav_16k, (0, _SILERO_CHUNK - rem), mode="constant")
        n_chunks = len(wav_16k) // _SILERO_CHUNK

        edge_samples_16k = int(round(_SILERO_SR * (edge_ms / 1000.0)))
        edge_chunks = max(1, (edge_samples_16k - (_SILERO_CHUNK // 2)) // _SILERO_CHUNK)
        edge_chunks = min(edge_chunks, max(1, n_chunks // 3))

        probs: list[float] = []
        if self._ort_session is not None:
            sr_arr = np.array(_SILERO_SR, dtype=np.int64)
            with self._lock:
                if self._ort_is_v5:
                    state = np.zeros((2, 1, 128), dtype=np.float32)
                    context = np.zeros(64, dtype=np.float32)
                    for idx in range(n_chunks):
                        chunk = wav_16k[idx * _SILERO_CHUNK : (idx + 1) * _SILERO_CHUNK].astype(
                            np.float32, copy=False
                        )
                        if self._ort_use_context:
                            inp = np.concatenate([context, chunk])[None, :]
                            context = chunk[-64:]
                        else:
                            inp = chunk[None, :]
                        ort_out = self._ort_session.run(
                            None,
                            {"input": inp, "state": state, "sr": sr_arr},
                        )
                        prob = float(np.asarray(ort_out[0]).reshape(-1)[0])
                        state = ort_out[1]
                        probs.append(prob)
                else:
                    h = np.zeros((2, 1, 64), dtype=np.float32)
                    c = np.zeros((2, 1, 64), dtype=np.float32)
                    for idx in range(n_chunks):
                        chunk = wav_16k[idx * _SILERO_CHUNK : (idx + 1) * _SILERO_CHUNK].astype(
                            np.float32, copy=False
                        )
                        ort_out = self._ort_session.run(
                            None,
                            {"input": chunk[None, :], "h": h, "c": c, "sr": sr_arr},
                        )
                        prob = float(np.asarray(ort_out[0]).reshape(-1)[0])
                        h, c = ort_out[1], ort_out[2]
                        probs.append(prob)
        else:
            try:
                import torch  # type: ignore[import-not-found]
            except ImportError as exc:
                raise RuntimeError("Neural Gate 5 requires 'torch' and 'silero-vad'.") from exc

            with self._lock:
                model.reset_states()
                with torch.no_grad():
                    for idx in range(n_chunks):
                        chunk = wav_16k[idx * _SILERO_CHUNK : (idx + 1) * _SILERO_CHUNK]
                        tensor = torch.from_numpy(chunk).unsqueeze(0)
                        prob = float(model(tensor, _SILERO_SR).item())
                        probs.append(prob)

        leading_prob = float(max(probs[:edge_chunks]))
        trailing_prob = float(max(probs[-edge_chunks:]))
        return leading_prob, trailing_prob

    def inspect(
        self,
        audio_bytes: bytes,
        decoded: Optional[DecodedAudio] = None,
    ) -> Gate5Result:
        """Inspect first and last `settings.bunker_vad_edge_ms` margins for speech or clicks."""
        audio = decoded if decoded is not None else decode_audio_bytes(audio_bytes)
        edge_ms = settings.bunker_vad_edge_ms
        edge_samples = int(round(audio.sample_rate * (edge_ms / 1000.0)))

        if len(audio.samples) < 2 * edge_samples or edge_samples <= 0:
            return Gate5Result(
                passed=False,
                leading_max_rms=1.0,
                trailing_max_rms=1.0,
                max_edge_rms=1.0,
                max_edge_peak=1.0,
                reason=f"Audio shorter than required {2 * edge_ms} ms edge margins",
                leading_speech_prob=1.0,
                trailing_speech_prob=1.0,
                vad_edge_clean=False,
            )

        leading = audio.samples[:edge_samples]
        trailing = audio.samples[-edge_samples:]

        leading_prob = 0.0
        trailing_prob = 0.0
        if self.is_neural:
            leading_prob, trailing_prob = self._inspect_real_silero(
                audio.samples, audio.sample_rate, edge_ms
            )

        lead_rms, lead_peak, lead_zcr = self._inspect_edge_windows(leading, audio.sample_rate)
        trail_rms, trail_peak, trail_zcr = self._inspect_edge_windows(trailing, audio.sample_rate)
        max_edge_rms = max(lead_rms, trail_rms)
        max_edge_peak = max(lead_peak, trail_peak)

        failed_leading = (
            lead_rms > self.EDGE_RMS_THRESHOLD
            or lead_peak > self.EDGE_PEAK_THRESHOLD
            or lead_zcr
            or leading_prob >= self.SILERO_SPEECH_PROB_THRESHOLD
        )
        failed_trailing = (
            trail_rms > self.EDGE_RMS_THRESHOLD
            or trail_peak > self.EDGE_PEAK_THRESHOLD
            or trail_zcr
            or trailing_prob >= self.SILERO_SPEECH_PROB_THRESHOLD
        )

        if failed_leading or failed_trailing:
            side = "leading" if failed_leading else "trailing"
            return Gate5Result(
                passed=False,
                leading_max_rms=lead_rms,
                trailing_max_rms=trail_rms,
                max_edge_rms=max_edge_rms,
                max_edge_peak=max_edge_peak,
                reason=(
                    f"Edge speech/click detected in {side} {edge_ms} ms margin "
                    f"(max_edge_rms={max_edge_rms:.5f}, max_edge_peak={max_edge_peak:.5f}, "
                    f"silero_lead={leading_prob:.3f}, silero_trail={trailing_prob:.3f})"
                ),
                leading_speech_prob=round(leading_prob, 4),
                trailing_speech_prob=round(trailing_prob, 4),
                vad_edge_clean=False,
            )

        return Gate5Result(
            passed=True,
            leading_max_rms=lead_rms,
            trailing_max_rms=trail_rms,
            max_edge_rms=max_edge_rms,
            max_edge_peak=max_edge_peak,
            reason=f"Leading and trailing {edge_ms} ms edges clean",
            leading_speech_prob=round(leading_prob, 4),
            trailing_speech_prob=round(trailing_prob, 4),
            vad_edge_clean=True,
        )

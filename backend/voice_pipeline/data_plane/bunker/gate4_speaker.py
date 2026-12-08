"""Gate 4: ECAPA-TDNN 192-D Real Reference & Engine-Centroid Speaker Verifier."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from math import gcd
from pathlib import Path
import threading
from typing import Any, Callable, Optional, Sequence, Union

import numpy as np
from scipy.signal import resample_poly

from voice_pipeline.config import settings
from voice_pipeline.data_plane.audio_packager import DecodedAudio, decode_audio_bytes
from voice_pipeline.data_plane.bunker.gate1_dsp import (
    compute_active_speech_mask,
    resolve_device,
    resolve_weights_subdir,
)

EMBEDDING_DIM = 192
_ECAPA_SR = 16000
_MIN_F0_HZ = 65.0
_MAX_F0_HZ = 420.0
_F0_SIGMA_OCT = 0.12
_NEURAL_MODES = frozenset({"REMOTE_GPU", "NEURAL_LOCAL", "REAL"})

_CANONICAL_CENTROID_PHRASES: tuple[tuple[str, str], ...] = (
    ("ka'a poranga eté", "/kaˈʔa poˈɾãᵑɡa eˈte/"),
    ("nhandereko porã paranã suí", "/ɲãⁿdeˈɾeko poˈɾã paɾaˈnã suˈi/"),
    ("ybytu porã oikó", "/ɨβɨˈtu poˈɾã oiˈko/"),
    ("mba'e porã xe rera", "/ᵐbaˈʔe poˈɾã ʃe ˈɾeɾa/"),
    ("kunhã kurumĩ oguatá", "/kuˈɲã kuɾuˈmĩ oɡʷaˈta/"),
)

_SHORT_CENTROID_WORDS: tuple[tuple[str, str], ...] = (
    ("ka'a", "/kaˈʔa/"),
    ("paranã", "/paɾaˈnã/"),
    ("mba'e", "/ᵐbaˈʔe/"),
    ("puranga", "/puɾaˈᵑɡa/"),
    ("kunumĩ", "/kunuˈmĩ/"),
    ("ybytu", "/ɨβɨˈtu/"),
    ("aandé", "/aaˈⁿde/"),
    ("aweté", "/aweˈte/"),
)


@dataclass(frozen=True)
class Gate4Result:
    """Outcome and speaker cosine similarity diagnostics from Gate 4."""

    passed: bool
    speaker_sim: float
    measured_f0_hz: float
    expected_f0_hz: float
    reason: str
    reference_key: str = ""


def _load_speaker_manifest_safe(
    reference_speakers_dir: Optional[Path] = None,
) -> dict[str, dict[str, Any]]:
    candidates: list[Path] = []
    if reference_speakers_dir is not None:
        candidates.append(Path(reference_speakers_dir))
    candidates.extend(
        [
            Path("/content/tupilingo/voice_pipeline/reference_speakers"),
            Path(settings.reference_speakers_dir),
            Path(r"C:\TupiLingoNode2\reference_speakers"),
        ]
    )
    for spk_dir in candidates:
        manifest_path = spk_dir / "speakers_manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        entries = payload.get("speakers", payload) if isinstance(payload, dict) else payload
        if isinstance(entries, list):
            out = {}
            for entry in entries:
                if isinstance(entry, dict) and entry.get("speaker_id"):
                    sid = str(entry["speaker_id"]).strip()
                    out[sid] = {**entry, "_dir": str(spk_dir)}
            if out:
                return out
        elif isinstance(entries, dict):
            return {
                str(k): {**v, "_dir": str(spk_dir)}
                for k, v in entries.items()
                if isinstance(v, dict)
            }
    return {}


def speaker_f0_hz(speaker_id: str) -> float:
    """Target fundamental frequency F0 (Hz) from studio manifest if present, else deterministic hash."""
    manifest = _load_speaker_manifest_safe()
    if speaker_id in manifest:
        f0 = manifest[speaker_id].get("f0_median_hz")
        if isinstance(f0, (int, float)) and float(f0) > 40.0:
            return float(f0)
    digest = hashlib.sha256(speaker_id.encode("utf-8")).digest()
    return 110.0 + (int.from_bytes(digest[:4], "big") % 12000) / 100.0


def _l2_normalize(vec: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-12:
        return vec
    return vec / norm


def _f0_rbf_vector(f0_hz: float, dims: int, sigma_oct: float = _F0_SIGMA_OCT) -> np.ndarray:
    if f0_hz <= 0.0:
        return np.zeros(dims, dtype=np.float64)
    grid = np.linspace(np.log2(_MIN_F0_HZ), np.log2(_MAX_F0_HZ), dims, dtype=np.float64)
    val = np.exp(-0.5 * ((np.log2(f0_hz) - grid) / sigma_oct) ** 2)
    return _l2_normalize(val)


def estimate_f0_yin(samples: np.ndarray, sample_rate: int) -> float:
    """Estimate median voiced fundamental frequency (Hz) using YIN CMNDF."""
    mask10, frame_len10, active_sec = compute_active_speech_mask(samples, sample_rate)
    if active_sec <= 0.0 or not np.any(mask10):
        return 0.0

    active_indices = np.flatnonzero(mask10)
    start_idx = int(active_indices[0]) * frame_len10
    end_idx = min(len(samples), (int(active_indices[-1]) + 1) * frame_len10)
    active = samples[start_idx:end_idx]

    win_len = max(128, int(round(sample_rate * 0.040)))
    win_len += win_len & 1
    half = win_len // 2
    hop_len = max(64, int(round(sample_rate * 0.010)))
    if len(active) < win_len:
        active = np.pad(active, (0, win_len - len(active)))

    tau_min = max(2, int(sample_rate // 360))
    tau_max = min(half - 1, int(sample_rate // 70))
    if tau_max <= tau_min:
        return 0.0

    f0_estimates: list[float] = []
    for pos in range(0, len(active) - win_len + 1, hop_len):
        frame = active[pos : pos + win_len]
        if float(np.sqrt(np.mean(frame**2))) < 0.008:
            continue

        frame_zm = frame - np.mean(frame)
        corr = np.correlate(frame_zm, frame_zm[:half], mode="valid")
        sq = frame_zm**2
        csum = np.concatenate(([0.0], np.cumsum(sq)))
        e0 = csum[half]
        taus = np.arange(0, half + 1)
        e_tau = csum[half + taus] - csum[taus]
        d = np.maximum(0.0, e0 + e_tau - 2.0 * corr[: half + 1])

        cmndf = np.ones(half + 1, dtype=np.float64)
        denom = np.cumsum(d[1:]) + 1e-12
        cmndf[1:] = d[1:] * np.arange(1, half + 1, dtype=np.float64) / denom

        search = cmndf[tau_min : tau_max + 1]
        if len(search) == 0:
            continue

        below = np.flatnonzero(search < 0.15)
        if len(below) > 0:
            tau = tau_min + int(below[0])
            while tau + 1 <= tau_max and cmndf[tau + 1] < cmndf[tau]:
                tau += 1
        else:
            local_min_idx = int(np.argmin(search))
            tau = tau_min + local_min_idx
            if cmndf[tau] > 0.30:
                continue

        if 1 <= tau < half:
            s0, s1, s2 = cmndf[tau - 1], cmndf[tau], cmndf[tau + 1]
            denom_p = 2.0 * (s0 - 2.0 * s1 + s2)
            if abs(denom_p) > 1e-12:
                tau_refined = tau + float(np.clip((s0 - s2) / denom_p, -0.5, 0.5))
            else:
                tau_refined = float(tau)
        else:
            tau_refined = float(tau)

        if tau_refined > 0.0:
            f0_estimates.append(float(sample_rate / tau_refined))

    if not f0_estimates:
        return 0.0
    return float(np.median(f0_estimates))


class Gate4SpeakerVerifier:
    """Gate 4: Verifies 192-D ECAPA-TDNN cosine similarity against real references or engine centroids."""

    def __init__(
        self,
        mode: Optional[str] = None,
        reference_speakers_dir: Optional[Path] = None,
        embedding_fn: Optional[Callable[[DecodedAudio], np.ndarray]] = None,
    ) -> None:
        self._mode_override = mode
        self._reference_speakers_dir = reference_speakers_dir
        self._embedding_fn = embedding_fn
        self._lock = threading.Lock()
        self._real_encoder: Any = None
        self._device: str = "cpu"
        self._engine_registry: Any = None
        self._ref_embeddings: dict[str, np.ndarray] = {}
        self._engine_centroids: dict[str, np.ndarray] = {}

    @property
    def mode(self) -> str:
        return self._mode_override or settings.execution_mode

    @property
    def is_neural(self) -> bool:
        return self.mode in _NEURAL_MODES

    def set_engine_registry(self, registry: Any) -> None:
        """Share the resident Node2EngineRegistry so engine centroids reuse loaded VRAM models."""
        self._engine_registry = registry

    def warmup(self, engine_registry: Any = None) -> None:
        """Eagerly load ECAPA-TDNN, precompute studio speaker embeddings, and warm engine centroids."""
        if engine_registry is not None:
            self._engine_registry = engine_registry
        if not self.is_neural:
            return
        self._ensure_ecapa_loaded()
        manifest = _load_speaker_manifest_safe(self._reference_speakers_dir)
        for spk_id in manifest:
            self._get_reference_speaker_embedding(spk_id, manifest)

    def _ensure_ecapa_loaded(self) -> None:
        if self._real_encoder is not None:
            return
        with self._lock:
            if self._real_encoder is not None:
                return
            try:
                import torchaudio

                # SpeechBrain 1.x compatibility check for newer torchaudio builds without list_audio_backends
                if not hasattr(torchaudio, "list_audio_backends"):
                    torchaudio.list_audio_backends = lambda: ["soundfile"]  # type: ignore[attr-defined]
                from speechbrain.inference.speaker import EncoderClassifier  # type: ignore[import-not-found]
            except ImportError as exc:
                raise RuntimeError(
                    "Neural Gate 4 requires 'speechbrain' ECAPA-TDNN installed on the GPU node."
                ) from exc

            device = resolve_device()
            local_dir = resolve_weights_subdir("spkrec-ecapa-voxceleb")
            source = str(local_dir) if local_dir is not None else settings.model_ecapa_speaker
            savedir = str(local_dir) if local_dir is not None else str(
                Path(settings.cache_dir) / "ecapa_pretrained"
            )
            self._device = device
            self._real_encoder = EncoderClassifier.from_hparams(
                source=source,
                savedir=savedir,
                run_opts={"device": device},
            )

    @staticmethod
    def _resample_16k(samples: np.ndarray, sample_rate: int) -> np.ndarray:
        if sample_rate == _ECAPA_SR:
            return samples.astype(np.float32, copy=False)
        common = gcd(_ECAPA_SR, sample_rate)
        return resample_poly(
            samples.astype(np.float64), _ECAPA_SR // common, sample_rate // common
        ).astype(np.float32)

    def _extract_real_embedding(self, audio: DecodedAudio) -> np.ndarray:
        """Extract 192-D L2-normalized ECAPA-TDNN speaker embedding at 16 kHz."""
        if self._embedding_fn is not None:
            return _l2_normalize(np.asarray(self._embedding_fn(audio), dtype=np.float64))

        import torch

        self._ensure_ecapa_loaded()
        wav_16k = self._resample_16k(audio.samples, audio.sample_rate)
        # Strip dead edge silence so ECAPA attends purely to voiced speech frames.
        peak = float(np.max(np.abs(wav_16k))) if wav_16k.size > 0 else 0.0
        if peak > 1e-6:
            idx = np.flatnonzero(np.abs(wav_16k) >= max(1e-4, 0.001 * peak))
            if idx.size > 0:
                pad = int(0.03 * _ECAPA_SR)
                wav_16k = wav_16k[max(0, int(idx[0]) - pad) : min(len(wav_16k), int(idx[-1]) + 1 + pad)]
        if len(wav_16k) < int(0.15 * _ECAPA_SR):
            return np.zeros(EMBEDDING_DIM, dtype=np.float64)

        # Stabilize ECAPA attentive statistics pooling on short (< 0.75 s) isolated words.
        min_ecapa_samples = int(1.6 * _ECAPA_SR)
        if len(wav_16k) < int(0.75 * _ECAPA_SR):
            reps = (min_ecapa_samples // len(wav_16k)) + 1
            wav_16k = np.tile(wav_16k, reps)[:min_ecapa_samples]

        tensor = torch.from_numpy(wav_16k).unsqueeze(0).to(self._device)
        with self._lock, torch.no_grad():
            emb = self._real_encoder.encode_batch(tensor).squeeze().detach().cpu().numpy()
        return _l2_normalize(emb.astype(np.float64))

    def compute_navarro_centroid(
        self,
        real_wav_paths: Sequence[Union[str, Path]],
        *,
        save_path: Optional[Union[str, Path]] = None,
    ) -> np.ndarray:
        """Compute L2-normalized 192-D ECAPA centroid from multiple real Navarro WAV segments."""
        paths = [Path(p) for p in real_wav_paths]
        if not paths:
            raise ValueError("real_wav_paths must not be empty")

        embs: list[np.ndarray] = []
        for wav_path in paths:
            decoded = decode_audio_bytes(wav_path.read_bytes())
            if self.is_neural or self._embedding_fn is not None:
                emb = self._extract_real_embedding(decoded)
            else:
                emb, _, _, _ = self._build_mock_embeddings(decoded, "navarro")
            if float(np.linalg.norm(emb)) > 1e-12:
                embs.append(emb)

        if not embs:
            raise ValueError("No valid embeddings extracted from real_wav_paths")

        centroid = _l2_normalize(np.mean(np.stack(embs, axis=0), axis=0))
        self._ref_embeddings["navarro"] = centroid
        if save_path is not None:
            out = Path(save_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            np.save(str(out), centroid)
        return centroid

    def _load_or_compute_navarro_centroid(self) -> Optional[np.ndarray]:
        """Load cached navarro_centroid.npy or compute from real Navarro segments if available."""
        candidate_dirs: list[Path] = []
        if self._reference_speakers_dir is not None:
            candidate_dirs.append(Path(self._reference_speakers_dir))
        candidate_dirs.extend(
            [
                Path(settings.reference_speakers_dir),
                Path(r"C:\TupiLingoNode2\reference_speakers"),
                Path(__file__).resolve().parents[2] / "data" / "dataset" / "real" / "navarro",
            ]
        )

        for base in candidate_dirs:
            centroid_file = base / "navarro_centroid.npy"
            if centroid_file.is_file():
                try:
                    arr = np.asarray(np.load(str(centroid_file)), dtype=np.float64).reshape(-1)
                    if float(np.linalg.norm(arr)) > 1e-12:
                        return _l2_normalize(arr)
                except Exception:
                    continue

        for base in candidate_dirs:
            if not base.is_dir():
                continue
            segs = sorted(base.glob("navarro_*.wav"))
            if not segs and base.name == "navarro":
                segs = sorted(base.glob("*.wav"))
            if segs:
                try:
                    return self.compute_navarro_centroid(segs)
                except Exception:
                    continue
        return None

    def _get_reference_speaker_embedding(
        self,
        speaker_id: str,
        manifest: Optional[dict[str, dict[str, Any]]] = None,
    ) -> np.ndarray:
        """Load, compute, and cache 192-D ECAPA embedding from a real studio reference WAV."""
        if speaker_id in self._ref_embeddings:
            return self._ref_embeddings[speaker_id]

        if speaker_id == "navarro":
            centroid = self._load_or_compute_navarro_centroid()
            if centroid is not None:
                self._ref_embeddings[speaker_id] = centroid
                return centroid

        spk_map = manifest if manifest is not None else _load_speaker_manifest_safe(self._reference_speakers_dir)
        wav_path: Optional[Path] = None
        if speaker_id in spk_map:
            entry = spk_map[speaker_id]
            base_dir = Path(entry.get("_dir") or settings.reference_speakers_dir)
            cand = base_dir / str(entry.get("file") or f"{speaker_id}.wav")
            if cand.is_file():
                wav_path = cand

        if wav_path is None:
            for base in (
                self._reference_speakers_dir,
                Path(settings.reference_speakers_dir),
                Path(r"C:\TupiLingoNode2\reference_speakers"),
            ):
                if base is not None:
                    cand = Path(base) / f"{speaker_id}.wav"
                    if cand.is_file():
                        wav_path = cand
                        break

        if wav_path is None or not wav_path.is_file():
            raise FileNotFoundError(
                f"Reference speaker WAV not found for {speaker_id!r} in {settings.reference_speakers_dir}."
            )

        decoded = decode_audio_bytes(wav_path.read_bytes())
        emb = self._extract_real_embedding(decoded)
        self._ref_embeddings[speaker_id] = emb
        return emb

    def _get_engine_centroid_embedding(
        self, engine_used: str, speaker_id: str, *, is_short: bool = False
    ) -> np.ndarray:
        """Compute and cache a multi-phrase 192-D ECAPA centroid for native-voice engines."""
        manifest = _load_speaker_manifest_safe(self._reference_speakers_dir)
        suffix = ":short" if is_short else ""
        if engine_used == "kokoro_ipa":
            voice_name = str(
                manifest.get(speaker_id, {}).get("kokoro_voice_pair")
                or ("pm_alex" if "_m_" in speaker_id.lower() else "pf_dora")
            )
            cache_key = f"kokoro_ipa:{voice_name}{suffix}"
        else:
            cache_key = f"mms_grn_direct{suffix}"

        if cache_key in self._engine_centroids:
            return self._engine_centroids[cache_key]

        if self._engine_registry is None:
            from voice_pipeline.data_plane.node2_engines import Node2EngineRegistry

            self._engine_registry = Node2EngineRegistry(reference_speakers_dir=self._reference_speakers_dir)

        phrases = _SHORT_CENTROID_WORDS if is_short else _CANONICAL_CENTROID_PHRASES
        embs: list[np.ndarray] = []
        for raw_phrase, ipa_phrase in phrases:
            res = self._engine_registry.synthesize(
                engine=engine_used,
                raw_text=raw_phrase,
                ipa_phonemes=ipa_phrase,
                speaker_id=speaker_id,
                variant="TUPI_CLASSICO",
                target_sample_rate=24000,
            )
            embs.append(
                self._extract_real_embedding(
                    DecodedAudio(
                        samples=res.audio.astype(np.float64),
                        sample_rate=res.sample_rate,
                        num_channels=1,
                        bits_per_sample=16,
                        raw_peak=float(np.max(np.abs(res.audio))),
                        audio_format="wav",
                    )
                )
            )
        centroid = _l2_normalize(np.mean(np.stack(embs, axis=0), axis=0))
        self._engine_centroids[cache_key] = centroid
        return centroid

    def _build_mock_embeddings(
        self, audio: DecodedAudio, speaker_id: str
    ) -> tuple[np.ndarray, np.ndarray, float, float]:
        """Build 192-D deterministic F0-RBF embeddings for TEST_MOCK offline validation."""
        measured_f0 = estimate_f0_yin(audio.samples, audio.sample_rate)
        expected_f0 = speaker_f0_hz(speaker_id)

        if measured_f0 <= 0.0:
            return np.zeros(EMBEDDING_DIM), _f0_rbf_vector(expected_f0, EMBEDDING_DIM), 0.0, expected_f0

        half_dim = EMBEDDING_DIM // 2
        w_a = float(np.sqrt(0.5))
        e_gen = np.concatenate([
            w_a * _f0_rbf_vector(measured_f0, half_dim, sigma_oct=0.11),
            w_a * _f0_rbf_vector(measured_f0, half_dim, sigma_oct=0.08),
        ])
        e_ref = np.concatenate([
            w_a * _f0_rbf_vector(expected_f0, half_dim, sigma_oct=0.11),
            w_a * _f0_rbf_vector(expected_f0, half_dim, sigma_oct=0.08),
        ])
        return _l2_normalize(e_gen), _l2_normalize(e_ref), measured_f0, expected_f0

    def verify(
        self,
        audio_bytes: bytes,
        speaker_id: str,
        decoded: Optional[DecodedAudio] = None,
        *,
        engine_used: Optional[str] = None,
    ) -> Gate4Result:
        """Verify 192-D ECAPA cosine speaker similarity >= settings.bunker_min_speaker_sim."""
        audio = decoded if decoded is not None else decode_audio_bytes(audio_bytes)
        expected_f0 = speaker_f0_hz(speaker_id)

        if self.is_neural:
            e_gen = self._extract_real_embedding(audio)
            if engine_used in ("mms_grn_direct", "kokoro_ipa"):
                e_full = self._get_engine_centroid_embedding(
                    engine_used, speaker_id, is_short=False
                )
                e_short = self._get_engine_centroid_embedding(
                    engine_used, speaker_id, is_short=True
                )
                sim_full = float(np.dot(e_gen, e_full))
                sim_short = float(np.dot(e_gen, e_short))
                e_ref = e_short if sim_short > sim_full else e_full
                ref_key = f"centroid:{engine_used}"
            else:
                e_ref = self._get_reference_speaker_embedding(speaker_id)
                ref_key = f"reference:{speaker_id}"
            measured_f0 = estimate_f0_yin(audio.samples, audio.sample_rate)
        else:
            e_gen, e_ref, measured_f0, expected_f0 = self._build_mock_embeddings(audio, speaker_id)
            ref_key = f"mock_f0:{speaker_id}"

        denom = float(np.linalg.norm(e_gen) * np.linalg.norm(e_ref))
        speaker_sim = (
            float(np.clip(np.dot(e_gen, e_ref) / denom, 0.0, 1.0)) if denom > 1e-12 else 0.0
        )
        passed = speaker_sim >= settings.bunker_min_speaker_sim

        reason = (
            f"Speaker cosine similarity {speaker_sim:.4f} >= {settings.bunker_min_speaker_sim} "
            f"[{ref_key}] (F0={measured_f0:.1f}Hz)"
            if passed
            else (
                f"Speaker mismatch [{ref_key}]: similarity {speaker_sim:.4f} < "
                f"{settings.bunker_min_speaker_sim} (F0={measured_f0:.1f}Hz vs {expected_f0:.1f}Hz)"
            )
        )
        return Gate4Result(
            passed=passed,
            speaker_sim=round(speaker_sim, 4),
            measured_f0_hz=round(measured_f0, 2),
            expected_f0_hz=round(expected_f0, 2),
            reason=reason,
            reference_key=ref_key,
        )


def compute_navarro_centroid(
    real_wav_paths: Sequence[Union[str, Path]],
    verifier: Optional[Gate4SpeakerVerifier] = None,
    save_path: Optional[Union[str, Path]] = None,
) -> np.ndarray:
    """Compute Prof. Navarro's L2-normalized multi-segment centroid embedding."""
    active_verifier = verifier if verifier is not None else Gate4SpeakerVerifier()
    return active_verifier.compute_navarro_centroid(real_wav_paths, save_path=save_path)

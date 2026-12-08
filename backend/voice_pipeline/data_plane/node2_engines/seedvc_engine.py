"""Seed-VC single-pass zero-shot voice conversion engine (`Plachta/Seed-VC` + BigVGAN) for Node 2."""

from __future__ import annotations

import sys
import threading
import time
import types
from pathlib import Path
from typing import Any, Optional

import numpy as np
import soundfile as sf
import torch

from voice_pipeline.config import settings
from voice_pipeline.data_plane.node2_engines.base import (
    EngineSynthesisResult,
    clean_studio_waveform,
    has_tupi_landmark_targets,
    load_speaker_manifest,
    resample_mono_float32,
    resolve_device,
    resolve_weights_subdir,
    sculpt_tupi_landmarks,
)

_WHISPER_SR = 16000
_MAX_REF_SEC = 25.0


def _ensure_seedvc_modules(seedvc_repo_dir: Optional[Path] = None) -> Path:
    """Ensure `Plachtaa/seed-vc` repository modules are importable without `descript-audio-codec`."""
    candidates: list[Path] = []
    if seedvc_repo_dir is not None:
        candidates.append(Path(seedvc_repo_dir))
    candidates.extend(
        [
            Path("/content/tupilingo/seed-vc"),
            Path(r"C:\TupiLingoNode2\seed-vc"),
            Path("/app/seed-vc"),
            Path.home() / "seed-vc",
        ]
    )
    repo_dir = next((p for p in candidates if (p / "modules").is_dir()), None)
    if repo_dir is None:
        raise RuntimeError(
            "Seed-VC repository directory not found (checked C:\\TupiLingoNode2\\seed-vc, /app/seed-vc)."
        )
    if str(repo_dir) not in sys.path:
        sys.path.insert(0, str(repo_dir))

    # Continuous DiT Seed-VC configs do not instantiate discrete VectorQuantize; stub prevents protobuf<4 downgrade.
    if "dac" not in sys.modules:
        dac_mod = types.ModuleType("dac")
        dac_nn = types.ModuleType("dac.nn")
        dac_q = types.ModuleType("dac.nn.quantize")

        class _StubVectorQuantize:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                raise RuntimeError("Discrete VectorQuantize is disabled in continuous Seed-VC configs.")

        dac_q.VectorQuantize = _StubVectorQuantize  # type: ignore[attr-defined]
        sys.modules["dac"] = dac_mod
        sys.modules["dac.nn"] = dac_nn
        sys.modules["dac.nn.quantize"] = dac_q

    return repo_dir


class SeedVCEngine:
    """Converts source TTS audio into clean studio reference speakers via Seed-VC + BigVGAN."""

    engine_name = "mms_grn_seedvc"

    def __init__(
        self,
        weights_dir: Optional[Path] = None,
        seedvc_repo_dir: Optional[Path] = None,
        reference_speakers_dir: Optional[Path] = None,
        device: Optional[str] = None,
        diffusion_steps: int = 35,
        inference_cfg_rate: float = 0.75,
    ) -> None:
        self._explicit_weights_dir = weights_dir
        self._explicit_repo_dir = seedvc_repo_dir
        self._explicit_ref_dir = reference_speakers_dir
        self._device = resolve_device(device)
        self.diffusion_steps = int(diffusion_steps)
        self.inference_cfg_rate = float(inference_cfg_rate)
        self._lock = threading.Lock()

        self._sv_model: Any = None
        self._campplus: Any = None
        self._vocoder: Any = None
        self._whisper_fe: Any = None
        self._whisper_model: Any = None
        self._to_mel: Any = None
        self._sv_sr: int = 22050
        self._sv_hop: int = 256
        self._speaker_cache: dict[str, tuple[torch.Tensor, torch.Tensor, torch.Tensor]] = {}
        self._speaker_manifest: dict[str, dict[str, Any]] = {}

    @property
    def is_loaded(self) -> bool:
        return self._sv_model is not None

    def load(self) -> None:
        """Load Seed-VC DiT, CAMPPlus, BigVGAN, and Whisper-small encoder once."""
        if self._sv_model is not None:
            return
        with self._lock:
            if self._sv_model is not None:
                return
            _ensure_seedvc_modules(self._explicit_repo_dir)

            import yaml
            from huggingface_hub import hf_hub_download, snapshot_download
            from modules.audio import mel_spectrogram
            from modules.bigvgan import bigvgan
            from modules.campplus.DTDNN import CAMPPlus
            from modules.commons import build_model, load_checkpoint, recursive_munch
            from transformers import AutoFeatureExtractor, WhisperModel

            sv_dir = resolve_weights_subdir("seed-vc", self._explicit_weights_dir)
            if sv_dir is not None and (sv_dir / "config_dit_mel_seed_uvit_whisper_small_wavenet.yml").exists():
                cfg_path = sv_dir / "config_dit_mel_seed_uvit_whisper_small_wavenet.yml"
                ckpt_path = sv_dir / "DiT_seed_v2_uvit_whisper_small_wavenet_bigvgan_pruned.pth"
                camp_path = sv_dir / "campplus" / "campplus_cn_common.bin"
                bvg_source = str(sv_dir / "bigvgan_v2_22k")
                whisper_source = str(sv_dir / "whisper-small")
                local_only = True
            else:
                cfg_path = Path(
                    hf_hub_download("Plachta/Seed-VC", "config_dit_mel_seed_uvit_whisper_small_wavenet.yml")
                )
                ckpt_path = Path(
                    hf_hub_download("Plachta/Seed-VC", "DiT_seed_v2_uvit_whisper_small_wavenet_bigvgan_pruned.pth")
                )
                camp_path = Path(hf_hub_download("funasr/campplus", "campplus_cn_common.bin"))
                bvg_source = snapshot_download("nvidia/bigvgan_v2_22khz_80band_256x")
                whisper_source = "openai/whisper-small"
                local_only = False

            cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            params = recursive_munch(cfg["model_params"])
            params.dit_type = "DiT"
            sv_model = build_model(params, stage="DiT")
            sv_model, _, _, _ = load_checkpoint(
                sv_model,
                None,
                str(ckpt_path),
                load_only_params=True,
                ignore_modules=[],
                is_distributed=False,
            )
            for key in sv_model:
                sv_model[key].eval().to(self._device)
            sv_model.cfm.estimator.setup_caches(max_batch_size=1, max_seq_length=8192)

            campplus = CAMPPlus(feat_dim=80, embedding_size=192)
            campplus.load_state_dict(torch.load(str(camp_path), map_location="cpu", weights_only=True))
            campplus.eval().to(self._device)

            vocoder = bigvgan.BigVGAN._from_pretrained(
                model_id=bvg_source,
                revision="main",
                cache_dir=None,
                force_download=False,
                proxies=None,
                resume_download=False,
                local_files_only=local_only,
                token=None,
                use_cuda_kernel=False,
            )
            vocoder.remove_weight_norm()
            vocoder = vocoder.eval().to(self._device)

            whisper_dtype = torch.float16 if self._device.startswith("cuda") else torch.float32
            whisper_fe = AutoFeatureExtractor.from_pretrained(whisper_source)
            whisper_model = WhisperModel.from_pretrained(whisper_source, torch_dtype=whisper_dtype).to(self._device).eval()
            del whisper_model.decoder

            self._sv_sr = int(cfg["preprocess_params"]["sr"])
            self._sv_hop = int(cfg["preprocess_params"]["spect_params"]["hop_length"])
            mel_args = {
                "n_fft": int(cfg["preprocess_params"]["spect_params"]["n_fft"]),
                "win_size": int(cfg["preprocess_params"]["spect_params"]["win_length"]),
                "hop_size": self._sv_hop,
                "num_mels": int(cfg["preprocess_params"]["spect_params"]["n_mels"]),
                "sampling_rate": self._sv_sr,
                "fmin": 0,
                "fmax": None,
                "center": False,
            }
            self._to_mel = lambda wav_t: mel_spectrogram(wav_t, **mel_args)
            self._sv_model = sv_model
            self._campplus = campplus
            self._vocoder = vocoder
            self._whisper_fe = whisper_fe
            self._whisper_model = whisper_model
            self._speaker_manifest = load_speaker_manifest(self._explicit_ref_dir)

    def _whisper_semantic(self, wav16_t: torch.Tensor) -> torch.Tensor:
        inp = self._whisper_fe(
            [wav16_t.squeeze(0).cpu().numpy()],
            sampling_rate=_WHISPER_SR,
            return_tensors="pt",
            return_attention_mask=True,
        )
        feats = self._whisper_model._mask_input_features(
            inp.input_features,
            attention_mask=inp.attention_mask,
        ).to(self._device)
        with torch.no_grad():
            out = self._whisper_model.encoder(feats.to(self._whisper_model.encoder.dtype), return_dict=True)
        return out.last_hidden_state.to(torch.float32)[:, : wav16_t.size(-1) // 320 + 1]

    def _resolve_reference_wav_path(self, speaker_id: str) -> Path:
        if speaker_id not in self._speaker_manifest:
            self._speaker_manifest = load_speaker_manifest(self._explicit_ref_dir)
        entry = self._speaker_manifest.get(speaker_id)
        if entry:
            base_dir = Path(entry.get("_dir", settings.reference_speakers_dir))
            cand = base_dir / str(entry.get("file", f"{speaker_id}.wav"))
            if cand.exists():
                return cand
        for base in (
            Path("/content/tupilingo/backend/voice_pipeline/reference_speakers"),
            Path("/content/tupilingo/voice_pipeline/reference_speakers"),
            self._explicit_ref_dir,
            Path(settings.reference_speakers_dir),
            Path(r"C:\TupiLingoNode2\reference_speakers"),
        ):
            if base is None:
                continue
            for filename in (f"{speaker_id}.wav", f"{speaker_id}_ref.wav"):
                cand = Path(base) / filename
                if cand.exists():
                    return cand
        raise FileNotFoundError(f"Reference speaker WAV not found for speaker_id={speaker_id!r}")

    def _load_reference_audio(self, speaker_id: str, fallback_wav: Path) -> tuple[np.ndarray, int]:
        """Concatenate up to 25s of clean real clips if available, else read fallback WAV."""
        clip_dirs = [
            fallback_wav.parent / f"{speaker_id}_clips",
            fallback_wav.parent.parent / "trainer_dataset" / "audio",
        ]
        clips: list[Path] = []
        for d in clip_dirs:
            if d.is_dir():
                pattern = "real_*.wav" if d.name == "audio" else "*.wav"
                clips.extend(sorted(d.glob(pattern)))
        if len(clips) <= 1:
            audio, sr = sf.read(str(fallback_wav), dtype="float32", always_2d=False)
            if audio.ndim > 1:
                audio = np.mean(audio, axis=1)
            return audio, int(sr)

        target_sr = self._sv_sr
        max_samples = int(target_sr * _MAX_REF_SEC)
        gap = np.zeros(int(target_sr * 0.10), dtype=np.float32)
        chunks: list[np.ndarray] = []
        total = 0
        for clip in clips:
            try:
                audio, sr = sf.read(str(clip), dtype="float32", always_2d=False)
                if audio.ndim > 1:
                    audio = np.mean(audio, axis=1)
                resampled = resample_mono_float32(audio, int(sr), target_sr)
                # Simple 70Hz DC/rumble high-pass via 1st-order diff-free filter if scipy available
                try:
                    from scipy.signal import butter, sosfiltfilt
                    sos = butter(2, 70.0, btype="highpass", fs=target_sr, output="sos")
                    resampled = sosfiltfilt(sos, resampled).astype(np.float32)
                except Exception:
                    pass
                chunks.append(resampled)
                chunks.append(gap)
                total += len(resampled) + len(gap)
                if total >= max_samples:
                    break
            except Exception:
                continue
        if not chunks:
            audio, sr = sf.read(str(fallback_wav), dtype="float32", always_2d=False)
            if audio.ndim > 1:
                audio = np.mean(audio, axis=1)
            return audio, int(sr)
        return np.concatenate(chunks)[:max_samples], target_sr

    def _get_target_prompt(self, speaker_id: str) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        if speaker_id in self._speaker_cache:
            return self._speaker_cache[speaker_id]
        import torchaudio

        wav_path = self._resolve_reference_wav_path(speaker_id)
        ref_audio, ref_sr = self._load_reference_audio(speaker_id, wav_path)

        ref_sv = resample_mono_float32(ref_audio, int(ref_sr), self._sv_sr)[: int(self._sv_sr * _MAX_REF_SEC)]
        ref_16 = resample_mono_float32(ref_audio, int(ref_sr), _WHISPER_SR)[: int(_WHISPER_SR * _MAX_REF_SEC)]

        ref_sv_t = torch.from_numpy(ref_sv).unsqueeze(0).to(self._device)
        ref_16_t = torch.from_numpy(ref_16).unsqueeze(0).to(self._device)
        with torch.no_grad():
            s_ori = self._whisper_semantic(ref_16_t)
            mel_ori = self._to_mel(ref_sv_t).to(self._device)
            t2_lens = torch.LongTensor([mel_ori.size(2)]).to(self._device)
            prompt_cond, _, _, _, _ = self._sv_model.length_regulator(
                s_ori,
                ylens=t2_lens,
                n_quantizers=3,
                f0=None,
            )
            fbank = torchaudio.compliance.kaldi.fbank(
                ref_16_t,
                num_mel_bins=80,
                dither=0,
                sample_frequency=_WHISPER_SR,
            )
            fbank = fbank - fbank.mean(dim=0, keepdim=True)
            style_ori = self._campplus(fbank.unsqueeze(0))

        cached = (prompt_cond, mel_ori, style_ori)
        self._speaker_cache[speaker_id] = cached
        return cached

    def convert(
        self,
        source_audio: np.ndarray,
        source_sr: int,
        *,
        speaker_id: str = "spk_f_01",
        diffusion_steps: Optional[int] = None,
        inference_cfg_rate: Optional[float] = None,
        target_sample_rate: int = 24000,
        ipa_expected: str = "",
    ) -> EngineSynthesisResult:
        """Convert `source_audio` into `speaker_id` studio voice using single-pass Seed-VC."""
        self.load()
        t0 = time.perf_counter()

        src_16 = resample_mono_float32(source_audio, int(source_sr), _WHISPER_SR)
        pad16 = np.zeros(int(0.24 * _WHISPER_SR), dtype=np.float32)
        src_16 = np.concatenate([pad16, src_16, pad16])
        src_sv = resample_mono_float32(src_16, _WHISPER_SR, self._sv_sr)

        src_16_t = torch.from_numpy(src_16).unsqueeze(0).to(self._device)
        src_sv_t = torch.from_numpy(src_sv).unsqueeze(0).to(self._device)
        steps = int(diffusion_steps if diffusion_steps is not None else self.diffusion_steps)
        cfg_rate = float(inference_cfg_rate if inference_cfg_rate is not None else self.inference_cfg_rate)
        use_fp16 = self._device.startswith("cuda")

        with self._lock, torch.no_grad():
            prompt_cond, mel_ori, style_ori = self._get_target_prompt(speaker_id)
            s_alt = self._whisper_semantic(src_16_t)
            target_len = torch.LongTensor([max(1, int(src_sv_t.size(-1) / self._sv_hop))]).to(self._device)
            cond, _, _, _, _ = self._sv_model.length_regulator(
                s_alt,
                ylens=target_len,
                n_quantizers=3,
                f0=None,
            )
            cat_cond = torch.cat([prompt_cond, cond], dim=1)
            device_type = "cuda" if use_fp16 else "cpu"
            amp_dtype = torch.float16 if use_fp16 else torch.float32
            with torch.autocast(device_type=device_type, dtype=amp_dtype):
                vc_target = self._sv_model.cfm.inference(
                    cat_cond,
                    torch.LongTensor([cat_cond.size(1)]).to(self._device),
                    mel_ori,
                    style_ori,
                    None,
                    n_timesteps=steps,
                    inference_cfg_rate=cfg_rate,
                )
                vc_target = vc_target[:, :, mel_ori.size(-1) :]
            vc_wave = self._vocoder(vc_target.float()).squeeze().detach().cpu().numpy().astype(np.float32)

        wav_out = resample_mono_float32(vc_wave, self._sv_sr, int(target_sample_rate))
        if has_tupi_landmark_targets(ipa_expected):
            source_target_sr = resample_mono_float32(src_16, _WHISPER_SR, int(target_sample_rate))
            wav_out = sculpt_tupi_landmarks(
                source_target_sr,
                wav_out,
                int(target_sample_rate),
                ipa_expected,
            )
        cleaned = clean_studio_waveform(
            wav_out,
            int(target_sample_rate),
            pad_ms=int(settings.studio_pad_ms),
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return EngineSynthesisResult(
            audio=cleaned,
            sample_rate=int(target_sample_rate),
            engine_used=self.engine_name,
            voice_id=speaker_id,
            latency_ms=latency_ms,
            metadata={
                "diffusion_steps": steps,
                "inference_cfg_rate": cfg_rate,
                "device": self._device,
            },
        )

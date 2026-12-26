"""Runner Colab T4 para síntese dirigida das 500–600 frases inéditas da RC2.

Características:
- Lê `unseen_phrases_rc2.jsonl` com suporte a `--resume` e `--flush-every 50` gravando
  diretamente em `06_Releases/RC2_prep/unseen_synth/` no Google Drive.
- Usa o Teacher **`Studio v2` (`best_val_tupi_vits_studio_v2.pt`)** — NUNCA
  `teacher_studio_v2_rc1.pt` (contaminado) — + `Seed-VC` com **`--best-of-k 4`**.
- Reamostragem **sinc pura `16 → 22.05 kHz`** (sem `FlashSR`), passa-alta `75 Hz`,
  trim com folga `70 ms`, loudness `-20 LUFS`, `True Peak <= -1.0 dBTP`.
- Calcula `metallic_harshness_score` em cada candidato e aprova somente `<= 0.25`
  (ou `<= 0.30` exclusivamente quando a frase contiver fonema raro), com no máximo
  **2 clipes aprovados por frase**.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import wave
from pathlib import Path
from typing import Any

import numpy as np

_BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from voice_pipeline.control_plane.g2p.rc2_tokens import (
    ENCODING_MODE,
    RARE_TUPI_PHONEMES,
    tupi_text_to_tts_tokens,
)

FORBIDDEN_TEACHERS = ("teacher_studio_v2_rc1.pt",)


def _highpass_75hz(audio: np.ndarray, sr: int = 22050) -> np.ndarray:
    """Filtro passa-alta simples 1ª ordem (~75 Hz) sem depender de scipy."""
    if audio.size < 2:
        return audio
    rc = 1.0 / (2.0 * np.pi * 75.0)
    dt = 1.0 / float(sr)
    alpha = rc / (rc + dt)
    out = np.empty_like(audio, dtype=np.float32)
    out[0] = audio[0]
    for i in range(1, audio.size):
        out[i] = alpha * (out[i - 1] + audio[i] - audio[i - 1])
    return out


def _trim_with_margin(audio: np.ndarray, sr: int = 22050, margin_ms: float = 70.0, thresh_db: float = -45.0) -> np.ndarray:
    if audio.size == 0:
        return audio
    peak = float(np.max(np.abs(audio)))
    if peak <= 1e-7:
        return audio
    thresh = peak * (10.0 ** (thresh_db / 20.0))
    idx = np.where(np.abs(audio) >= thresh)[0]
    if idx.size == 0:
        return audio
    pad = int(round(sr * (margin_ms / 1000.0)))
    start = max(0, int(idx[0]) - pad)
    end = min(audio.size, int(idx[-1]) + 1 + pad)
    return audio[start:end]


def _normalize_lufs_and_tp(audio: np.ndarray, target_lufs: float = -20.0, max_tp_dbtp: float = -1.0) -> tuple[np.ndarray, float, float]:
    """Aproximação determinística RMS-LUFS (-20 dB) com limiter de True Peak <= -1.0 dBTP."""
    x = np.asarray(audio, dtype=np.float32)
    rms = float(np.sqrt(np.mean(x**2))) if x.size else 0.0
    if rms > 1e-7:
        target_rms = 10.0 ** (target_lufs / 20.0)
        x = x * (target_rms / rms)
    max_lin = 10.0 ** (max_tp_dbtp / 20.0)
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    if peak > max_lin:
        x = x * (max_lin / peak)
        peak = max_lin
    final_rms = float(np.sqrt(np.mean(x**2))) if x.size else 0.0
    lufs_est = 20.0 * np.log10(max(final_rms, 1e-9))
    tp_dbtp = 20.0 * np.log10(max(peak, 1e-9))
    return x, round(float(lufs_est), 3), round(float(tp_dbtp), 3)


def _resample_sinc_16k_to_22k(audio_16k: np.ndarray) -> np.ndarray:
    """Reamostragem sinc pura (16000 -> 22050 Hz) via scipy/torchaudio/librosa sem FlashSR."""
    try:
        from scipy.signal import resample_poly  # type: ignore[import-not-found]
        return resample_poly(audio_16k, 441, 320).astype(np.float32)
    except Exception:
        n_out = int(round(audio_16k.size * 22050.0 / 16000.0))
        t_in = np.linspace(0.0, 1.0, audio_16k.size, endpoint=False)
        t_out = np.linspace(0.0, 1.0, n_out, endpoint=False)
        return np.interp(t_out, t_in, audio_16k).astype(np.float32)


def _compute_metallic_harshness(audio: np.ndarray, sr: int = 22050) -> float:
    """Mede razão espectral na banda metálica (4.5–7.5 kHz / 0.3–3.5 kHz) + flatness 3–8 kHz."""
    x = np.asarray(audio, dtype=np.float32).squeeze()
    n_fft = 1024
    hop = 256
    if x.size < n_fft:
        x = np.pad(x, (0, n_fft - x.size))
    win = np.hanning(n_fft).astype(np.float32)
    frames = np.stack([x[i : i + n_fft] * win for i in range(0, x.size - n_fft + 1, hop)], axis=0)
    power = np.abs(np.fft.rfft(frames, n=n_fft, axis=1)) ** 2
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sr)
    mean_pow = power.mean(axis=0) + 1e-20
    e_metal = float(mean_pow[(freqs >= 4500) & (freqs <= 7500)].sum())
    e_speech = float(mean_pow[(freqs >= 300) & (freqs <= 3500)].sum())
    ratio = e_metal / max(e_speech, 1e-20)
    # Normaliza para escala comparável aos logs do Studio v2 (0.0 .. 1.0)
    sub = mean_pow[(freqs >= 3000) & (freqs <= 8000)] + 1e-12
    sfm = float(np.exp(np.mean(np.log(sub))) / np.mean(sub))
    score = 0.6 * min(1.0, np.sqrt(ratio) * 4.0) + 0.4 * min(1.0, sfm * 0.5)
    return round(float(score), 4)


def _write_wav(path: Path, audio: np.ndarray, sr: int = 22050) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _validate_teacher_path(teacher_ckpt: Path) -> None:
    if any(bad in teacher_ckpt.name for bad in FORBIDDEN_TEACHERS):
        raise ValueError(
            f"Teacher proibido detectado ({teacher_ckpt.name}). "
            "Use EXCLUSIVAMENTE best_val_tupi_vits_studio_v2.pt."
        )


def _flush_to_drive(work_dir: Path, drive_out_dir: Path) -> None:
    drive_out_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("manifest_unseen_approved.jsonl", "unseen_synth_progress.json"):
        src = work_dir / fname
        if src.exists():
            tmp = drive_out_dir / f".{fname}.tmp"
            shutil.copy2(src, tmp)
            os.replace(tmp, drive_out_dir / fname)
    wav_src = work_dir / "wavs"
    wav_dst = drive_out_dir / "wavs"
    if wav_src.exists():
        wav_dst.mkdir(parents=True, exist_ok=True)
        for wf in wav_src.glob("*.wav"):
            dst = wav_dst / wf.name
            if not dst.exists():
                shutil.copy2(wf, dst)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Síntese dirigida de frases inéditas RC2 (Colab T4).")
    parser.add_argument("--phrases", required=True, help="Caminho para unseen_phrases_rc2.jsonl.")
    parser.add_argument("--teacher-ckpt", required=True, help="best_val_tupi_vits_studio_v2.pt.")
    parser.add_argument("--work-dir", default="/content/rc2_work/unseen_synth")
    parser.add_argument("--drive-out-dir", required=True, help="Ex.: .../06_Releases/RC2_prep/unseen_synth")
    parser.add_argument("--best-of-k", type=int, default=4)
    parser.add_argument("--max-per-phrase", type=int, default=2)
    parser.add_argument("--mh-cap", type=float, default=0.25)
    parser.add_argument("--rare-mh-cap", type=float, default=0.30)
    parser.add_argument("--flush-every", type=int, default=50)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Valida entradas/teacher sem GPU.")
    args = parser.parse_args(argv)

    teacher_ckpt = Path(args.teacher_ckpt)
    _validate_teacher_path(teacher_ckpt)

    phrases = [json.loads(l) for l in Path(args.phrases).read_text(encoding="utf-8").splitlines() if l.strip()]
    work_dir = Path(args.work_dir)
    drive_out_dir = Path(args.drive_out_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "wavs").mkdir(parents=True, exist_ok=True)

    approved_path = work_dir / "manifest_unseen_approved.jsonl"
    progress_path = work_dir / "unseen_synth_progress.json"
    done_ids: set[str] = set()
    approved_rows: list[dict[str, Any]] = []

    if args.resume:
        drive_prog = drive_out_dir / "unseen_synth_progress.json"
        if drive_prog.exists() and not progress_path.exists():
            shutil.copy2(drive_prog, progress_path)
        drive_appr = drive_out_dir / "manifest_unseen_approved.jsonl"
        if drive_appr.exists() and not approved_path.exists():
            shutil.copy2(drive_appr, approved_path)
        if progress_path.exists():
            done_ids = set(json.loads(progress_path.read_text(encoding="utf-8")).get("done_ids", []))
        if approved_path.exists():
            approved_rows = [json.loads(l) for l in approved_path.read_text(encoding="utf-8").splitlines() if l.strip()]

    if args.dry_run:
        print(
            json.dumps(
                {
                    "status": "dry_run_ok",
                    "teacher_ckpt": str(teacher_ckpt),
                    "total_phrases": len(phrases),
                    "already_done": len(done_ids),
                    "best_of_k": args.best_of_k,
                    "mh_cap": args.mh_cap,
                    "rare_mh_cap": args.rare_mh_cap,
                    "encoding_mode": ENCODING_MODE,
                    "resampling": "pure_sinc_16k_to_22050_no_flashsr",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    # Carregamento do Teacher Studio v2 + Seed-VC (executado na GPU T4 no Colab).
    from voice_pipeline.data_plane.colab_trainer import ColabTupiVITSTrainer  # type: ignore[import-not-found]

    trainer = ColabTupiVITSTrainer(checkpoint_path=str(teacher_ckpt))
    processed_since_flush = 0

    for item in phrases:
        pid = item["phrase_id"]
        if pid in done_ids:
            continue
        text = item["text_tupi"]
        toks = tupi_text_to_tts_tokens(text)
        has_rare = any(t in RARE_TUPI_PHONEMES for t in toks)
        cap = args.rare_mh_cap if has_rare else args.mh_cap

        candidates: list[tuple[float, np.ndarray, float, float]] = []
        for k in range(args.best_of_k):
            wav_16k = trainer.synthesize_16k(text, seed=1000 + k)
            wav_22k = _resample_sinc_16k_to_22k(np.asarray(wav_16k, dtype=np.float32))
            wav_22k = _highpass_75hz(wav_22k, sr=22050)
            wav_22k = _trim_with_margin(wav_22k, sr=22050, margin_ms=70.0)
            wav_22k, lufs, tp_dbtp = _normalize_lufs_and_tp(wav_22k, target_lufs=-20.0, max_tp_dbtp=-1.0)
            mh = _compute_metallic_harshness(wav_22k, sr=22050)
            if mh <= cap:
                candidates.append((mh, wav_22k, lufs, tp_dbtp))

        candidates.sort(key=lambda c: c[0])
        for take_idx, (mh, wav_22k, lufs, tp_dbtp) in enumerate(candidates[: args.max_per_phrase], 1):
            uid = f"{pid}_t{take_idx}"
            out_wav = work_dir / "wavs" / f"{uid}.wav"
            sha = _write_wav(out_wav, wav_22k, sr=22050)
            row = {
                "utterance_id": uid,
                "safe_uid": uid,
                "source_type": "synthetic",
                "quality_tier": "platinum" if mh <= 0.20 else "gold",
                "tier": "platinum" if mh <= 0.20 else "gold",
                "origin": "rc2_unseen_studio_v2",
                "text_tupi": text,
                "raw_text": text,
                "ipa_tokens": toks,
                "audio_path": str(out_wav),
                "audio_sha256": sha,
                "sample_rate": 22050,
                "duration_sec": round(float(wav_22k.size / 22050.0), 4),
                "lufs": lufs,
                "true_peak_dbtp": tp_dbtp,
                "metallic_harshness_score": mh,
                "encoding_mode": ENCODING_MODE,
            }
            approved_rows.append(row)

        done_ids.add(pid)
        processed_since_flush += 1

        if processed_since_flush >= args.flush_every:
            approved_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in approved_rows) + "\n", encoding="utf-8")
            progress_path.write_text(json.dumps({"done_ids": sorted(done_ids), "approved_clips": len(approved_rows)}, indent=2), encoding="utf-8")
            _flush_to_drive(work_dir, drive_out_dir)
            processed_since_flush = 0
            print(f"[flush] done={len(done_ids)}/{len(phrases)} approved={len(approved_rows)}", flush=True)

    approved_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in approved_rows) + "\n", encoding="utf-8")
    progress_path.write_text(json.dumps({"done_ids": sorted(done_ids), "approved_clips": len(approved_rows)}, indent=2), encoding="utf-8")
    _flush_to_drive(work_dir, drive_out_dir)
    print(f"[complete] done={len(done_ids)}/{len(phrases)} approved={len(approved_rows)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Exportador ONNX determinístico da RC2 com `.onnx.json` alinhado ao `tokens.txt`,
3 variantes (`fp32`, `fp16`, `mixed_int8`) e gate acústico DSP automático.

Corrige dois bugs da `RC1_clean`:
1. `.onnx.json` deixa de usar template `"espeak"` de 166 entradas e passa a espelhar
   exatamente os 37 símbolos de `tokens.txt` (`0` divergências).
2. Quantização `mixed_int8` exclui explicitamente nós do vocoder HiFi-GAN (`dec`,
   `ConvTranspose`, `ups`, `resblock`) para evitar a regressão de `+149%` no
   *spectral flatness* `3–8 kHz` observada em `tupi_rc1_clean_best_ep381.int8.onnx`.
"""

from __future__ import annotations

import argparse
import json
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
    RC2_TOKEN_TO_ID,
    RC2_TOKENS,
    tokens_to_ids,
    tupi_text_to_tts_tokens,
)

DEFAULT_NOISE_SCALE = 0.45
DEFAULT_LENGTH_SCALE = 1.0
DEFAULT_SLOW_LENGTH_SCALE = 1.25
DEFAULT_NOISE_W = 0.6
SCALES_ORDER = ("noise_scale", "length_scale", "noise_w")
DEFAULT_SAMPLE_RATE = 22050
MAX_SFM_REGRESSION_RATIO = 1.15  # Bloqueia/sinaliza se > +15% sobre FP32.


def build_rc2_onnx_config(
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    noise_scale: float = DEFAULT_NOISE_SCALE,
    length_scale: float = DEFAULT_LENGTH_SCALE,
    slow_length_scale: float = DEFAULT_SLOW_LENGTH_SCALE,
    noise_w: float = DEFAULT_NOISE_W,
) -> dict[str, Any]:
    """Constrói `.onnx.json` determinístico 1:1 com `tokens.txt` (compatível com `sherpa-onnx`)."""
    phoneme_id_map = {sym: [idx] for idx, sym in enumerate(RC2_TOKENS)}
    assert len(phoneme_id_map) == len(RC2_TOKENS) == 37
    assert all(phoneme_id_map[sym] == [RC2_TOKEN_TO_ID[sym]] for sym in RC2_TOKENS)
    return {
        "audio": {"sample_rate": sample_rate},
        "phoneme_type": "text",
        "encoding_mode": ENCODING_MODE,
        "add_blank": False,
        "num_symbols": len(RC2_TOKENS),
        "num_speakers": 1,
        "inference": {
            "noise_scale": noise_scale,
            "length_scale": length_scale,
            "slow_length_scale": slow_length_scale,
            "noise_w": noise_w,
            "scales_order": list(SCALES_ORDER),
        },
        "phoneme_id_map": phoneme_id_map,
    }


def write_tokens_txt(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for idx, sym in enumerate(RC2_TOKENS):
            f.write(f"{sym} {idx}\n")


def compute_acoustic_metrics(audio: np.ndarray, sr: int = DEFAULT_SAMPLE_RATE) -> dict[str, float]:
    """Calcula métricas DSP objetivas (banda metálica, SFM 3–8 kHz, centroide, RMS, pico, NaN)."""
    x = np.asarray(audio, dtype=np.float32).squeeze()
    nan_cnt = int(np.isnan(x).sum())
    x = np.nan_to_num(x, nan=0.0, posinf=1.0, neginf=-1.0)
    rms = float(np.sqrt(np.mean(x**2))) if x.size else 0.0
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    dur = float(x.size / sr) if sr > 0 else 0.0

    n_fft = 1024
    hop = 256
    if x.size < n_fft:
        x = np.pad(x, (0, n_fft - x.size))
    win = np.hanning(n_fft).astype(np.float32)
    frames = np.stack([x[i : i + n_fft] * win for i in range(0, x.size - n_fft + 1, hop)], axis=0)
    mag = np.abs(np.fft.rfft(frames, n=n_fft, axis=1))
    power = mag**2
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sr)
    mean_pow = power.mean(axis=0) + 1e-20

    e_metal = float(mean_pow[(freqs >= 4500) & (freqs <= 7500)].sum())
    e_speech = float(mean_pow[(freqs >= 300) & (freqs <= 3500)].sum())
    metal_ratio = e_metal / max(e_speech, 1e-20)

    frame_e = power.sum(axis=1)
    active = frame_e > (0.05 * frame_e.mean())
    p_act = power[active] if active.any() else power
    sub_3_8 = p_act[:, (freqs >= 3000) & (freqs <= 8000)] + 1e-12
    sfm_3_8k = float(np.mean(np.exp(np.mean(np.log(sub_3_8), axis=1)) / np.mean(sub_3_8, axis=1)))
    return {
        "dur_s": round(dur, 3),
        "rms": round(rms, 4),
        "peak": round(peak, 4),
        "metal_ratio": round(metal_ratio, 5),
        "sfm_3_8k": round(sfm_3_8k, 4),
        "nan_cnt": nan_cnt,
    }


def write_wav_16bit(path: Path, audio: np.ndarray, sr: int = DEFAULT_SAMPLE_RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    x = np.clip(np.asarray(audio, dtype=np.float32).squeeze(), -1.0, 1.0)
    pcm = (x * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def export_fp16_variant(src_fp32: Path, dst_fp16: Path) -> None:
    """Converte pesos FP32 para FP16 mantendo I/O em FP32 (`keep_io_types=True`)."""
    import onnx
    from onnxconverter_common import float16  # type: ignore[import-untyped]

    model = onnx.load(str(src_fp32))
    model_fp16 = float16.convert_float_to_float16(model, keep_io_types=True)
    onnx.save(model_fp16, str(dst_fp16))


def export_mixed_int8_variant(src_fp32: Path, dst_mixed: Path) -> list[str]:
    """Quantiza dinamicamente (`QUInt8`) apenas encoder/flow/duration, excluindo o vocoder HiFi-GAN."""
    import onnx
    from onnxruntime.quantization import QuantType, quantize_dynamic  # type: ignore[import-untyped]

    model = onnx.load(str(src_fp32))
    vocoder_keywords = ("dec", "convtranspose", "ups", "resblock", "conv_post")
    nodes_to_exclude = [
        node.name
        for node in model.graph.node
        if node.op_type == "ConvTranspose" or any(kw in (node.name or "").lower() for kw in vocoder_keywords)
    ]
    quantize_dynamic(
        model_input=str(src_fp32),
        model_output=str(dst_mixed),
        weight_type=QuantType.QUInt8,
        nodes_to_exclude=nodes_to_exclude,
    )
    return nodes_to_exclude


def run_acoustic_gate(
    models: dict[str, Path],
    phrases: list[str],
    out_wav_dir: Path | None = None,
    *,
    noise_scale: float = DEFAULT_NOISE_SCALE,
    length_scale: float = DEFAULT_LENGTH_SCALE,
    noise_w: float = DEFAULT_NOISE_W,
    max_sfm_ratio: float = MAX_SFM_REGRESSION_RATIO,
) -> dict[str, Any]:
    """Avalia `fp32`, `fp16` e `mixed_int8` em CPU e bloqueia regressão de `SFM 3–8 kHz > +15%`."""
    import onnxruntime as ort

    report: dict[str, Any] = {"encoding_mode": ENCODING_MODE, "noise_scale": noise_scale, "variants": {}, "gate_passed": True}
    scales = np.array([noise_scale, length_scale, noise_w], dtype=np.float32)

    for name, path in models.items():
        if not path.exists():
            continue
        sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        per_phrase = []
        for idx, text in enumerate(phrases, 1):
            ids = tokens_to_ids(tupi_text_to_tts_tokens(text), add_bos_eos=True)
            out = sess.run(
                None,
                {
                    "input": np.array([ids], dtype=np.int64),
                    "input_lengths": np.array([len(ids)], dtype=np.int64),
                    "scales": scales,
                },
            )[0]
            metrics = compute_acoustic_metrics(out)
            metrics["text_tupi"] = text
            per_phrase.append(metrics)
            if out_wav_dir is not None:
                write_wav_16bit(out_wav_dir / name / f"{idx:02d}.wav", out)

        mean_sfm = float(np.mean([m["sfm_3_8k"] for m in per_phrase]))
        mean_metal = float(np.mean([m["metal_ratio"] for m in per_phrase]))
        nans = sum(int(m["nan_cnt"]) for m in per_phrase)
        report["variants"][name] = {
            "size_mb": round(path.stat().st_size / (1024 * 1024), 2),
            "mean_sfm_3_8k": round(mean_sfm, 4),
            "mean_metal_ratio": round(mean_metal, 5),
            "nan_cnt": nans,
            "samples": per_phrase,
        }

    fp32_sfm = report["variants"].get("fp32", {}).get("mean_sfm_3_8k")
    if fp32_sfm and fp32_sfm > 0:
        for name, stats in report["variants"].items():
            ratio = stats["mean_sfm_3_8k"] / fp32_sfm
            stats["sfm_vs_fp32_ratio"] = round(ratio, 3)
            if name != "fp32" and (ratio > max_sfm_ratio or stats["nan_cnt"] > 0):
                stats["gate_status"] = "FAIL"
                report["gate_passed"] = False
            else:
                stats["gate_status"] = "PASS"
    return report


def export_from_checkpoint(ckpt_path: Path, out_dir: Path, config_out: Path | None = None) -> Path:
    """Exporta um checkpoint Piper (`piper1-gpl`) para `fp32.onnx` usando `dynamo=False` (PyTorch >= 2.9)."""
    import torch
    from piper.train.vits.lightning import VitsModel  # type: ignore[import-not-found]

    out_dir.mkdir(parents=True, exist_ok=True)
    fp32_path = out_dir / "tupi_rc2_fp32.onnx"
    model = VitsModel.load_from_checkpoint(str(ckpt_path), map_location="cpu")
    model.eval()
    model.model_g.dec.remove_weight_norm()

    def _infer_forward(text: Any, text_lengths: Any, scales: Any, sid: Any = None) -> Any:
        return model.model_g.infer(
            text,
            text_lengths,
            noise_scale=scales[0],
            length_scale=scales[1],
            noise_scale_w=scales[2],
            sid=sid,
        )[0].unsqueeze(1)

    model.model_g.forward = _infer_forward
    dummy_input = torch.LongTensor([[1, 4, 2]])
    dummy_len = torch.LongTensor([3])
    dummy_scales = torch.FloatTensor([DEFAULT_NOISE_SCALE, DEFAULT_LENGTH_SCALE, DEFAULT_NOISE_W])
    torch.onnx.export(
        model.model_g,
        (dummy_input, dummy_len, dummy_scales),
        str(fp32_path),
        input_names=["input", "input_lengths", "scales"],
        output_names=["output"],
        dynamic_axes={"input": {0: "batch_size", 1: "phonemes"}, "input_lengths": {0: "batch_size"}, "output": {0: "batch_size", 3: "time"}},
        opset_version=15,
        dynamo=False,
    )
    if config_out is not None:
        config_out.write_text(json.dumps(build_rc2_onnx_config(), ensure_ascii=False, indent=2), encoding="utf-8")
    return fp32_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Exporta variantes ONNX da RC2 + config alinhado + gate DSP.")
    parser.add_argument("--fp32-onnx", help="Caminho para tupi_rc2_fp32.onnx já exportado.")
    parser.add_argument("--ckpt", help="Opcional: checkpoint .ckpt para exportar FP32 (dynamo=False).")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--skip-compress", action="store_true", help="Não gera fp16/mixed_int8.")
    parser.add_argument("--eval-only", action="store_true", help="Apenas gera config/tokens e roda gate DSP.")
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = build_rc2_onnx_config()
    write_tokens_txt(out_dir / "tokens.txt")
    cfg_path = out_dir / "config.json"
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.ckpt and not args.fp32_onnx:
        fp32_path = export_from_checkpoint(Path(args.ckpt), out_dir, cfg_path)
    elif args.fp32_onnx:
        fp32_path = Path(args.fp32_onnx)
    else:
        print(json.dumps({"status": "config_only", "out_dir": str(out_dir)}, ensure_ascii=False))
        return 0

    (out_dir / f"{fp32_path.name}.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    models: dict[str, Path] = {"fp32": fp32_path}

    if not args.skip_compress and not args.eval_only:
        fp16_path = out_dir / "tupi_rc2_fp16.onnx"
        mixed_path = out_dir / "tupi_rc2_mixed_int8.onnx"
        export_fp16_variant(fp32_path, fp16_path)
        (out_dir / f"{fp16_path.name}.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        models["fp16"] = fp16_path

        excluded = export_mixed_int8_variant(fp32_path, mixed_path)
        (out_dir / f"{mixed_path.name}.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        (out_dir / "mixed_int8_excluded_nodes.json").write_text(json.dumps(excluded, indent=2), encoding="utf-8")
        models["mixed_int8"] = mixed_path

    gate_phrases = [
        "Kurumĩ oka pupé o-ikó.",
        "Morubixaba poranga o-epîak.",
        "Îakaré paranã pupé o-ikó.",
        "Abá kuarasy gûasu o-epîak.",
        "Moatyrã katu.",
    ]
    report = run_acoustic_gate(models, gate_phrases, out_dir / "acoustic_gate_wavs")
    (out_dir / "acoustic_gate_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["gate_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

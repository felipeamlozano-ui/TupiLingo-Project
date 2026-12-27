"""Empacotador offline dos voice packs RC2, manifesto consolidado e relatório A/B HTML.

Restrições de runtime:
- Somente stdlib + ``numpy`` (zero ``torch`` / ``onnxruntime`` / ``scipy``).
- Valida o contrato RC2 (37 símbolos idênticos a ``RC2_TOKENS``, ``bos_eos_nopad``,
  ``add_blank=False``, ``22050 Hz``, ``noise_scale=0.45``, ``length_scale=1.0``,
  ``noise_w=0.6``) antes de gerar qualquer ``.zip``.
- Protege criação e extração de ``.zip`` contra path traversal e symlinks.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import math
import re
import stat
import sys
import wave
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

import numpy as np

_BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from voice_pipeline.control_plane.g2p.rc2_tokens import (
    ENCODING_MODE,
    RC2_TOKEN_TO_ID,
    RC2_TOKENS,
)
from voice_pipeline.scripts.export_rc2_onnx import (
    DEFAULT_LENGTH_SCALE,
    DEFAULT_NOISE_SCALE,
    DEFAULT_NOISE_W,
    DEFAULT_SAMPLE_RATE,
    MAX_SFM_REGRESSION_RATIO,
    compute_acoustic_metrics,
)

SCALES_ORDER: tuple[str, str, str] = ("noise_scale", "length_scale", "noise_w")
SLOW_LENGTH_SCALE: float = 1.25
DEFAULT_VARIANT_ID: str = "mixed_int8"
EXPECTED_VARIANTS: tuple[tuple[str, str], ...] = (
    ("fp32", "tupi_rc2_fp32.onnx"),
    ("fp16", "tupi_rc2_fp16.onnx"),
    ("mixed_int8", "tupi_rc2_mixed_int8.onnx"),
)

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_HASH_CHUNK_BYTES = 1024 * 1024
_DEFAULT_MAX_EXTRACT_BYTES = 500 * 1024 * 1024
_ZIP_DATE_TIME = (2026, 1, 1, 0, 0, 0)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_safe_identifier(value: str, field: str) -> str:
    """Valida identificadores usados em nomes de arquivo/diretório (sem traversal)."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} inválido: vazio.")
    if "\x00" in value or "/" in value or "\\" in value or ".." in value:
        raise ValueError(f"{field} contém caracteres inseguros: {value!r}")
    if not _SAFE_ID_RE.match(value):
        raise ValueError(f"{field} fora do padrão permitido: {value!r}")
    return value


def validate_safe_member_name(name: str) -> str:
    """Valida nome de membro de arquivo `.zip` contra path traversal e caminhos absolutos."""
    if not isinstance(name, str) or not name:
        raise ValueError("Nome de membro zip vazio.")
    if "\x00" in name:
        raise ValueError(f"Membro zip contém byte nulo: {name!r}")
    if "\\" in name:
        raise ValueError(f"Membro zip contém separador invertido (\\): {name!r}")
    if name.startswith("/") or _WIN_DRIVE_RE.match(name):
        raise ValueError(f"Membro zip absoluto rejeitado: {name!r}")
    posix = PurePosixPath(name)
    if posix.is_absolute():
        raise ValueError(f"Membro zip absoluto rejeitado: {name!r}")
    parts = posix.parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Membro zip com traversal rejeitado: {name!r}")
    return posix.as_posix()


def safe_extract_voice_pack(
    zip_path: Path,
    dest_dir: Path,
    *,
    max_total_bytes: int = _DEFAULT_MAX_EXTRACT_BYTES,
) -> list[Path]:
    """Extrai um `.zip` de voice pack validando todos os membros antes de gravar em disco."""
    dest_root = dest_dir.resolve()
    extracted: list[Path] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        total_uncompressed = 0
        validated: list[tuple[zipfile.ZipInfo, Path]] = []
        for info in infos:
            is_symlink = stat.S_ISLNK(info.external_attr >> 16)
            if is_symlink:
                raise ValueError(f"Symlink rejeitado no voice pack: {info.filename!r}")
            raw_name = info.filename
            if info.is_dir():
                rel = validate_safe_member_name(raw_name.rstrip("/"))
            else:
                rel = validate_safe_member_name(raw_name)
                total_uncompressed += max(0, int(info.file_size))
                if total_uncompressed > max_total_bytes:
                    raise ValueError(
                        f"Voice pack excede limite de extração ({total_uncompressed} > {max_total_bytes} bytes)."
                    )
            target = (dest_root / rel).resolve()
            if not target.is_relative_to(dest_root) or target == dest_root:
                raise ValueError(f"Membro zip escapa do diretório de destino: {raw_name!r}")
            validated.append((info, target))

        dest_root.mkdir(parents=True, exist_ok=True)
        actual_total_bytes = 0
        try:
            for info, target in validated:
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                extracted.append(target)
                member_bytes = 0
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    while chunk := src.read(_HASH_CHUNK_BYTES):
                        chunk_len = len(chunk)
                        member_bytes += chunk_len
                        actual_total_bytes += chunk_len
                        if member_bytes > max_total_bytes or actual_total_bytes > max_total_bytes:
                            raise ValueError(
                                f"Voice pack excede limite real de extração "
                                f"({actual_total_bytes} > {max_total_bytes} bytes)."
                            )
                        dst.write(chunk)
        except Exception:
            for path in extracted:
                if path.exists():
                    path.unlink(missing_ok=True)
            raise
    return extracted


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def validate_tokens_txt(path: Path) -> list[str]:
    """Valida que `tokens.txt` contém exatamente os 37 símbolos `RC2_TOKENS` nos IDs 0..36."""
    if not path.is_file():
        raise FileNotFoundError(f"tokens.txt não encontrado: {path}")
    raw_lines = path.read_text(encoding="utf-8").splitlines()
    entries: list[tuple[str, int]] = []
    for line_no, line in enumerate(raw_lines, 1):
        if line == "":
            continue
        parts = line.rsplit(" ", 1)
        if len(parts) != 2:
            raise ValueError(f"tokens.txt linha {line_no} malformada: {line!r}")
        sym, id_str = parts
        try:
            idx = int(id_str)
        except ValueError as exc:
            raise ValueError(f"tokens.txt linha {line_no} com ID inválido: {id_str!r}") from exc
        entries.append((sym, idx))

    if len(entries) != len(RC2_TOKENS):
        raise ValueError(
            f"tokens.txt deve ter exatamente {len(RC2_TOKENS)} símbolos, encontrado {len(entries)}."
        )
    symbols: list[str] = []
    for expected_idx, (sym, idx) in enumerate(entries):
        expected_sym = RC2_TOKENS[expected_idx]
        if idx != expected_idx or sym != expected_sym:
            raise ValueError(
                f"tokens.txt diverge no índice {expected_idx}: esperado ({expected_sym!r}, {expected_idx}), "
                f"encontrado ({sym!r}, {idx})."
            )
        symbols.append(sym)
    return symbols


def validate_onnx_config(cfg: dict[str, Any], *, label: str = "config") -> None:
    """Valida rigorosamente o contrato RC2 de um `.onnx.json`."""
    if not isinstance(cfg, dict):
        raise ValueError(f"{label}: configuração JSON deve ser um objeto.")

    num_symbols = cfg.get("num_symbols")
    if isinstance(num_symbols, bool) or num_symbols != len(RC2_TOKENS):
        raise ValueError(f"{label}: num_symbols deve ser {len(RC2_TOKENS)}, encontrado {num_symbols!r}.")

    encoding_mode = cfg.get("encoding_mode")
    if encoding_mode != ENCODING_MODE:
        raise ValueError(
            f"{label}: encoding_mode deve ser {ENCODING_MODE!r}, encontrado {encoding_mode!r}."
        )

    if cfg.get("add_blank") is not False:
        raise ValueError(f"{label}: add_blank deve ser False, encontrado {cfg.get('add_blank')!r}.")

    audio_cfg = cfg.get("audio")
    sr = audio_cfg.get("sample_rate") if isinstance(audio_cfg, dict) else None
    if isinstance(sr, bool) or sr != DEFAULT_SAMPLE_RATE:
        raise ValueError(
            f"{label}: audio.sample_rate deve ser {DEFAULT_SAMPLE_RATE}, encontrado {sr!r}."
        )

    inf = cfg.get("inference")
    if not isinstance(inf, dict):
        raise ValueError(f"{label}: seção 'inference' ausente ou inválida.")

    expected_inf = {
        "noise_scale": DEFAULT_NOISE_SCALE,
        "length_scale": DEFAULT_LENGTH_SCALE,
        "noise_w": DEFAULT_NOISE_W,
    }
    for key, expected in expected_inf.items():
        actual = inf.get(key)
        if not _is_number(actual) or not math.isclose(float(actual), expected, rel_tol=0.0, abs_tol=1e-6):
            raise ValueError(f"{label}: inference.{key} deve ser {expected}, encontrado {actual!r}.")

    if "scales_order" in cfg and list(cfg["scales_order"]) != list(SCALES_ORDER):
        raise ValueError(
            f"{label}: scales_order deve ser {list(SCALES_ORDER)}, encontrado {cfg['scales_order']!r}."
        )
    if "scales_order" in inf and list(inf["scales_order"]) != list(SCALES_ORDER):
        raise ValueError(
            f"{label}: inference.scales_order deve ser {list(SCALES_ORDER)}, encontrado {inf['scales_order']!r}."
        )

    phoneme_map = cfg.get("phoneme_id_map")
    if not isinstance(phoneme_map, dict) or len(phoneme_map) != len(RC2_TOKENS):
        got = len(phoneme_map) if isinstance(phoneme_map, dict) else ("ausente" if phoneme_map is None else type(phoneme_map).__name__)
        raise ValueError(f"{label}: phoneme_id_map obrigatório com {len(RC2_TOKENS)} entradas, encontrado {got}.")
    for sym, expected_id in RC2_TOKEN_TO_ID.items():
        if phoneme_map.get(sym) != [expected_id]:
            raise ValueError(
                f"{label}: phoneme_id_map[{sym!r}] deve ser [{expected_id}], "
                f"encontrado {phoneme_map.get(sym)!r}."
            )


def load_wav_as_float32(path: Path) -> tuple[np.ndarray, int]:
    """Lê um WAV PCM (8/16/32 bits) via stdlib ``wave`` e retorna ``(samples_float32, sr)``."""
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())

    if sampwidth == 2:
        data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    elif sampwidth == 4:
        data = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
    elif sampwidth == 1:
        data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"Largura de amostra WAV não suportada ({sampwidth} bytes): {path}")

    if n_channels > 1 and data.size:
        data = data.reshape(-1, n_channels).mean(axis=1)
    return data, sr


def _safe_float(value: Any) -> float | None:
    if _is_number(value) and math.isfinite(float(value)):
        return float(value)
    return None


def _safe_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def _mean_or_none(values: list[float | None]) -> float | None:
    valid = [v for v in values if v is not None]
    if not valid:
        return None
    return float(sum(valid) / len(valid))


def _load_json_if_exists(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _collect_variant_samples(
    variant_id: str,
    report_variant: dict[str, Any] | None,
    wav_dir: Path | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Combina métricas do relatório JSON e WAVs em disco para uma variante (ou RC1)."""
    report_samples = []
    if isinstance(report_variant, dict) and isinstance(report_variant.get("samples"), list):
        report_samples = [s for s in report_variant["samples"] if isinstance(s, dict)]

    wav_files: list[Path] = []
    if wav_dir is not None and wav_dir.is_dir():
        wav_files = sorted(p for p in wav_dir.iterdir() if p.is_file() and p.suffix.lower() == ".wav")

    count = max(len(report_samples), len(wav_files))
    samples: list[dict[str, Any]] = []
    for i in range(count):
        rep_s = report_samples[i] if i < len(report_samples) else {}
        wav_path: Path | None = None
        if i < len(wav_files):
            wav_path = wav_files[i]
        elif isinstance(rep_s.get("wav_path"), str) and wav_dir is not None:
            cand = (wav_dir / Path(rep_s["wav_path"]).name)
            if cand.is_file():
                wav_path = cand

        computed: dict[str, Any] = {}
        if wav_path is not None and wav_path.is_file():
            try:
                audio, sr = load_wav_as_float32(wav_path)
                computed = compute_acoustic_metrics(audio, sr=sr)
            except (OSError, wave.Error, ValueError):
                computed = {}

        phrase_id = wav_path.stem if wav_path is not None else f"{i + 1:02d}"
        text_tupi = str(rep_s.get("text_tupi") or rep_s.get("text") or f"Frase {phrase_id}")
        sample: dict[str, Any] = {
            "id": phrase_id,
            "text_tupi": text_tupi,
            "wav_path": str(wav_path) if wav_path is not None else None,
            "dur_s": _safe_float(rep_s.get("dur_s")) if _safe_float(rep_s.get("dur_s")) is not None else _safe_float(computed.get("dur_s")),
            "rms": _safe_float(rep_s.get("rms")) if _safe_float(rep_s.get("rms")) is not None else _safe_float(computed.get("rms")),
            "peak": _safe_float(rep_s.get("peak")) if _safe_float(rep_s.get("peak")) is not None else _safe_float(computed.get("peak")),
            "metal_ratio": _safe_float(rep_s.get("metal_ratio")) if _safe_float(rep_s.get("metal_ratio")) is not None else _safe_float(computed.get("metal_ratio")),
            "sfm_3_8k": _safe_float(rep_s.get("sfm_3_8k")) if _safe_float(rep_s.get("sfm_3_8k")) is not None else _safe_float(computed.get("sfm_3_8k")),
            "rtf": _safe_float(rep_s.get("rtf")),
            "nan_cnt": _safe_int(rep_s.get("nan_cnt")) if _safe_int(rep_s.get("nan_cnt")) is not None else (_safe_int(computed.get("nan_cnt")) or 0),
        }
        samples.append(sample)

    rv = report_variant if isinstance(report_variant, dict) else {}
    mean_sfm = _safe_float(rv.get("mean_sfm_3_8k"))
    if mean_sfm is None:
        m = _mean_or_none([s["sfm_3_8k"] for s in samples])
        mean_sfm = round(m, 4) if m is not None else None

    mean_metal = _safe_float(rv.get("mean_metal_ratio"))
    if mean_metal is None:
        m = _mean_or_none([s["metal_ratio"] for s in samples])
        mean_metal = round(m, 5) if m is not None else None

    mean_rms = _safe_float(rv.get("mean_rms"))
    if mean_rms is None:
        m = _mean_or_none([s["rms"] for s in samples])
        mean_rms = round(m, 4) if m is not None else None

    mean_peak = _safe_float(rv.get("mean_peak"))
    if mean_peak is None:
        peaks = [s["peak"] for s in samples if s["peak"] is not None]
        mean_peak = round(max(peaks), 4) if peaks else None

    mean_rtf = _safe_float(rv.get("mean_rtf"))
    if mean_rtf is None:
        mean_rtf = _safe_float(rv.get("rtf"))
    if mean_rtf is None:
        m = _mean_or_none([s["rtf"] for s in samples])
        mean_rtf = round(m, 3) if m is not None else None

    nan_cnt = _safe_int(rv.get("nan_cnt"))
    if nan_cnt is None:
        nan_cnt = sum(int(s["nan_cnt"] or 0) for s in samples)

    summary = {
        "variant_id": variant_id,
        "size_mb": _safe_float(rv.get("size_mb")),
        "mean_sfm_3_8k": mean_sfm,
        "sfm_vs_fp32_ratio": _safe_float(rv.get("sfm_vs_fp32_ratio")),
        "mean_metal_ratio": mean_metal,
        "mean_rtf": mean_rtf,
        "mean_rms": mean_rms,
        "max_peak": mean_peak,
        "nan_cnt": nan_cnt,
        "gate_status": str(rv.get("gate_status")) if rv.get("gate_status") else None,
    }
    return summary, samples


def _evaluate_gate(
    variant_summaries: dict[str, dict[str, Any]],
    *,
    max_sfm_ratio: float,
) -> bool:
    """Recalcula razão SFM vs FP32 e status PASS/FAIL (sem mascarar regressão por arredondamento)."""
    fp32_sfm = variant_summaries.get("fp32", {}).get("mean_sfm_3_8k")
    gate_passed = True
    for variant_id, summary in variant_summaries.items():
        nans = int(summary.get("nan_cnt") or 0)
        sfm = summary.get("mean_sfm_3_8k")
        if fp32_sfm is not None and fp32_sfm > 0 and sfm is not None:
            raw_ratio = float(sfm) / float(fp32_sfm)
            summary["sfm_vs_fp32_ratio"] = round(raw_ratio, 3)
            if variant_id != "fp32" and (raw_ratio > max_sfm_ratio or nans > 0):
                summary["gate_status"] = "FAIL"
                gate_passed = False
            elif variant_id == "fp32" and nans > 0:
                summary["gate_status"] = "FAIL"
                gate_passed = False
            else:
                summary["gate_status"] = "PASS"
        elif nans > 0:
            summary["gate_status"] = "FAIL"
            gate_passed = False
        elif summary.get("gate_status") not in ("PASS", "FAIL"):
            # Fallback para razão informada diretamente no relatório
            ratio = summary.get("sfm_vs_fp32_ratio")
            if variant_id != "fp32" and ratio is not None and float(ratio) > max_sfm_ratio:
                summary["gate_status"] = "FAIL"
                gate_passed = False
            else:
                summary["gate_status"] = "PASS" if ratio is not None or variant_id == "fp32" else "N/A"
        elif summary.get("gate_status") == "FAIL":
            gate_passed = False
    return gate_passed


def _add_file_to_zip(zf: zipfile.ZipFile, member_name: str, data: bytes) -> None:
    safe_name = validate_safe_member_name(member_name)
    info = zipfile.ZipInfo(filename=safe_name, date_time=_ZIP_DATE_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    zf.writestr(info, data)


def _fmt_num(value: float | None, decimals: int = 4) -> str:
    if value is None or not math.isfinite(value):
        return "—"
    return f"{value:.{decimals}f}"


def _badge_html(status: str | None) -> str:
    norm = (status or "N/A").upper()
    if norm == "PASS":
        cls = "badge-pass"
    elif norm == "FAIL":
        cls = "badge-fail"
    elif norm == "REF":
        cls = "badge-ref"
    else:
        cls = "badge-na"
    return f'<span class="badge {cls}">{html.escape(norm, quote=True)}</span>'


def _wav_data_uri(path_str: str | None) -> str | None:
    if not path_str:
        return None
    wav_path = Path(path_str)
    if not wav_path.is_file():
        return None
    b64 = base64.b64encode(wav_path.read_bytes()).decode("ascii")
    return f"data:audio/wav;base64,{b64}"


def render_eval_report_html(
    *,
    version: str,
    gate_passed: bool,
    max_sfm_ratio: float,
    rows: list[tuple[str, dict[str, Any], list[dict[str, Any]]]],
) -> str:
    """Gera relatório HTML autocontido com tabela DSP e players WAV em data URI base64."""
    table_rows_html: list[str] = []
    for label, summary, _samples in rows:
        is_ref = label == "RC1_clean"
        badge = _badge_html("REF" if is_ref else summary.get("gate_status"))
        table_rows_html.append(
            "<tr>"
            f"<td class=\"mono\">{html.escape(label, quote=True)}</td>"
            f"<td>{_fmt_num(summary.get('size_mb'), 2)}</td>"
            f"<td>{_fmt_num(summary.get('mean_sfm_3_8k'), 4)}</td>"
            f"<td>{_fmt_num(summary.get('sfm_vs_fp32_ratio'), 3)}</td>"
            f"<td>{_fmt_num(summary.get('mean_metal_ratio'), 5)}</td>"
            f"<td>{_fmt_num(summary.get('mean_rtf'), 3)}</td>"
            f"<td>{_fmt_num(summary.get('mean_rms'), 4)}</td>"
            f"<td>{_fmt_num(summary.get('max_peak'), 4)}</td>"
            f"<td>{int(summary.get('nan_cnt') or 0)}</td>"
            f"<td>{badge}</td>"
            "</tr>"
        )

    # Alinha frases por índice para reprodução A/B lado a lado.
    max_phrases = max((len(s) for _, _, s in rows), default=0)
    phrase_cards_html: list[str] = []
    for idx in range(max_phrases):
        fallback_text = f"Frase {idx + 1:02d}"
        phrase_text = fallback_text
        for _label, _, s_list in rows:
            if idx < len(s_list) and s_list[idx].get("text_tupi"):
                cand = str(s_list[idx]["text_tupi"])
                if not re.fullmatch(r"Frase \d+", cand):
                    phrase_text = cand
                    break
                phrase_text = cand

        cells_html: list[str] = []
        for label, _, s_list in rows:
            if idx >= len(s_list):
                cells_html.append(
                    f'<div class="audio-cell"><div class="audio-label">{html.escape(label, quote=True)}</div>'
                    '<p class="muted">sem amostra</p></div>'
                )
                continue
            sample = s_list[idx]
            uri = _wav_data_uri(sample.get("wav_path"))
            if uri:
                player_html = f'<audio controls preload="none" src="{uri}"></audio>'
            else:
                player_html = '<p class="muted">sem áudio</p>'
            meta = (
                f"SFM {_fmt_num(sample.get('sfm_3_8k'), 4)} · "
                f"metal {_fmt_num(sample.get('metal_ratio'), 5)} · "
                f"RMS {_fmt_num(sample.get('rms'), 4)} · "
                f"pico {_fmt_num(sample.get('peak'), 4)} · "
                f"dur {_fmt_num(sample.get('dur_s'), 2)}s"
            )
            cells_html.append(
                f'<div class="audio-cell">'
                f'<div class="audio-label">{html.escape(label, quote=True)}</div>'
                f"{player_html}"
                f'<div class="meta">{html.escape(meta, quote=True)}</div>'
                "</div>"
            )

        phrase_cards_html.append(
            '<section class="phrase-card">'
            f'<h3>{idx + 1:02d}. {html.escape(phrase_text, quote=True)}</h3>'
            f'<div class="audio-grid">{"".join(cells_html)}</div>'
            "</section>"
        )

    overall_badge = _badge_html("PASS" if gate_passed else "FAIL")
    title = f"TupiLingo Voice {version} — Relatório A/B & Gate DSP"
    max_pct = round((max_sfm_ratio - 1.0) * 100.0, 1)

    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{html.escape(title, quote=True)}</title>
<style>
  :root {{
    color-scheme: light;
    --bg: #f6f7f9;
    --card: #ffffff;
    --text: #18202c;
    --muted: #5c6675;
    --border: #dfe3ea;
    --pass-bg: #e6f6ec;
    --pass-fg: #146c35;
    --fail-bg: #fdebec;
    --fail-fg: #a12028;
    --ref-bg: #e8f0fe;
    --ref-fg: #1d4ed8;
    --na-bg: #eef0f3;
    --na-fg: #4b5563;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 24px;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }}
  .container {{ max-width: 1200px; margin: 0 auto; }}
  header {{
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    margin-bottom: 20px;
  }}
  h1 {{ margin: 0; font-size: 1.45rem; }}
  h2 {{ margin: 24px 0 12px; font-size: 1.1rem; }}
  h3 {{ margin: 0 0 12px; font-size: 1rem; }}
  .subtitle {{ color: var(--muted); font-size: 0.9rem; margin-top: 4px; }}
  .card {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px;
    overflow-x: auto;
  }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.9rem; }}
  th, td {{
    text-align: left;
    padding: 10px 12px;
    border-bottom: 1px solid var(--border);
    white-space: nowrap;
  }}
  th {{ font-weight: 600; color: var(--muted); background: #fafbfc; }}
  tr:last-child td {{ border-bottom: none; }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-weight: 600; }}
  .badge {{
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 0.78rem;
    font-weight: 700;
    letter-spacing: 0.02em;
  }}
  .badge-pass {{ background: var(--pass-bg); color: var(--pass-fg); }}
  .badge-fail {{ background: var(--fail-bg); color: var(--fail-fg); }}
  .badge-ref {{ background: var(--ref-bg); color: var(--ref-fg); }}
  .badge-na {{ background: var(--na-bg); color: var(--na-fg); }}
  .phrase-card {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px;
    margin-bottom: 14px;
  }}
  .audio-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
    gap: 12px;
  }}
  .audio-cell {{
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px;
    background: #fafbfc;
  }}
  .audio-label {{ font-size: 0.85rem; font-weight: 600; margin-bottom: 6px; }}
  audio {{ width: 100%; height: 34px; }}
  .meta {{ margin-top: 6px; font-size: 0.78rem; color: var(--muted); }}
  .muted {{ color: var(--muted); font-size: 0.85rem; margin: 6px 0; }}
</style>
</head>
<body>
<div class="container">
  <header>
    <div>
      <h1>{html.escape(title, quote=True)}</h1>
      <div class="subtitle">
        Contrato: vocab={len(RC2_TOKENS)} · {html.escape(ENCODING_MODE, quote=True)} ·
        add_blank=false · {DEFAULT_SAMPLE_RATE} Hz · scales={html.escape(json.dumps(list(SCALES_ORDER)), quote=True)} ·
        gate SFM &le; +{html.escape(str(max_pct), quote=True)}% vs FP32
      </div>
    </div>
    <div>Gate global: {overall_badge}</div>
  </header>

  <h2>Métricas DSP</h2>
  <div class="card">
    <table>
      <thead>
        <tr>
          <th>Variante</th>
          <th>Tamanho (MB)</th>
          <th>SFM 3–8 kHz</th>
          <th>SFM vs FP32</th>
          <th>Razão metálica (4.5–7.5 / 0.3–3.5 kHz)</th>
          <th>RTF</th>
          <th>RMS</th>
          <th>Pico</th>
          <th>NaNs</th>
          <th>Gate</th>
        </tr>
      </thead>
      <tbody>
        {"".join(table_rows_html)}
      </tbody>
    </table>
  </div>

  <h2>Comparação A/B de áudio (offline, WAV base64)</h2>
  {"".join(phrase_cards_html) if phrase_cards_html else '<div class="card"><p class="muted">Nenhuma amostra de áudio encontrada.</p></div>'}
</div>
</body>
</html>
"""


def package_rc2_voice_packs(
    in_dir: Path,
    out_dir: Path,
    *,
    version: str = "rc2",
    max_sfm_ratio: float = MAX_SFM_REGRESSION_RATIO,
    rc1_wav_dir: Path | None = None,
    rc1_report_path: Path | None = None,
    download_base_url: str = "",
) -> dict[str, Any]:
    """Valida contrato RC2, gera `.zip` por variante, manifesto consolidado e relatório HTML."""
    validate_safe_identifier(version, "version")
    in_dir = Path(in_dir)
    out_dir = Path(out_dir)

    tokens_path = in_dir / "tokens.txt"
    validate_tokens_txt(tokens_path)
    tokens_bytes = tokens_path.read_bytes()
    tokens_sha256 = sha256_file(tokens_path)

    present_variants: list[tuple[str, Path, Path]] = []
    for variant_id, onnx_filename in EXPECTED_VARIANTS:
        onnx_path = in_dir / onnx_filename
        if not onnx_path.is_file():
            continue
        cfg_path = in_dir / f"{onnx_filename}.json"
        if not cfg_path.is_file():
            raise FileNotFoundError(f"Config obrigatória não encontrada para {variant_id}: {cfg_path}")
        cfg_data = json.loads(cfg_path.read_text(encoding="utf-8"))
        validate_onnx_config(cfg_data, label=cfg_path.name)
        present_variants.append((variant_id, onnx_path, cfg_path))

    if not present_variants:
        raise FileNotFoundError(
            f"Nenhum modelo ONNX RC2 encontrado em {in_dir} "
            f"(esperados: {', '.join(fn for _, fn in EXPECTED_VARIANTS)})."
        )

    gate_report = _load_json_if_exists(in_dir / "acoustic_gate_report.json") or {}
    report_variants = gate_report.get("variants") if isinstance(gate_report.get("variants"), dict) else {}
    gate_wavs_root = in_dir / "acoustic_gate_wavs"

    variant_summaries: dict[str, dict[str, Any]] = {}
    variant_samples: dict[str, list[dict[str, Any]]] = {}
    for variant_id, onnx_path, _cfg_path in present_variants:
        v_wav_dir = gate_wavs_root / variant_id
        summary, samples = _collect_variant_samples(
            variant_id,
            report_variants.get(variant_id),
            v_wav_dir if v_wav_dir.is_dir() else None,
        )
        if summary["size_mb"] is None:
            summary["size_mb"] = round(onnx_path.stat().st_size / (1024 * 1024), 2)
        variant_summaries[variant_id] = summary
        variant_samples[variant_id] = samples

    gate_passed = _evaluate_gate(variant_summaries, max_sfm_ratio=max_sfm_ratio)

    out_dir.mkdir(parents=True, exist_ok=True)
    inference_block = {
        "noise_scale": DEFAULT_NOISE_SCALE,
        "length_scale": DEFAULT_LENGTH_SCALE,
        "slow_length_scale": SLOW_LENGTH_SCALE,
        "noise_w": DEFAULT_NOISE_W,
        "scales_order": list(SCALES_ORDER),
    }

    manifest_variants: list[dict[str, Any]] = []
    base_url = download_base_url.rstrip("/")
    for variant_id, onnx_path, cfg_path in present_variants:
        validate_safe_identifier(variant_id, "variant_id")
        zip_filename = f"rc2_voice_pack_{variant_id}.zip"
        validate_safe_member_name(zip_filename)
        zip_path = out_dir / zip_filename

        onnx_sha256 = sha256_file(onnx_path)
        onnx_size_bytes = onnx_path.stat().st_size
        cfg_bytes = cfg_path.read_bytes()
        cfg_sha256 = sha256_file(cfg_path)
        summary = variant_summaries[variant_id]

        internal_manifest = {
            "schema_version": 1,
            "version": version,
            "variant_id": variant_id,
            "onnx_filename": onnx_path.name,
            "config_filename": cfg_path.name,
            "tokens_filename": "tokens.txt",
            "onnx_sha256": onnx_sha256,
            "onnx_size_bytes": onnx_size_bytes,
            "config_sha256": cfg_sha256,
            "tokens_sha256": tokens_sha256,
            "vocab_size": len(RC2_TOKENS),
            "encoding_mode": ENCODING_MODE,
            "add_blank": False,
            "sample_rate": DEFAULT_SAMPLE_RATE,
            "scales_order": list(SCALES_ORDER),
            "inference": inference_block,
            "gate_status": summary["gate_status"],
            "metrics": {
                "size_mb": summary["size_mb"],
                "mean_sfm_3_8k": summary["mean_sfm_3_8k"],
                "sfm_vs_fp32_ratio": summary["sfm_vs_fp32_ratio"],
                "mean_metal_ratio": summary["mean_metal_ratio"],
                "mean_rtf": summary["mean_rtf"],
                "mean_rms": summary["mean_rms"],
                "max_peak": summary["max_peak"],
                "nan_cnt": summary["nan_cnt"],
            },
        }
        internal_bytes = json.dumps(internal_manifest, ensure_ascii=False, indent=2).encode("utf-8")

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            _add_file_to_zip(zf, onnx_path.name, onnx_path.read_bytes())
            _add_file_to_zip(zf, cfg_path.name, cfg_bytes)
            _add_file_to_zip(zf, "tokens.txt", tokens_bytes)
            _add_file_to_zip(zf, "manifest.json", internal_bytes)

        zip_sha256 = sha256_file(zip_path).lower()
        zip_size_bytes = zip_path.stat().st_size
        onnx_sha256_lower = onnx_sha256.lower()
        # Contrato 5b: download_url aponta sempre diretamente para o arquivo .onnx (1:1 com filename/sha256/size_bytes).
        download_url = f"{base_url}/{onnx_path.name}" if base_url else onnx_path.name
        bundle_url = f"{base_url}/{zip_filename}" if base_url else zip_filename
        raw_gate_status = str(summary["gate_status"] or "PENDING").upper()
        gate_status = raw_gate_status if raw_gate_status in ("PASS", "FAIL", "PENDING") else "PENDING"

        manifest_variants.append(
            {
                "id": variant_id,
                "filename": onnx_path.name,
                "sha256": onnx_sha256_lower,
                "size_bytes": onnx_size_bytes,
                "bundle_filename": zip_filename,
                "bundle_sha256": zip_sha256,
                "bundle_size_bytes": zip_size_bytes,
                "bundle_url": bundle_url,
                "download_url": download_url,
                "is_default": variant_id == DEFAULT_VARIANT_ID,
                "ready_for_download": gate_status == "PASS",
                "gate_status": gate_status,
                "gate_passed": gate_status == "PASS",
                "sfm_vs_fp32_ratio": summary["sfm_vs_fp32_ratio"],
                "metrics": internal_manifest["metrics"],
            }
        )

    default_variant = (
        DEFAULT_VARIANT_ID
        if any(v["id"] == DEFAULT_VARIANT_ID for v in manifest_variants)
        else manifest_variants[0]["id"]
    )

    consolidated_manifest: dict[str, Any] = {
        "schema_version": 1,
        "version": version,
        "status": "ready" if gate_passed else "gate_failed",
        "ready_for_download": gate_passed,
        "vocab_size": len(RC2_TOKENS),
        "encoding_mode": ENCODING_MODE,
        "add_blank": False,
        "sample_rate": DEFAULT_SAMPLE_RATE,
        "scales_order": list(SCALES_ORDER),
        "inference": inference_block,
        "max_sfm_ratio": max_sfm_ratio,
        "gate_passed": gate_passed,
        "default_variant": default_variant,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "variants": manifest_variants,
    }
    manifest_path = out_dir / "voice_pack_manifest.json"
    manifest_path.write_text(
        json.dumps(consolidated_manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    report_rows: list[tuple[str, dict[str, Any], list[dict[str, Any]]]] = []
    if rc1_wav_dir is not None or rc1_report_path is not None:
        rc1_report = _load_json_if_exists(rc1_report_path)
        if isinstance(rc1_report, dict) and isinstance(rc1_report.get("variants"), dict):
            rc1_variant_data = (
                rc1_report["variants"].get("rc1_clean")
                or rc1_report["variants"].get("RC1_clean")
                or next(iter(rc1_report["variants"].values()), None)
            )
        else:
            rc1_variant_data = rc1_report
        rc1_summary, rc1_samples = _collect_variant_samples("RC1_clean", rc1_variant_data, rc1_wav_dir)
        report_rows.append(("RC1_clean", rc1_summary, rc1_samples))

    for variant_id, _onnx_path, _cfg_path in present_variants:
        report_rows.append((f"RC2 {variant_id}", variant_summaries[variant_id], variant_samples[variant_id]))

    html_content = render_eval_report_html(
        version=version,
        gate_passed=gate_passed,
        max_sfm_ratio=max_sfm_ratio,
        rows=report_rows,
    )
    report_html_path = out_dir / "rc2_eval_report.html"
    report_html_path.write_text(html_content, encoding="utf-8")

    return consolidated_manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Empacota artefatos ONNX da RC2 em voice packs .zip, manifesto e relatório HTML A/B."
    )
    parser.add_argument("--in-dir", required=True, help="Diretório gerado por export_rc2_onnx.py.")
    parser.add_argument("--out-dir", required=True, help="Diretório de saída dos .zip, manifesto e HTML.")
    parser.add_argument("--version", default="rc2", help="Identificador de versão (padrão: rc2).")
    parser.add_argument("--max-sfm-ratio", type=float, default=MAX_SFM_REGRESSION_RATIO)
    parser.add_argument("--rc1-wav-dir", help="Opcional: pasta com WAVs de referência da RC1_clean.")
    parser.add_argument("--rc1-report", help="Opcional: JSON de métricas da RC1_clean.")
    parser.add_argument("--download-base-url", default="", help="Prefixo URL opcional para download direto do .onnx (e bundle_url do .zip) no manifesto.")
    args = parser.parse_args(argv)

    manifest = package_rc2_voice_packs(
        Path(args.in_dir),
        Path(args.out_dir),
        version=args.version,
        max_sfm_ratio=args.max_sfm_ratio,
        rc1_wav_dir=Path(args.rc1_wav_dir) if args.rc1_wav_dir else None,
        rc1_report_path=Path(args.rc1_report) if args.rc1_report else None,
        download_base_url=args.download_base_url,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0 if manifest["gate_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

"""Schema e validação do manifesto de voice pack RC2 (stdlib apenas)."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

EXPECTED_VOCAB_SIZE = 37
EXPECTED_ENCODING_MODE = "bos_eos_nopad"
EXPECTED_ADD_BLANK = False
EXPECTED_SAMPLE_RATE = 22050
EXPECTED_SCALES_ORDER = ["noise_scale", "length_scale", "noise_w"]

DEFAULT_NOISE_SCALE = 0.45
DEFAULT_LENGTH_SCALE = 1.0
DEFAULT_SLOW_LENGTH_SCALE = 1.25
DEFAULT_NOISE_W = 0.6

_EXPECTED_INFERENCE_DEFAULTS = {
    "noise_scale": DEFAULT_NOISE_SCALE,
    "length_scale": DEFAULT_LENGTH_SCALE,
    "slow_length_scale": DEFAULT_SLOW_LENGTH_SCALE,
    "noise_w": DEFAULT_NOISE_W,
}
_FLOAT_TOL = 1e-6
_ALLOWED_GATE_STATUSES = {"PASS", "FAIL", "PENDING"}

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SHA256_LOWER_RE = re.compile(r"^[0-9a-f]{64}$")

DEFAULT_MANIFEST_PATH = Path(__file__).resolve().parent / "active_manifest.json"


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def validate_safe_segment(value: Any, field_name: str) -> str:
    """Rejeita path traversal, separadores e caracteres inseguros."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field_name} deve ser uma string não vazia.")
    if value in (".", "..") or ".." in value or "/" in value or "\\" in value:
        raise ValueError(f"{field_name} contém sequência de caminho inválida: {value!r}.")
    if not _SAFE_SEGMENT_RE.match(value):
        raise ValueError(f"{field_name} contém caracteres não permitidos: {value!r}.")
    return value


def _validate_sha256_lower(value: Any, field_name: str, *, allow_empty: bool) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} deve ser uma string.")
    if value == "" and allow_empty:
        return
    if not _SHA256_LOWER_RE.match(value):
        raise ValueError(
            f"{field_name} deve ser um SHA-256 hexadecimal minúsculo de 64 caracteres."
        )


def validate_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """Valida o contrato RC2 do manifesto e lança ValueError em qualquer divergência."""
    if not isinstance(manifest, dict):
        raise ValueError("Manifesto deve ser um objeto JSON.")

    validate_safe_segment(manifest.get("version"), "version")

    vocab_size = manifest.get("vocab_size")
    if not _is_int(vocab_size) or vocab_size != EXPECTED_VOCAB_SIZE:
        raise ValueError(
            f"vocab_size inválido: esperado {EXPECTED_VOCAB_SIZE}, recebido {vocab_size!r}."
        )

    encoding_mode = manifest.get("encoding_mode")
    if encoding_mode != EXPECTED_ENCODING_MODE:
        raise ValueError(
            f"encoding_mode inválido: esperado {EXPECTED_ENCODING_MODE!r}, recebido {encoding_mode!r}."
        )

    add_blank = manifest.get("add_blank")
    if add_blank is not EXPECTED_ADD_BLANK:
        raise ValueError(
            f"add_blank inválido: esperado {EXPECTED_ADD_BLANK!r}, recebido {add_blank!r}."
        )

    sample_rate = manifest.get("sample_rate")
    if not _is_int(sample_rate) or sample_rate != EXPECTED_SAMPLE_RATE:
        raise ValueError(
            f"sample_rate inválido: esperado {EXPECTED_SAMPLE_RATE}, recebido {sample_rate!r}."
        )

    inference = manifest.get("inference")
    if not isinstance(inference, dict):
        raise ValueError("inference deve ser um objeto JSON.")

    scales_order = inference.get("scales_order")
    if scales_order != EXPECTED_SCALES_ORDER:
        raise ValueError(
            f"scales_order inválido: esperado {EXPECTED_SCALES_ORDER!r}, recebido {scales_order!r}."
        )

    for key, expected in _EXPECTED_INFERENCE_DEFAULTS.items():
        val = inference.get(key)
        if not _is_finite_number(val) or abs(float(val) - expected) > _FLOAT_TOL:
            raise ValueError(
                f"inference.{key} inválido: esperado {expected}, recebido {val!r}."
            )

    variants = manifest.get("variants")
    if variants is not None:
        if not isinstance(variants, list):
            raise ValueError("variants deve ser uma lista.")
        for idx, variant in enumerate(variants):
            if not isinstance(variant, dict):
                raise ValueError(f"variants[{idx}] deve ser um objeto JSON.")
            if "url" in variant:
                raise ValueError(
                    f"variants[{idx}] não deve conter campo duplicado 'url'; use 'download_url'."
                )
            validate_safe_segment(variant.get("id"), f"variants[{idx}].id")
            validate_safe_segment(variant.get("filename"), f"variants[{idx}].filename")

            download_url = variant.get("download_url", "")
            if not isinstance(download_url, str):
                raise ValueError(f"variants[{idx}].download_url deve ser string.")
            if download_url.strip():
                url_path = urlparse(download_url.strip()).path.lower()
                if not url_path.endswith(".onnx"):
                    raise ValueError(
                        f"variants[{idx}].download_url deve apontar para arquivo '.onnx' direto: {download_url!r}."
                    )

            sha256 = variant.get("sha256", "")
            ready = variant.get("ready_for_download", False)
            if not isinstance(ready, bool):
                raise ValueError(f"variants[{idx}].ready_for_download deve ser booleano.")
            if ready:
                _validate_sha256_lower(sha256, f"variants[{idx}].sha256", allow_empty=False)
                size_bytes = variant.get("size_bytes")
                if not _is_int(size_bytes) or size_bytes <= 0:
                    raise ValueError(f"variants[{idx}].size_bytes deve ser inteiro positivo.")
            else:
                _validate_sha256_lower(sha256, f"variants[{idx}].sha256", allow_empty=True)

            bundle_filename = variant.get("bundle_filename")
            if bundle_filename is not None and bundle_filename != "":
                validate_safe_segment(bundle_filename, f"variants[{idx}].bundle_filename")

            bundle_sha256 = variant.get("bundle_sha256")
            if bundle_sha256 is not None:
                _validate_sha256_lower(
                    bundle_sha256,
                    f"variants[{idx}].bundle_sha256",
                    allow_empty=True,
                )

            bundle_size = variant.get("bundle_size_bytes")
            if bundle_size is not None and (not _is_int(bundle_size) or bundle_size < 0):
                raise ValueError(
                    f"variants[{idx}].bundle_size_bytes deve ser inteiro não negativo."
                )

            bundle_url = variant.get("bundle_url")
            if bundle_url is not None and not isinstance(bundle_url, str):
                raise ValueError(f"variants[{idx}].bundle_url deve ser string.")

            gate_status = variant.get("gate_status")
            if gate_status is not None and gate_status not in _ALLOWED_GATE_STATUSES:
                raise ValueError(
                    f"variants[{idx}].gate_status inválido: {gate_status!r}."
                )

            gate_passed = variant.get("gate_passed")
            if gate_passed is not None and not isinstance(gate_passed, bool):
                raise ValueError(f"variants[{idx}].gate_passed deve ser booleano.")

            sfm_ratio = variant.get("sfm_vs_fp32_ratio")
            if sfm_ratio is not None and (not _is_finite_number(sfm_ratio) or float(sfm_ratio) < 0.0):
                raise ValueError(
                    f"variants[{idx}].sfm_vs_fp32_ratio deve ser número finito >= 0."
                )

            metrics = variant.get("metrics")
            if metrics is not None and not isinstance(metrics, dict):
                raise ValueError(f"variants[{idx}].metrics deve ser um objeto JSON.")

    return manifest


def load_active_manifest(path: Path | None = None) -> dict[str, Any]:
    """Carrega e valida o arquivo de manifesto ativo."""
    manifest_path = path or DEFAULT_MANIFEST_PATH
    with manifest_path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    return validate_manifest(data)

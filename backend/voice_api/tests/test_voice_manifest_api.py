"""Testes de contrato, schema, API, proto e dependências lean de voice_api (RC2)."""

from __future__ import annotations

import copy
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django

django.setup()

from django.test import Client  # noqa: E402
from voice_api.manifest_schema import (  # noqa: E402
    DEFAULT_MANIFEST_PATH,
    load_active_manifest,
    validate_manifest,
)

ENDPOINT = "/api/v1/voice/manifest/"


def _valid_manifest() -> dict:
    return copy.deepcopy(load_active_manifest(DEFAULT_MANIFEST_PATH))


def test_get_voice_manifest_returns_200_and_rc2_schema() -> None:
    """GET /api/v1/voice/manifest/ retorna 200 e payload aderente ao contrato RC2."""
    client = Client()
    response = client.get(ENDPOINT)

    assert response.status_code == 200
    assert "max-age=300" in response.headers.get("Cache-Control", "")

    payload = response.json()
    assert payload["vocab_size"] == 37
    assert payload["encoding_mode"] == "bos_eos_nopad"
    assert payload["add_blank"] is False
    assert payload["sample_rate"] == 22050

    inference = payload["inference"]
    assert inference["scales_order"] == ["noise_scale", "length_scale", "noise_w"]
    assert inference["noise_scale"] == pytest.approx(0.45)
    assert inference["length_scale"] == pytest.approx(1.0)
    assert inference["slow_length_scale"] == pytest.approx(1.25)
    assert inference["noise_w"] == pytest.approx(0.6)


@pytest.mark.parametrize(
    ("mutator", "match"),
    [
        (lambda m: m.__setitem__("vocab_size", 36), "vocab_size"),
        (lambda m: m.__setitem__("encoding_mode", "intersperse"), "encoding_mode"),
        (lambda m: m.__setitem__("sample_rate", 16000), "sample_rate"),
        (
            lambda m: m["inference"].__setitem__(
                "scales_order", ["length_scale", "noise_scale", "noise_w"]
            ),
            "scales_order",
        ),
        (lambda m: m.__setitem__("add_blank", True), "add_blank"),
        (lambda m: m.pop("version"), "version"),
        (lambda m: m.__setitem__("version", ""), "version"),
        (lambda m: m["inference"].__setitem__("noise_scale", 0.5), "noise_scale"),
        (lambda m: m["inference"].__setitem__("length_scale", 1.1), "length_scale"),
        (lambda m: m["inference"].__setitem__("slow_length_scale", 1.5), "slow_length_scale"),
        (lambda m: m["inference"].__setitem__("noise_w", 0.8), "noise_w"),
        (lambda m: m["variants"][0].__setitem__("sha256", "A" * 64), "sha256"),
        (lambda m: m["variants"][0].__setitem__("bundle_sha256", "B" * 64), "bundle_sha256"),
        (
            lambda m: m["variants"][0].__setitem__("url", "https://example.invalid/dup.zip"),
            "url",
        ),
        (
            lambda m: m["variants"][0].__setitem__("download_url", "https://example.invalid/pack.zip"),
            "download_url",
        ),
        (lambda m: m["variants"][0].__setitem__("gate_status", "INVALID"), "gate_status"),
    ],
)
def test_validate_manifest_rejects_invalid_contracts(mutator, match: str) -> None:
    """Validador deve rejeitar qualquer divergência no contrato RC2."""
    manifest = _valid_manifest()
    mutator(manifest)

    with pytest.raises(ValueError, match=match):
        validate_manifest(manifest)


def test_package_rc2_manifest_matches_django_schema_and_onnx_contract(tmp_path: Path) -> None:
    """Paridade real: package_rc2_voice_pack.py -> validate_manifest() -> JSON."""
    import json

    import numpy as np

    from voice_pipeline.scripts.export_rc2_onnx import (
        build_rc2_onnx_config,
        write_tokens_txt,
        write_wav_16bit,
    )
    from voice_pipeline.scripts.package_rc2_voice_pack import package_rc2_voice_packs

    in_dir = tmp_path / "export"
    out_dir = tmp_path / "packaged"
    in_dir.mkdir()
    write_tokens_txt(in_dir / "tokens.txt")
    cfg = build_rc2_onnx_config()

    report_variants = {}
    t = np.linspace(0.0, 0.1, 2205, endpoint=False, dtype=np.float32)
    audio = 0.2 * np.sin(2.0 * np.pi * 440.0 * t)
    for variant, sfm in (("fp32", 0.10), ("mixed_int8", 0.11)):
        onnx_name = f"tupi_rc2_{variant}.onnx"
        (in_dir / onnx_name).write_bytes(f"SYNTH_{variant}".encode("utf-8") * 16)
        (in_dir / f"{onnx_name}.json").write_text(json.dumps(cfg), encoding="utf-8")
        write_wav_16bit(in_dir / "acoustic_gate_wavs" / variant / "01.wav", audio, sr=22050)
        report_variants[variant] = {
            "size_mb": 1.0,
            "mean_sfm_3_8k": sfm,
            "mean_metal_ratio": 0.01,
            "nan_cnt": 0,
            "samples": [{"text_tupi": "Kurumĩ oka", "sfm_3_8k": sfm, "nan_cnt": 0}],
        }
    (in_dir / "acoustic_gate_report.json").write_text(
        json.dumps({"encoding_mode": "bos_eos_nopad", "variants": report_variants}),
        encoding="utf-8",
    )

    package_rc2_voice_packs(in_dir=in_dir, out_dir=out_dir, version="rc2-parity")
    manifest_data = json.loads((out_dir / "voice_pack_manifest.json").read_text(encoding="utf-8"))
    validated = validate_manifest(manifest_data)

    assert validated["version"] == "rc2-parity"
    for v in validated["variants"]:
        assert v["filename"].endswith(".onnx")
        assert v["download_url"].endswith(".onnx")
        assert v["download_url"].endswith(v["filename"])
        assert "url" not in v
        assert v["bundle_filename"].endswith(".zip")
        assert v["bundle_url"].endswith(".zip")
        assert v["bundle_url"].endswith(v["bundle_filename"])
        assert len(v["sha256"]) == 64 and v["sha256"] == v["sha256"].lower()
        assert len(v["bundle_sha256"]) == 64 and v["bundle_sha256"] == v["bundle_sha256"].lower()
        assert v["gate_status"] in {"PASS", "FAIL", "PENDING"}


def test_validate_manifest_rejects_path_traversal() -> None:
    """Validador deve bloquear path traversal em version, variant.id e variant.filename."""
    m_version = _valid_manifest()
    m_version["version"] = "../rc1"
    with pytest.raises(ValueError, match="version"):
        validate_manifest(m_version)

    m_filename = _valid_manifest()
    m_filename["variants"][0]["filename"] = "../../etc/passwd"
    with pytest.raises(ValueError, match="filename"):
        validate_manifest(m_filename)


def test_voice_pack_proto_structure() -> None:
    """proto/voice_pack.proto deve definir syntax proto3 e mensagens do contrato."""
    proto_path = REPO_ROOT / "proto" / "voice_pack.proto"
    assert proto_path.exists(), f"Arquivo ausente: {proto_path}"

    content = proto_path.read_text(encoding="utf-8")
    assert 'syntax = "proto3";' in content
    assert "message VoicePackManifest" in content
    assert "message VoiceVariant" in content
    assert "message InferenceDefaults" in content
    assert "noise_scale" in content and "length_scale" in content and "noise_w" in content


def test_backend_requirements_has_no_heavy_ml_libs_and_is_unchanged() -> None:
    """backend/requirements.txt não deve conter torch, onnxruntime ou scipy nem ser alterado."""
    req_path = BACKEND_DIR / "requirements.txt"
    assert req_path.exists()

    lines = [
        line.split("#", 1)[0].strip()
        for line in req_path.read_text(encoding="utf-8").splitlines()
    ]
    package_names = {
        re.split(r"[<>=!~;\s\[]", line, maxsplit=1)[0].lower()
        for line in lines
        if line
    }
    forbidden = {"torch", "onnxruntime", "scipy"}
    assert forbidden.isdisjoint(package_names), (
        f"Dependências proibidas em requirements.txt: {forbidden & package_names}"
    )

    result = subprocess.run(
        ["git", "diff", "--name-only", "--", "backend/requirements.txt"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "", f"backend/requirements.txt foi alterado: {result.stdout}"

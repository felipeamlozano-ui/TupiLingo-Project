"""Testes unitários de `package_rc2_voice_pack.py` usando arquivos e WAVs sintéticos."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import numpy as np
import pytest

from voice_pipeline.control_plane.g2p.rc2_tokens import RC2_TOKENS
from voice_pipeline.scripts.export_rc2_onnx import build_rc2_onnx_config, write_tokens_txt, write_wav_16bit
from voice_pipeline.scripts.package_rc2_voice_pack import (
    SCALES_ORDER,
    package_rc2_voice_packs,
    safe_extract_voice_pack,
    validate_onnx_config,
    validate_safe_member_name,
    validate_tokens_txt,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_sine_wav(path: Path, *, freq: float = 440.0, dur_s: float = 0.2, sr: int = 22050) -> None:
    t = np.linspace(0.0, dur_s, int(sr * dur_s), endpoint=False, dtype=np.float32)
    audio = 0.35 * np.sin(2.0 * np.pi * freq * t)
    write_wav_16bit(path, audio, sr=sr)


def _create_synthetic_export(
    in_dir: Path,
    *,
    variants: tuple[str, ...] = ("fp32", "fp16", "mixed_int8"),
    sfm_map: dict[str, float] | None = None,
    phrase: str = "Kurumĩ oka pupé o-ikó.",
    extra_rtf: float | None = 0.18,
) -> Path:
    in_dir.mkdir(parents=True, exist_ok=True)
    write_tokens_txt(in_dir / "tokens.txt")
    cfg = build_rc2_onnx_config()
    sfm_defaults = {"fp32": 0.10, "fp16": 0.105, "mixed_int8": 0.112}
    if sfm_map:
        sfm_defaults.update(sfm_map)

    report_variants: dict[str, dict] = {}
    for variant in variants:
        onnx_name = f"tupi_rc2_{variant}.onnx"
        (in_dir / onnx_name).write_bytes(f"FAKE_ONNX_{variant}_PAYLOAD".encode("utf-8") * 64)
        (in_dir / f"{onnx_name}.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        wav_path = in_dir / "acoustic_gate_wavs" / variant / "01.wav"
        _make_sine_wav(wav_path, freq=440.0 if variant == "fp32" else 460.0)
        sample_entry = {
            "text_tupi": phrase,
            "dur_s": 0.2,
            "rms": 0.24,
            "peak": 0.35,
            "metal_ratio": 0.004,
            "sfm_3_8k": sfm_defaults[variant],
            "nan_cnt": 0,
        }
        if extra_rtf is not None:
            sample_entry["rtf"] = extra_rtf
        report_variants[variant] = {
            "size_mb": 12.5,
            "mean_sfm_3_8k": sfm_defaults[variant],
            "mean_metal_ratio": 0.004,
            "nan_cnt": 0,
            "samples": [sample_entry],
        }

    (in_dir / "acoustic_gate_report.json").write_text(
        json.dumps({"encoding_mode": "bos_eos_nopad", "variants": report_variants}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return in_dir


def test_package_all_variants_exact_sha256_and_manifest_contract(tmp_path: Path) -> None:
    in_dir = _create_synthetic_export(tmp_path / "export")
    out_dir = tmp_path / "packaged"
    rc1_wav_dir = tmp_path / "rc1_wavs"
    _make_sine_wav(rc1_wav_dir / "01.wav", freq=390.0)
    rc1_report = tmp_path / "rc1_report.json"
    rc1_report.write_text(
        json.dumps(
            {
                "mean_sfm_3_8k": 0.249,
                "mean_metal_ratio": 0.055,
                "mean_rtf": 0.22,
                "nan_cnt": 0,
                "samples": [{"text_tupi": "Kurumĩ oka pupé o-ikó.", "sfm_3_8k": 0.249, "rtf": 0.22}],
            }
        ),
        encoding="utf-8",
    )

    manifest = package_rc2_voice_packs(
        in_dir,
        out_dir,
        version="rc2",
        rc1_wav_dir=rc1_wav_dir,
        rc1_report_path=rc1_report,
        download_base_url="https://example.invalid/voice/rc2",
    )

    assert manifest["version"] == "rc2"
    assert manifest["vocab_size"] == 37
    assert manifest["encoding_mode"] == "bos_eos_nopad"
    assert manifest["add_blank"] is False
    assert manifest["sample_rate"] == 22050
    assert manifest["scales_order"] == list(SCALES_ORDER)
    assert manifest["inference"]["noise_scale"] == 0.45
    assert manifest["inference"]["length_scale"] == 1.0
    assert manifest["inference"]["noise_w"] == 0.6
    assert manifest["gate_passed"] is True
    assert manifest["ready_for_download"] is True

    manifest_file = out_dir / "voice_pack_manifest.json"
    assert manifest_file.is_file()
    persisted = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert len(persisted["variants"]) == 3

    by_id = {v["id"]: v for v in persisted["variants"]}
    assert by_id["mixed_int8"]["is_default"] is True
    assert by_id["fp32"]["is_default"] is False
    assert by_id["fp16"]["is_default"] is False

    for variant_id, entry in by_id.items():
        zip_path = out_dir / entry["bundle_filename"]
        onnx_path = in_dir / f"tupi_rc2_{variant_id}.onnx"
        assert zip_path.is_file()
        assert "url" not in entry
        assert entry["filename"] == onnx_path.name
        assert entry["sha256"] == _sha256(onnx_path)
        assert entry["sha256"] == entry["sha256"].lower() and len(entry["sha256"]) == 64
        assert entry["size_bytes"] == onnx_path.stat().st_size
        assert entry["bundle_filename"] == f"rc2_voice_pack_{variant_id}.zip"
        assert entry["bundle_sha256"] == _sha256(zip_path)
        assert entry["bundle_sha256"] == entry["bundle_sha256"].lower() and len(entry["bundle_sha256"]) == 64
        assert entry["bundle_size_bytes"] == zip_path.stat().st_size
        assert entry["gate_status"] == "PASS"
        assert entry["gate_passed"] is True
        assert entry["sfm_vs_fp32_ratio"] is not None
        assert entry["ready_for_download"] is True
        assert entry["download_url"].endswith(".onnx")
        assert entry["download_url"] == f"https://example.invalid/voice/rc2/{entry['filename']}"
        assert entry["bundle_url"] == f"https://example.invalid/voice/rc2/{entry['bundle_filename']}"
        assert isinstance(entry["metrics"], dict)

        extract_dir = tmp_path / f"extract_{variant_id}"
        extracted = safe_extract_voice_pack(zip_path, extract_dir)
        names = {p.name for p in extracted}
        assert names == {
            f"tupi_rc2_{variant_id}.onnx",
            f"tupi_rc2_{variant_id}.onnx.json",
            "tokens.txt",
            "manifest.json",
        }
        internal = json.loads((extract_dir / "manifest.json").read_text(encoding="utf-8"))
        assert internal["scales_order"] == list(SCALES_ORDER)
        assert internal["onnx_sha256"] == _sha256(onnx_path)


def test_package_subset_and_gate_pass_vs_fail(tmp_path: Path) -> None:
    pass_in = _create_synthetic_export(
        tmp_path / "pass_export",
        variants=("fp32", "mixed_int8"),
        sfm_map={"fp32": 0.10, "mixed_int8": 0.115},  # exatamente +15% => PASS
    )
    pass_manifest = package_rc2_voice_packs(pass_in, tmp_path / "pass_out")
    pass_by_id = {v["id"]: v for v in pass_manifest["variants"]}
    assert pass_manifest["gate_passed"] is True
    assert pass_by_id["mixed_int8"]["gate_status"] == "PASS"

    fail_in = _create_synthetic_export(
        tmp_path / "fail_export",
        variants=("fp32", "mixed_int8"),
        sfm_map={"fp32": 0.10, "mixed_int8": 0.116},  # +16% => FAIL
    )
    fail_manifest = package_rc2_voice_packs(fail_in, tmp_path / "fail_out")
    fail_by_id = {v["id"]: v for v in fail_manifest["variants"]}
    assert fail_manifest["gate_passed"] is False
    assert fail_manifest["ready_for_download"] is False
    assert fail_by_id["fp32"]["gate_status"] == "PASS"
    assert fail_by_id["mixed_int8"]["gate_status"] == "FAIL"
    assert "badge-fail" in (tmp_path / "fail_out" / "rc2_eval_report.html").read_text(encoding="utf-8")


def test_validation_rejects_bad_tokens_and_divergent_config(tmp_path: Path) -> None:
    in_dir = _create_synthetic_export(tmp_path / "bad_tokens", variants=("fp32",))
    # Remove o último símbolo -> 36 símbolos
    bad_tokens = "\n".join(f"{sym} {idx}" for idx, sym in enumerate(RC2_TOKENS[:-1])) + "\n"
    (in_dir / "tokens.txt").write_text(bad_tokens, encoding="utf-8")
    with pytest.raises(ValueError, match="37 símbolos"):
        validate_tokens_txt(in_dir / "tokens.txt")
    with pytest.raises(ValueError, match="37 símbolos"):
        package_rc2_voice_packs(in_dir, tmp_path / "bad_tokens_out")

    cfg = build_rc2_onnx_config()
    cfg["add_blank"] = True
    with pytest.raises(ValueError, match="add_blank"):
        validate_onnx_config(cfg)

    cfg2 = build_rc2_onnx_config()
    cfg2["encoding_mode"] = "intersperse"
    with pytest.raises(ValueError, match="encoding_mode"):
        validate_onnx_config(cfg2)

    cfg3 = build_rc2_onnx_config()
    cfg3["audio"]["sample_rate"] = 16000
    with pytest.raises(ValueError, match="sample_rate"):
        validate_onnx_config(cfg3)

    cfg4 = build_rc2_onnx_config()
    cfg4["inference"]["noise_scale"] = 0.667
    with pytest.raises(ValueError, match="noise_scale"):
        validate_onnx_config(cfg4)

    cfg5 = build_rc2_onnx_config()
    del cfg5["phoneme_id_map"]
    with pytest.raises(ValueError, match="phoneme_id_map"):
        validate_onnx_config(cfg5)


def test_html_report_has_base64_audio_dsp_columns_and_escapes_xss(tmp_path: Path) -> None:
    xss_phrase = '<script>alert("xss")</script> Kurumĩ & oka'
    in_dir = _create_synthetic_export(tmp_path / "xss_export", phrase=xss_phrase)
    out_dir = tmp_path / "xss_out"
    rc1_dir = tmp_path / "rc1"
    _make_sine_wav(rc1_dir / "01.wav", freq=350.0)

    package_rc2_voice_packs(in_dir, out_dir, rc1_wav_dir=rc1_dir)
    html_text = (out_dir / "rc2_eval_report.html").read_text(encoding="utf-8")

    assert "<audio controls" in html_text
    assert "data:audio/wav;base64," in html_text
    assert "RC1_clean" in html_text
    for col in ("SFM 3–8 kHz", "SFM vs FP32", "Razão metálica", "RTF", "RMS", "Pico", "NaNs", "Gate"):
        assert col in html_text
    assert "<script>alert(" not in html_text
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt; Kurumĩ &amp; oka" in html_text


def test_safe_extract_voice_pack_blocks_path_traversal(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        validate_safe_member_name("foo\\bar.onnx")

    bad_zip_names = [
        "../evil.txt",
        "subdir/../../evil.txt",
        "..\\evil.txt",
        "/etc/passwd",
        "C:/Windows/win.ini",
        "C:\\Windows\\win.ini",
    ]
    for name in bad_zip_names:
        with pytest.raises(ValueError):
            validate_safe_member_name(name)

        zip_path = tmp_path / f"bad_{hashlib.md5(name.encode()).hexdigest()}.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            info = zipfile.ZipInfo("placeholder")
            info.filename = name  # preserva '\\' literal no cabeçalho zip
            zf.writestr(info, b"malicious")
        dest = tmp_path / f"dest_{hashlib.md5(name.encode()).hexdigest()}"
        with pytest.raises(ValueError):
            safe_extract_voice_pack(zip_path, dest)
        assert not (tmp_path / "evil.txt").exists()
        assert not dest.exists()


def test_safe_extract_voice_pack_blocks_tampered_filesize_zip_bomb(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = b"A" * 4096
    zip_path = tmp_path / "bomb.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("tupi_rc2_fp32.onnx", payload)

    # Simula cabeçalho zip adulterado reportando file_size menor que o stream real.
    real_infolist = zipfile.ZipFile.infolist

    def _tampered_infolist(self: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
        infos = real_infolist(self)
        for info in infos:
            info.file_size = 16
        return infos

    monkeypatch.setattr(zipfile.ZipFile, "infolist", _tampered_infolist)

    # Em Python, ZipExtFile pode limitar leitura por _left; garantimos que um stream
    # maior que max_total_bytes é sempre abortado e limpo durante a cópia real.
    class _InflatingReader:
        def __init__(self, data: bytes) -> None:
            self._data = data
            self._pos = 0

        def __enter__(self) -> "_InflatingReader":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, size: int = -1) -> bytes:
            if self._pos >= len(self._data):
                return b""
            end = len(self._data) if size < 0 else min(len(self._data), self._pos + size)
            chunk = self._data[self._pos : end]
            self._pos = end
            return chunk

    monkeypatch.setattr(zipfile.ZipFile, "open", lambda self, info, mode="r": _InflatingReader(payload))

    dest = tmp_path / "bomb_dest"
    with pytest.raises(ValueError, match="limite real de extração"):
        safe_extract_voice_pack(zip_path, dest, max_total_bytes=1024)
    assert not (dest / "tupi_rc2_fp32.onnx").exists()

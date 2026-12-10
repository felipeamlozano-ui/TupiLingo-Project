"""Tests for consolidated Google Drive paths, anti-duplication lock, and dataset loader diagnostics."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path
import wave

import numpy as np
import pytest

from voice_pipeline.data_plane.colab_trainer import (
    ColabTupiVITSTrainer,
    _optional_sanitize_tupi_text,
)
from voice_pipeline.scripts.run_colab_native_loop import (
    DEFAULT_DRIVE_ROOT,
    STUDIO_V2_DRIVE_ROOT,
    _run_loop,
    drive_layout,
    flush_chunk,
    validate_consolidated_drive_root,
)
from voice_pipeline.scripts.sync_from_drive import sync_batch_from_drive


def _write_pcm16_wav(path: Path, samples: np.ndarray, sr: int = 16000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(samples * 32767.0, -32768.0, 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def test_consolidated_drive_root_and_layout(tmp_path: Path) -> None:
    expected_root = Path("/content/drive/MyDrive/TupiLingo Áudios (Organizado)")
    assert DEFAULT_DRIVE_ROOT == expected_root
    assert STUDIO_V2_DRIVE_ROOT == expected_root

    root = tmp_path / "TupiLingo Áudios (Organizado)"
    layout = drive_layout(root, tag="b41k", studio_v2=True)

    assert layout["references"] == root / "00_Referencias_Reais_Navarro"
    assert not layout["references"].exists()  # Never auto-create empty references dir
    assert layout["batches"] == root / "01_Sessoes_Por_Lote"
    assert layout["approved"] == root / "01_Sessoes_Por_Lote" / "b41k_studio_v2" / "aprovados"
    assert layout["approved_platinum"] == layout["approved"] / "platinum"
    assert layout["approved_gold"] == layout["approved"] / "gold"
    assert layout["approved_silver"] == layout["approved"] / "silver"
    assert layout["rejected"] == root / "01_Sessoes_Por_Lote" / "b41k_studio_v2" / "rejeitados"
    assert layout["mastered_base"] == root / "02_Base_Masterizada_Studio_v2"
    assert layout["checkpoints"] == root / "03_Checkpoints_VITS"
    assert layout["spectrogram_audits"] == root / "04_Auditorias_Espectrograficas"
    assert layout["manifests"] == root / "05_Manifests_e_Logs"


def test_flush_chunk_and_sync_consolidated_session_tiers(tmp_path: Path) -> None:
    root = tmp_path / "TupiLingo Áudios (Organizado)"
    layout = drive_layout(root, tag="b41k", studio_v2=True)
    work_dir = tmp_path / "work" / "b41k"
    work_dir.mkdir(parents=True, exist_ok=True)

    items = [
        {"artifact_id": "u_plat", "has_audio": True, "quality_tier": "platinum", "excluded_from_training": False},
        {"artifact_id": "u_gold", "has_audio": True, "quality_tier": "gold", "excluded_from_training": False},
        {"artifact_id": "u_silv", "has_audio": True, "quality_tier": "silver", "excluded_from_training": False},
        {"artifact_id": "u_rej", "has_audio": True, "quality_tier": "rejected", "excluded_from_training": True},
    ]
    for it in items:
        aid = it["artifact_id"]
        (work_dir / f"{aid}.wav").write_bytes(b"WAV")
        (work_dir / f"{aid}.json").write_text(json.dumps(it), encoding="utf-8")

    local_ckpt = tmp_path / "work" / "manifests" / "batch_b41k_checkpoint.jsonl"
    local_ckpt.parent.mkdir(parents=True, exist_ok=True)
    local_ckpt.write_text('{"artifact_id":"u_plat"}\n', encoding="utf-8")

    counts = flush_chunk("b41k", items, work_dir, local_ckpt, layout)
    assert counts == {"approved": 3, "rejected": 1}
    assert (layout["approved_platinum"] / "u_plat.wav").is_file()
    assert (layout["approved_gold"] / "u_gold.wav").is_file()
    assert (layout["approved_silver"] / "u_silv.wav").is_file()
    assert (layout["rejected"] / "u_rej.wav").is_file()
    assert (layout["manifests"] / "b41k_checkpoint.jsonl").is_file()

    gen_dir = tmp_path / "dashboard_gen"
    mf_dir = tmp_path / "dashboard_mf"
    synced = sync_batch_from_drive(
        layout["batches"] / "b41k_studio_v2",
        "b41k",
        generated_dir=gen_dir,
        manifests_dir=mf_dir,
    )
    assert synced == {"approved_files": 6, "rejected_files": 2, "checkpoints": 1}
    assert (gen_dir / "u_plat.wav").is_file()
    assert (gen_dir / "u_rej.wav").is_file()


def test_anti_duplication_lock_fails_without_creating_empty_dirs(tmp_path: Path) -> None:
    empty_drive = tmp_path / "EmptyDrive"
    with pytest.raises(FileNotFoundError, match="Anti-duplication lock"):
        validate_consolidated_drive_root(empty_drive)
    assert not empty_drive.exists()

    # Partial drive: references exist, checkpoint missing -> still fails and creates nothing
    partial_drive = tmp_path / "PartialDrive"
    (partial_drive / "00_Referencias_Reais_Navarro").mkdir(parents=True)
    args = argparse.Namespace(
        studio_v2=True,
        drive_root=str(partial_drive),
        legacy_drive_root=str(tmp_path / "Legacy"),
        work_dir=str(tmp_path / "work"),
        start=41,
        end=41,
        batch_size=10,
        flush_every=5,
        resume=True,
        epochs=1,
        train_batch_size=2,
        speaker="navarro",
        best_of_k=1,
    )
    with pytest.raises(FileNotFoundError, match="tupi_vits_studio_v2.pt"):
        asyncio.run(_run_loop(args))
    assert not (partial_drive / "03_Checkpoints_VITS").exists()
    assert not (partial_drive / "01_Sessoes_Por_Lote").exists()

    # Valid consolidated root passes
    (partial_drive / "03_Checkpoints_VITS").mkdir(parents=True)
    (partial_drive / "03_Checkpoints_VITS" / "tupi_vits_studio_v2.pt").write_bytes(b"ckpt")
    validate_consolidated_drive_root(partial_drive)


def test_dataset_loader_logs_exact_reason_and_path_on_failures(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    trainer = ColabTupiVITSTrainer(
        dataset_dir=tmp_path / "ds",
        checkpoints_dir=tmp_path / "ckpts",
    )

    zero_wav = tmp_path / "zero.wav"
    _write_pcm16_wav(zero_wav, np.array([], dtype=np.float32))

    bad_wav = tmp_path / "corrupt_subtype.wav"
    bad_wav.write_bytes(b"NOT_A_VALID_WAV_SUBTYPE")

    valid_wav = tmp_path / "ok.wav"
    _write_pcm16_wav(valid_wav, np.sin(np.linspace(0, 10, 1600, dtype=np.float32)) * 0.2)

    with caplog.at_level(logging.WARNING, logger="voice_pipeline.data_plane.colab_trainer"):
        assert trainer._load_sample_waveform({"utterance_id": "u_miss", "audio_path": str(tmp_path / "missing.wav")}) is None
        assert trainer._load_sample_waveform({"utterance_id": "u_zero", "audio_path": str(zero_wav)}) is None
        assert trainer._load_sample_waveform({"utterance_id": "u_bad", "audio_path": str(bad_wav)}) is None
        loaded = trainer._load_sample_waveform({"utterance_id": "u_ok", "audio_path": str(valid_wav)})

    assert loaded is not None and loaded.size == 1600
    msg = caplog.text
    assert "reason=missing_audio_file" in msg and "missing.wav" in msg
    assert "reason=zero_duration" in msg and str(zero_wav) in msg
    assert "reason=incompatible_subtype_or_decode_error" in msg and str(bad_wav) in msg


def test_manifests_and_notebook_aligned_with_consolidated_drive() -> None:
    backend_root = Path(__file__).resolve().parents[2]
    gdrive_json = json.loads(
        (backend_root / "voice_pipeline" / "data" / "dataset" / "manifests" / "gdrive_folders.json").read_text(
            encoding="utf-8"
        )
    )
    assert gdrive_json["root_name"] == "TupiLingo Áudios (Organizado)"
    assert gdrive_json["official_drive_root"] == "/content/drive/MyDrive/TupiLingo Áudios (Organizado)"
    assert gdrive_json["consolidated_paths"]["checkpoints"] == "03_Checkpoints_VITS"

    nb_text = (backend_root / "voice_pipeline" / "notebooks" / "NeuralTupi.ipynb").read_text(encoding="utf-8")
    nb = json.loads(nb_text)
    assert nb["nbformat"] == 4
    assert "/content/drive/MyDrive/TupiLingo Áudios (Organizado)" in nb_text
    assert "--studio-v2" in nb_text
    assert isinstance(_optional_sanitize_tupi_text("o-ikó"), str)

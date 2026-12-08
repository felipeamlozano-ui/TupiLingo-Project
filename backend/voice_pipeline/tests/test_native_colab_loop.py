"""Unit tests for 100% native Colab + Google Drive loop."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

from voice_pipeline.data_plane.colab_trainer import ColabTupiVITSTrainer, build_training_pool
from voice_pipeline.schemas import TrainTupiModelRequest, TrainTupiModelResponse, UtteranceItem
from voice_pipeline.scripts import run_colab_batch_1000 as batch_mod
from voice_pipeline.scripts.run_colab_native_loop import (
    drive_layout,
    flush_chunk,
    prepare_resume,
    run_finetune,
)


def _fake_wav_b64() -> str:
    return base64.b64encode(b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80>\x00\x00\x00}\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00").decode("ascii")


def test_flush_chunk_separates_approved_and_rejected_and_cleans_local(tmp_path: Path) -> None:
    drive_root = tmp_path / "drive"
    work_dir = tmp_path / "work" / "b28k"
    work_dir.mkdir(parents=True, exist_ok=True)
    layout = drive_layout(drive_root, tag="b28k")

    items = [
        {"artifact_id": "b28k_u1", "has_audio": True, "quality_tier": "platinum", "excluded_from_training": False},
        {"artifact_id": "b28k_u2", "has_audio": True, "quality_tier": "silver", "excluded_from_training": False},
        {"artifact_id": "b28k_u3", "has_audio": True, "quality_tier": "rejected", "excluded_from_training": True},
    ]
    for it in items:
        aid = it["artifact_id"]
        (work_dir / f"{aid}.wav").write_bytes(b"WAVDATA")
        (work_dir / f"{aid}.json").write_text(json.dumps(it), encoding="utf-8")

    local_ckpt = tmp_path / "work" / "manifests" / "batch_b28k_checkpoint.jsonl"
    local_ckpt.parent.mkdir(parents=True, exist_ok=True)
    local_ckpt.write_text('{"artifact_id":"b28k_u1"}\n', encoding="utf-8")

    counts = flush_chunk("b28k", items, work_dir, local_ckpt, layout)
    assert counts == {"approved": 2, "rejected": 1}
    assert (layout["approved"] / "b28k_u1.wav").is_file()
    assert (layout["approved"] / "b28k_u2.wav").is_file()
    assert (layout["rejected"] / "b28k_u3.wav").is_file()
    assert (layout["manifests"] / "b28k_checkpoint.jsonl").is_file()
    for it in items:
        aid = it["artifact_id"]
        assert not (work_dir / f"{aid}.wav").exists()
        assert not (work_dir / f"{aid}.json").exists()


def test_resume_skips_completed_ids_without_duplication(tmp_path: Path, monkeypatch: Any) -> None:
    drive_root = tmp_path / "drive"
    layout = drive_layout(drive_root, tag="b28k")
    drive_ckpt = layout["manifests"] / "b28k_checkpoint.jsonl"
    drive_ckpt.write_text(
        json.dumps({"artifact_id": "u1_b28k", "status": "APPROVED_ALL_5_GATES", "has_audio": True}) + "\n"
        + json.dumps({"artifact_id": "u2_b28k", "status": "APPROVED_ALL_5_GATES", "has_audio": True}) + "\n",
        encoding="utf-8",
    )

    local_manifests = tmp_path / "work" / "manifests"
    assert prepare_resume("b28k", layout, local_manifests) is True

    fake_utterances = [
        UtteranceItem(
            id=f"u{i}",
            variant="TUPI_CLASSICO",
            speaker_id="navarro",
            raw_text=f"aba{i}",
            ipa_phonemes="aba",
            guarani_bridge_text="ava",
        )
        for i in range(1, 6)
    ]
    monkeypatch.setattr(batch_mod, "gather_classical_tupi_utterances", lambda target_count=1000: fake_utterances[:target_count])
    monkeypatch.setattr(
        batch_mod,
        "compute_coherence_metrics",
        lambda wav, per, sim, utmos: {
            "duration_sec": 0.5,
            "per": per,
            "phoneme_accuracy_pct": 99.0,
            "speaker_sim": sim,
            "utmos": utmos,
            "coherence_alert": False,
            "coherence_reasons": [],
        },
    )

    called_ids: list[str] = []

    async def _fake_synth(item: UtteranceItem) -> dict[str, Any]:
        called_ids.append(item.id)
        return {
            "id": item.id,
            "status": "APPROVED_ALL_5_GATES",
            "failed_gate": None,
            "failure_reason": None,
            "sample_rate": 24000,
            "duration_sec": 0.5,
            "audio_b64": _fake_wav_b64(),
            "security_metrics": {"per": 0.01, "speaker_sim": 0.9, "utmos": 4.0},
            "phonetic_fidelity": {},
        }

    res = asyncio.run(
        batch_mod.run_batch_1000(
            colab_url="native",
            colab_token="",
            batch_size=10,
            max_items=5,
            resume=True,
            round_tag="b28k",
            generated_dir=tmp_path / "work" / "b28k",
            manifests_dir=local_manifests,
            dataset_root=tmp_path / "work" / "dataset",
            concurrency=1,
            synth_fn=_fake_synth,
        )
    )
    assert called_ids == ["u3", "u4", "u5"]
    lines = Path(res["checkpoint_path"]).read_text(encoding="utf-8").splitlines()
    ids = [json.loads(line)["artifact_id"] for line in lines]
    assert ids == ["u1_b28k", "u2_b28k", "u3_b28k", "u4_b28k", "u5_b28k"]


def test_run_finetune_mandatory_and_blocks_rejected(tmp_path: Path) -> None:
    drive_root = tmp_path / "drive"
    layout = drive_layout(drive_root, tag="b28k")
    local_ckpt = tmp_path / "batch_b28k_checkpoint.jsonl"
    local_ckpt.write_text("", encoding="utf-8")

    calls: list[tuple[TrainTupiModelRequest, Any]] = []

    class _FakeTrainer:
        def annotate_samples(self, anns: list[Any]) -> int:
            return len(anns)

        def train(self, req: TrainTupiModelRequest, **kwargs: Any) -> TrainTupiModelResponse:
            calls.append((req, kwargs))
            return TrainTupiModelResponse(
                status="ok",
                samples_used=10,
                epochs_completed=req.epochs,
                train_loss=2.1,
                val_loss=2.4,
                val_samples=2,
                tier_counts={"real": 1, "platinum": 5},
                device="cpu",
                elapsed_sec=0.1,
            )

    res = run_finetune(_FakeTrainer(), "b28k", local_ckpt, layout, epochs=3, batch_size=4)
    assert res.status == "ok"
    assert len(calls) == 1
    req, kwargs = calls[0]
    assert req.max_samples is None
    assert req.freeze_text_and_duration is False
    assert kwargs.get("freeze_text_and_duration") is False
    assert req.encoder_lr == 5e-6
    assert req.decoder_lr == 2e-5

    trainer = ColabTupiVITSTrainer(
        dataset_dir=layout["trainer_dataset"],
        checkpoints_dir=layout["checkpoints"],
    )
    manifest_rows = [
        {"sample_id": "ok_1", "raw_text": "aba", "source_type": "synthetic_neural", "quality_tier": "platinum", "phoneme_accuracy_pct": 99.0, "excluded_from_training": False},
        {"sample_id": "bad_1", "raw_text": "oka", "source_type": "synthetic_neural", "quality_tier": "rejected", "phoneme_accuracy_pct": 50.0, "excluded_from_training": True},
    ]
    trainer.manifest_path.write_text("\n".join(json.dumps(r) for r in manifest_rows) + "\n", encoding="utf-8")
    train_items, val_items, _ = build_training_pool(trainer.list_samples(), TrainTupiModelRequest(max_samples=None))
    all_ids = {x["sample_id"] for x in train_items + val_items}
    assert "ok_1" in all_ids
    assert "bad_1" not in all_ids

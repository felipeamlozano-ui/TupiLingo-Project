"""Unit tests for full-pool training, tier/accuracy weighting, differential LR, and deterministic hold-out."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from voice_pipeline.data_plane.colab_trainer import (
    ColabTupiVITSTrainer,
    _multires_stft_loss,
    _should_promote_checkpoint,
    build_param_groups,
    build_training_pool,
    compute_loss_weight,
    compute_val_split_hash,
    holdout_key,
    is_trainable_sample,
    weighted_mean_loss,
)
from voice_pipeline.schemas import SampleAnnotation, TrainTupiModelRequest


def test_schema_defaults() -> None:
    req = TrainTupiModelRequest()
    assert req.max_samples is None
    assert req.freeze_text_and_duration is False
    assert req.encoder_lr == pytest.approx(5e-6)
    assert req.decoder_lr == pytest.approx(2e-5)


def test_rejected_excluded_and_legacy_filtered_out() -> None:
    samples = [
        {"utterance_id": "r1", "source_type": "real", "text_tupi": "aba"},
        {"utterance_id": "p1", "quality_tier": "platinum", "text_tupi": "oka"},
        {"utterance_id": "p_excl", "quality_tier": "platinum", "excluded_from_training": True, "text_tupi": "ysy"},
        {"utterance_id": "rej", "quality_tier": "rejected", "text_tupi": "ka'a"},
        {"utterance_id": "leg", "text_tupi": "paranã"},
    ]
    assert [is_trainable_sample(s) for s in samples] == [True, True, False, False, False]

    train_items, val_items, _counts = build_training_pool(samples, TrainTupiModelRequest(val_fraction=0.5))
    all_ids = {it["utterance_id"] for it in train_items + val_items}
    assert "p_excl" not in all_ids
    assert "rej" not in all_ids
    assert "leg" not in all_ids


def test_real_repeat_and_loss_weights() -> None:
    real_s = {"utterance_id": "r1", "source_type": "real", "text_tupi": "aba"}
    plat_s = {"utterance_id": "p1", "quality_tier": "platinum", "phoneme_accuracy_pct": 99.0, "text_tupi": "oka"}
    gold_s = {"utterance_id": "g1", "quality_tier": "gold", "phoneme_accuracy_pct": 96.0, "text_tupi": "ka'a"}
    silv_s = {"utterance_id": "s1", "quality_tier": "silver", "phoneme_accuracy_pct": 94.0, "text_tupi": "ysy"}
    crit_s = {"utterance_id": "c1", "quality_tier": "platinum", "phoneme_accuracy_pct": 99.0, "ipa_expected": "tũ", "text_tupi": "tũ"}
    no_acc_s = {"utterance_id": "n1", "quality_tier": "gold", "text_tupi": "ita"}

    w_plat = compute_loss_weight(plat_s)
    w_gold = compute_loss_weight(gold_s)
    w_silv = compute_loss_weight(silv_s)
    assert w_plat == pytest.approx(0.9 * 0.99)
    assert w_gold == pytest.approx(0.7 * 0.96)
    assert w_silv == pytest.approx(0.4 * 0.94)
    assert w_plat > w_gold > w_silv
    assert compute_loss_weight(crit_s) == pytest.approx(min(1.0, 0.9 * 0.99 * 1.15))
    assert compute_loss_weight(no_acc_s) == pytest.approx(0.7 * 0.95)

    train_items, _val, _counts = build_training_pool([real_s, plat_s], TrainTupiModelRequest(val_fraction=0.0))
    real_entries = [it for it in train_items if it["utterance_id"] == "r1"]
    assert len(real_entries) == 3
    assert all(it["loss_weight"] == pytest.approx(1.0) for it in real_entries)


def test_differential_lr_param_groups() -> None:
    torch = pytest.importorskip("torch")

    class FakeVits(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.text_encoder = torch.nn.Linear(4, 4)
            self.duration_predictor = torch.nn.Linear(4, 4)
            self.decoder = torch.nn.Linear(4, 4)
            self.flow = torch.nn.Linear(4, 4)
            self.posterior_encoder = torch.nn.Linear(4, 4)

    model = FakeVits()
    req = TrainTupiModelRequest()
    groups = build_param_groups(model, req, freeze_text_and_duration=False)
    opt = torch.optim.AdamW(groups)

    assert len(opt.param_groups) == 2
    assert opt.param_groups[0]["lr"] == pytest.approx(5e-6)
    assert opt.param_groups[1]["lr"] == pytest.approx(2e-5)
    assert all(not p.requires_grad for p in model.posterior_encoder.parameters())
    assert all(p.requires_grad for p in model.text_encoder.parameters())
    assert all(p.requires_grad for p in model.decoder.parameters())


def test_deterministic_holdout_no_leakage() -> None:
    samples = [
        {
            "utterance_id": f"u_{i}",
            "quality_tier": "platinum" if i % 2 == 0 else "gold",
            "text_tupi": f"Morubixaba_{i % 100}.",
        }
        for i in range(200)
    ]
    samples.append({"utterance_id": "real_0", "source_type": "real", "text_tupi": "Morubixaba_0."})

    req = TrainTupiModelRequest(val_fraction=0.10)
    tr1, val1, _ = build_training_pool(samples, req)
    tr2, val2, _ = build_training_pool(list(reversed(samples)), req)

    assert {x["utterance_id"] for x in val1} == {x["utterance_id"] for x in val2}
    assert {x["utterance_id"] for x in tr1} == {x["utterance_id"] for x in tr2}

    val_keys = {holdout_key(x) for x in val1}
    tr_keys = {holdout_key(x) for x in tr1}
    assert val_keys.isdisjoint(tr_keys)
    assert "morubixaba_0" not in val_keys
    assert 6 <= len(val1) <= 40


def test_multires_stft_loss_reduction_none_and_weighted_mean() -> None:
    torch = pytest.importorskip("torch")
    pred = torch.randn(2, 4096)
    tgt = torch.randn(2, 4096)
    per_item = _multires_stft_loss(pred, tgt, torch, reduction="none")
    assert tuple(per_item.shape) == (2,)

    w = torch.tensor([1.0, 0.5])
    wm = weighted_mean_loss(per_item, w, torch)
    expected = (per_item[0] * 1.0 + per_item[1] * 0.5) / 1.5
    assert float(wm.item()) == pytest.approx(float(expected.item()))


def test_trainer_mock_merged_manifests_and_annotate(tmp_path: Path) -> None:
    ds_dir = tmp_path / "ds"
    ckpt_dir = tmp_path / "ckpt"
    ds_dir.mkdir(parents=True)

    (ds_dir / "torchaudio_train.jsonl").write_text(
        json.dumps({"utterance_id": "real_1", "source_type": "real", "text_tupi": "aba"}) + "\n",
        encoding="utf-8",
    )
    synth_rows = [
        {"utterance_id": f"syn_{i}", "text_tupi": f"word_{i}"}
        for i in range(25)
    ]
    (ds_dir / "manifest.jsonl").write_text(
        "\n".join(json.dumps(r) for r in synth_rows) + "\n",
        encoding="utf-8",
    )

    trainer = ColabTupiVITSTrainer(dataset_dir=ds_dir, checkpoints_dir=ckpt_dir)
    anns = [
        SampleAnnotation(
            utterance_id=f"syn_{i}",
            quality_tier="platinum" if i % 2 == 0 else "gold",
            phoneme_accuracy_pct=98.5,
        )
        for i in range(25)
    ]
    assert trainer.annotate_samples(anns) == 25

    resp = trainer.train(TrainTupiModelRequest(), mode="TEST_MOCK")
    assert resp.status == "completed"
    assert resp.tier_counts["real"] == 1
    assert resp.val_loss is not None
    assert resp.train_loss == resp.final_loss


def test_holdout_key_canonical_stability_and_val_split_hash() -> None:
    s1 = {"utterance_id": "u1", "quality_tier": "platinum", "text_tupi": "  Ka’a   pora! "}
    s2 = {"utterance_id": "u1", "quality_tier": "platinum", "text_tupi": "ka'a pora"}
    s3 = {
        "utterance_id": "u1",
        "quality_tier": "platinum",
        "raw_text": "Ka’a pora!",
        "text_tupi": "ka'a porang",
    }
    assert holdout_key(s1) == "ka'a pora"
    assert holdout_key(s2) == "ka'a pora"
    assert holdout_key(s3) == "ka'a pora"

    val_a = [
        {"utterance_id": "u1", "text_tupi": "aba"},
        {"utterance_id": "u2", "text_tupi": "oka"},
    ]
    val_b = list(reversed(val_a))
    assert compute_val_split_hash(val_a) == compute_val_split_hash(val_b)


def test_prepare_items_tracks_skipped_by_reason(tmp_path: Path) -> None:
    import io
    import wave

    ds_dir = tmp_path / "ds"
    ckpt_dir = tmp_path / "ckpt"
    audio_dir = ds_dir / "audio"
    audio_dir.mkdir(parents=True)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x01\x00" * 1600)
    valid_wav = audio_dir / "ok.wav"
    valid_wav.write_bytes(buf.getvalue())

    zero_buf = io.BytesIO()
    with wave.open(zero_buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"")
    empty_wav = audio_dir / "empty.wav"
    empty_wav.write_bytes(zero_buf.getvalue())

    trainer = ColabTupiVITSTrainer(dataset_dir=ds_dir, checkpoints_dir=ckpt_dir)
    items = [
        {"utterance_id": "ok_1", "audio_path": str(valid_wav), "guarani_bridge": "ava"},
        {"utterance_id": "miss_1", "audio_path": str(audio_dir / "missing.wav"), "guarani_bridge": "oka"},
        {"utterance_id": "zero_1", "audio_path": str(empty_wav), "guarani_bridge": "ysy"},
        {"utterance_id": "notext_1", "audio_path": str(valid_wav), "text_tupi": ""},
    ]
    prepared, stats = trainer._prepare_items_with_stats(items)
    assert len(prepared) == 1
    assert stats["pool_total"] == 4
    assert stats["loaded_ok"] == 1
    assert stats["samples_used"] == 1
    assert stats["skipped_by_reason"] == {
        "missing_audio_file": 1,
        "zero_duration": 1,
        "empty_text_input": 1,
    }


def test_evaluate_val_holdout_and_reload_train_state_studio_v2(tmp_path: Path) -> None:
    ds_dir = tmp_path / "ds"
    ckpt_dir = tmp_path / "ckpt"
    ds_dir.mkdir(parents=True)

    rows = [
        {"utterance_id": f"syn_{i}", "quality_tier": "platinum", "text_tupi": f"word_{i}"}
        for i in range(40)
    ]
    (ds_dir / "manifest.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n",
        encoding="utf-8",
    )

    trainer = ColabTupiVITSTrainer(dataset_dir=ds_dir, checkpoints_dir=ckpt_dir)
    req = TrainTupiModelRequest(
        checkpoint_name="tupi_vits_studio_v2.pt",
        val_fraction=0.15,
        min_val_samples=10,
    )
    res = trainer.evaluate_val_holdout(req, mode="TEST_MOCK")
    assert res["status"] == "evaluated"
    assert res["val_samples"] >= 10
    assert len(res["val_split_hash"]) == 64
    assert not (ckpt_dir / "tupi_vits_studio_v2.pt").exists()

    state_path = ckpt_dir / "train_state_studio_v2.json"
    loaded = json.loads(state_path.read_text(encoding="utf-8"))
    assert loaded["best_val_loss"] == pytest.approx(res["best_val_loss"])
    assert loaded["val_samples"] == res["val_samples"]
    assert loaded["val_split_hash"] == res["val_split_hash"]
    assert loaded["recalibrated_at"] == res["recalibrated_at"]

    assert _should_promote_checkpoint(0.25, loaded["val_samples"], state_path) is True
    reloaded = json.loads(state_path.read_text(encoding="utf-8"))
    assert reloaded["best_val_loss"] == pytest.approx(0.25)
    assert reloaded["val_samples"] == res["val_samples"]
    assert reloaded["val_split_hash"] == res["val_split_hash"]
    assert reloaded["recalibrated_at"] == res["recalibrated_at"]


def test_annotate_samples_no_cross_batch_or_real_downgrade(tmp_path: Path) -> None:
    ds_dir = tmp_path / "dataset"
    ckpt_dir = tmp_path / "checkpoints"
    ds_dir.mkdir(parents=True, exist_ok=True)
    ckpt_dir.mkdir(parents=True, exist_ok=True)

    rows = [
        {"utterance_id": "utt_01", "source_type": "real", "text_tupi": "aba"},
        {"utterance_id": "utt_02", "source_type": "synthetic", "quality_tier": "platinum", "text_tupi": "oka"},
        {"utterance_id": "utt_02_b41k", "source_type": "synthetic", "quality_tier": "gold", "text_tupi": "ka'a"},
    ]
    manifest = ds_dir / "manifest.jsonl"
    manifest.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    trainer = ColabTupiVITSTrainer(dataset_dir=ds_dir, checkpoints_dir=ckpt_dir)
    trainer.annotate_samples([
        {"utterance_id": "utt_01", "quality_tier": "silver", "excluded_from_training": True},
        {"utterance_id": "utt_02_b44k", "quality_tier": "silver", "excluded_from_training": True},
    ])

    after = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_id = {r["utterance_id"]: r for r in after}
    assert by_id["utt_01"]["source_type"] == "real"
    assert by_id["utt_01"].get("excluded_from_training", False) is False
    assert by_id["utt_02"]["quality_tier"] == "platinum"
    assert by_id["utt_02"].get("excluded_from_training", False) is False
    assert by_id["utt_02_b41k"]["quality_tier"] == "gold"


def test_sync_studio_v2_training_pool_repairs_downgraded_rows(tmp_path: Path) -> None:
    from voice_pipeline.scripts.run_colab_native_loop import sync_studio_v2_training_pool

    drive_root = tmp_path / "drive"
    manifests_dir = drive_root / "05_Manifests_e_Logs"
    base_dir = manifests_dir / "trainer_dataset_studio_v2"
    mastered_dir = drive_root / "02_Base_Masterizada_Studio_v2"
    batches_dir = drive_root / "01_Sessoes_Por_Lote"
    plat_dir = batches_dir / "b41k_studio_v2" / "aprovados" / "platinum"
    ds_dir = tmp_path / "trainer_ds"
    ckpt_dir = tmp_path / "checkpoints"

    for d in (base_dir, mastered_dir, plat_dir, ds_dir, ckpt_dir):
        d.mkdir(parents=True, exist_ok=True)

    real_wav = mastered_dir / "real_01.wav"
    gold_wav = mastered_dir / "gold_01.wav"
    b41_wav = plat_dir / "utt_b41k_01.wav"
    for w in (real_wav, gold_wav, b41_wav):
        w.write_bytes(b"RIFF")

    (base_dir / "manifest.jsonl").write_text(
        "\n".join([
            json.dumps({"utterance_id": "real_01", "source_type": "real", "audio_path": str(real_wav), "text": "aba"}),
            json.dumps({"utterance_id": "gold_01", "source_type": "synthetic", "quality_tier": "gold", "audio_path": str(gold_wav), "text": "oka"}),
        ]) + "\n",
        encoding="utf-8",
    )

    trainer = ColabTupiVITSTrainer(dataset_dir=ds_dir, checkpoints_dir=ckpt_dir)
    trainer.manifest_path.write_text(
        "\n".join([
            json.dumps({"utterance_id": "gold_01", "source_type": "synthetic", "quality_tier": "silver", "excluded_from_training": True, "audio_path": str(gold_wav)}),
            json.dumps({"utterance_id": "utt_b41k_01", "source_type": "synthetic", "quality_tier": "silver", "excluded_from_training": True, "audio_path": str(b41_wav)}),
        ]) + "\n",
        encoding="utf-8",
    )

    counts = sync_studio_v2_training_pool(
        {"manifests": manifests_dir, "mastered_base": mastered_dir, "batches": batches_dir},
        trainer,
    )
    assert counts == {"real": 1, "platinum": 1, "gold": 1, "total": 3}


def test_collect_batch_spectral_metrics_nested_schema(tmp_path: Path) -> None:
    from voice_pipeline.scripts.run_colab_native_loop import _collect_batch_spectral_metrics

    batches_dir = tmp_path / "batches"
    plat_dir = batches_dir / "b46k_studio_v2" / "aprovados" / "platinum"
    gold_dir = batches_dir / "b46k_studio_v2" / "aprovados" / "gold"
    plat_dir.mkdir(parents=True, exist_ok=True)
    gold_dir.mkdir(parents=True, exist_ok=True)

    (plat_dir / "s1.json").write_text(json.dumps({
        "coherence_metrics": {"utmos": 3.95, "speaker_sim": 0.54, "phoneme_accuracy_pct": 98.0},
        "validation": {
            "security_metrics": {
                "diagnostics": {
                    "spectral_metrics": {"metallic_harshness_score": 0.19, "abrupt_end_cut": False}
                }
            }
        },
    }), encoding="utf-8")
    (gold_dir / "s2.json").write_text(json.dumps({
        "validation": {
            "security_metrics": {
                "utmos": 3.55,
                "speaker_sim": 0.46,
                "diagnostics": {
                    "spectral_metrics": {"metallic_harshness_score": 0.25, "abrupt_end_cut": True}
                },
            }
        },
        "dataset_sample": {"phoneme_accuracy_pct": 94.0},
    }), encoding="utf-8")

    metrics = _collect_batch_spectral_metrics({"batches": batches_dir}, "b46k")
    assert metrics["mean_utmos"] == pytest.approx(3.75)
    assert metrics["speaker_sim"] == pytest.approx(0.5)
    assert metrics["phoneme_accuracy"] == pytest.approx(96.0)
    assert metrics["metallic_harshness"] == pytest.approx(0.22)
    assert metrics["abrupt_end_cuts"] == 1


def test_convergence_report_syncs_best_val_with_train_state(tmp_path: Path) -> None:
    from voice_pipeline.scripts.run_colab_native_loop import update_convergence_report

    manifests_dir = tmp_path / "manifests"
    ckpts_dir = tmp_path / "checkpoints"
    manifests_dir.mkdir(parents=True, exist_ok=True)
    ckpts_dir.mkdir(parents=True, exist_ok=True)

    (ckpts_dir / "train_state_studio_v2.json").write_text(
        json.dumps({"best_val_loss": 3.439637, "val_samples": 68}),
        encoding="utf-8",
    )

    legacy_state = {
        "best_val_loss": 2.409554,
        "stagnant_batches": 5,
        "lr_halved": True,
        "stagnant_after_halve": 2,
        "lr_scale": 0.5,
        "status": "RUNNING",
    }
    report, new_state = update_convergence_report(
        {"manifests": manifests_dir, "checkpoints": ckpts_dir},
        {"batch_tag": "b48k", "val_loss": 3.35, "train_loss": 2.1, "platinum_gold_pct": 3.0},
        legacy_state,
    )
    assert new_state["best_val_loss"] == pytest.approx(3.35)
    assert new_state["stagnant_batches"] == 0
    assert new_state["stagnant_after_halve"] == 0
    assert report["state"]["best_val_loss"] == pytest.approx(3.35)

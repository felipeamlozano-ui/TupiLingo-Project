"""Unit tests for full-pool training, tier/accuracy weighting, differential LR, and deterministic hold-out."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from voice_pipeline.data_plane.colab_trainer import (
    ColabTupiVITSTrainer,
    _multires_stft_loss,
    build_param_groups,
    build_training_pool,
    compute_loss_weight,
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

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from voice_pipeline.data_plane.colab_trainer import (
    ColabTupiVITSTrainer,
    TrainTupiModelRequest,
    build_training_pool,
)
from voice_pipeline.data_plane.native_service import NativeSynthesisService, SynthesizeAndVerifyRequest
from voice_pipeline.phonetic_engine.verification.adaptive_filter import (
    AdaptiveCurriculumFilter,
    CurriculumThresholds,
)
from voice_pipeline.scripts.run_colab_native_loop import run_backfill_drive
from voice_pipeline.scripts.upload_history_to_drive import sync_history_to_drive


def test_native_loop_records_matching_utterance_id_for_finetune(tmp_path: Path) -> None:
    trainer = ColabTupiVITSTrainer(
        dataset_dir=tmp_path / "ds",
        checkpoints_dir=tmp_path / "ckpt",
    )
    trainer.record_approved_sample(
        utterance_id="u1_b28k",
        text_tupi="xe rory",
        guarani_bridge="che rory",
        ipa_expected="ʃ e ɾ o ɾ ɨ",
        speaker_id="navarro",
        audio_bytes=b"RIFF0000WAVEfmt ",
        audio_format="wav",
        sample_rate=24000,
    )
    trainer.record_approved_sample(
        utterance_id="u2",
        text_tupi="xe rory",
        guarani_bridge="che rory",
        ipa_expected="ʃ e ɾ o ɾ ɨ",
        speaker_id="navarro",
        audio_bytes=b"RIFF0000WAVEfmt ",
        audio_format="wav",
        sample_rate=24000,
    )
    updated = trainer.annotate_samples(
        [
            {"utterance_id": "u1_b28k", "quality_tier": "platinum", "phoneme_accuracy_pct": 99.0},
            {"utterance_id": "u2_b28k", "quality_tier": "gold", "phoneme_accuracy_pct": 96.0},
        ]
    )
    assert updated == 2
    pool, _, tiers = build_training_pool(trainer.list_samples(), TrainTupiModelRequest(max_samples=None))
    assert len(pool) == 2
    assert tiers["platinum"] == 1
    assert tiers["gold"] == 1


def test_backfill_indexes_drive_approved_batches(tmp_path: Path) -> None:
    drive_root = tmp_path / "drive"
    approved_dir = drive_root / "01_Sessoes_Por_Lote" / "b28k_studio_v2" / "aprovados" / "platinum"
    approved_dir.mkdir(parents=True)
    (drive_root / "05_Manifests_e_Logs").mkdir(parents=True)
    (approved_dir / "u1_b28k.wav").write_bytes(b"RIFF0000WAVEfmt ")
    (approved_dir / "u1_b28k.json").write_text(
        json.dumps(
            {
                "artifact_id": "u1_b28k",
                "raw_text": "xe rory",
                "ipa_phonemes": "ʃ e ɾ o ɾ ɨ",
                "quality_tier": "platinum",
                "phoneme_accuracy_pct": 99.0,
            }
        ),
        encoding="utf-8",
    )

    summary = run_backfill_drive(drive_root)
    assert summary["indexed_approved"] == 1
    assert summary["platinum"] == 1


def test_adaptive_filter_platinum_above_gold(tmp_path: Path) -> None:
    flt = AdaptiveCurriculumFilter(state_path=tmp_path / "curriculum_state.json")
    assert flt.classify_tier(0.99) == "platinum"
    assert flt.classify_tier(0.96) == "gold"
    assert flt.classify_tier(0.91) == "silver"
    assert flt.classify_tier(0.89) == "rejected"

    tight = AdaptiveCurriculumFilter(
        state_path=tmp_path / "curriculum_tight.json",
        thresholds=CurriculumThresholds(min_phoneme_acc=0.932333),
    )
    assert tight.classify_tier(0.91) == "rejected"
    assert tight.classify_tier(0.96) == "gold"


def test_upload_history_sets_utterance_id_and_text_tupi(tmp_path: Path) -> None:
    voice_root = tmp_path / "vp"
    real_dir = voice_root / "data" / "dataset" / "real" / "navarro"
    real_dir.mkdir(parents=True)
    (real_dir / "xe_rory.wav").write_bytes(b"RIFF0000WAVEfmt ")

    dst = tmp_path / "drive"
    counts = sync_history_to_drive(dst, voice_root=voice_root)
    assert counts["real_copied"] == 1

    manifest = (dst / "trainer_dataset" / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    row = json.loads(manifest[0])
    assert row["utterance_id"] == "real_xe_rory"
    assert row["sample_id"] == "real_xe_rory"
    assert row["text_tupi"] == "xe rory"


def test_best_of_k_varies_candidate_params(tmp_path: Path) -> None:
    trainer = ColabTupiVITSTrainer(
        dataset_dir=tmp_path / "ds",
        checkpoints_dir=tmp_path / "ckpt",
    )
    service = NativeSynthesisService(trainer=trainer)
    seen: list[tuple[float | None, float | None]] = []

    async def _fake_synth(
        req: SynthesizeAndVerifyRequest,
        *,
        record_sample: bool = True,
        noise_scale: float | None = None,
        speaking_rate_delta: float | None = None,
    ) -> dict:
        seen.append((noise_scale, speaking_rate_delta))
        return {
            "status": "REJECTED_LOW_QUALITY",
            "security_metrics": {"per": 0.08, "speaker_sim": 0.75, "utmos": 3.5},
        }

    service.synthesize_and_verify = _fake_synth  # type: ignore[method-assign]
    req = SynthesizeAndVerifyRequest(
        id="u1_b33k",
        variant="TUPI_CLASSICO",
        speaker_id="navarro",
        raw_text="xe rory",
        ipa_phonemes="ʃ e ɾ o ɾ ɨ",
        engine="mms_grn_seedvc",
        audio_format="wav",
    )
    asyncio.run(service.synthesize_best_of_k(req, k=3))
    assert seen == [(0.60, 0.0), (0.50, -0.03), (0.72, 0.02)]

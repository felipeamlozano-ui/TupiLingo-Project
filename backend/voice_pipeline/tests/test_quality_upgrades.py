"""Unit tests for voice quality, Navarro timbre, Stage2 cleanup, Best-of-3, and val_loss gate."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import numpy as np

from voice_pipeline.data_plane.colab_trainer import _should_promote_checkpoint
from voice_pipeline.data_plane.native_service import NativeSynthesisService
from voice_pipeline.data_plane.stage2_enhancer import Stage2AcousticEnhancer
from voice_pipeline.schemas import SynthesizeAndVerifyRequest
from voice_pipeline.scripts.upload_history_to_drive import sync_history_to_drive


def test_navarro_speaker_resolvable() -> None:
    ref_dir = Path(__file__).resolve().parent.parent / "reference_speakers"
    data = json.loads((ref_dir / "speakers_manifest.json").read_text(encoding="utf-8"))
    by_id = {s["speaker_id"]: s for s in data["speakers"]}
    assert "navarro" in by_id
    assert (ref_dir / str(by_id["navarro"]["file"])).is_file()


def test_upload_history_idempotent(tmp_path: Path) -> None:
    voice_root = tmp_path / "voice"
    real_dir = voice_root / "data" / "dataset" / "real" / "navarro"
    real_dir.mkdir(parents=True)
    (real_dir / "nav_01.wav").write_bytes(b"WAV1")

    manifests_dir = voice_root / "data" / "dataset" / "manifests"
    manifests_dir.mkdir(parents=True)
    (manifests_dir / "batch_b1k_checkpoint.jsonl").write_text('{"artifact_id":"a1"}\n', encoding="utf-8")

    dst = tmp_path / "drive"
    r1 = sync_history_to_drive(dst, voice_root=voice_root)
    assert r1["real_copied"] == 1
    assert r1["manifests_copied"] == 1
    r2 = sync_history_to_drive(dst, voice_root=voice_root)
    assert r2["real_copied"] == 0
    assert r2["manifests_copied"] == 0


def test_best_of_k_picks_highest_and_records_only_winner(tmp_path: Path, monkeypatch: Any) -> None:
    recorded: list[str] = []

    class _FakeTrainer:
        def record_approved_sample(self, sample_id: str, *args: Any, **kwargs: Any) -> None:
            recorded.append(sample_id)

    svc = NativeSynthesisService(mode="MOCK", trainer=_FakeTrainer())  # type: ignore[arg-type]
    cands = [
        {"status": "APPROVED_ALL_5_GATES", "sample_rate": 24000, "audio_b64": base64.b64encode(b"A").decode(), "security_metrics": {"per": 0.05, "speaker_sim": 0.6, "utmos": 3.8}, "phonetic_fidelity": {}},
        {"status": "APPROVED_ALL_5_GATES", "sample_rate": 24000, "audio_b64": base64.b64encode(b"B").decode(), "security_metrics": {"per": 0.01, "speaker_sim": 0.85, "utmos": 4.2}, "phonetic_fidelity": {}},
        {"status": "APPROVED_ALL_5_GATES", "sample_rate": 24000, "audio_b64": base64.b64encode(b"C").decode(), "security_metrics": {"per": 0.04, "speaker_sim": 0.7, "utmos": 4.0}, "phonetic_fidelity": {}},
    ]
    idx = 0

    async def _fake_sv(req: SynthesizeAndVerifyRequest, *, record_sample: bool = True) -> dict[str, Any]:
        nonlocal idx
        assert record_sample is False
        out = dict(cands[idx])
        idx += 1
        return out

    monkeypatch.setattr(svc, "synthesize_and_verify", _fake_sv)
    req = SynthesizeAndVerifyRequest(id="u_best", variant="TUPI_CLASSICO", speaker_id="navarro", raw_text="aba", ipa_phonemes="aba")
    res = asyncio.run(svc.synthesize_best_of_k(req, k=3))
    assert res["best_of_k"]["attempts"] == 2  # early stop on platinum (per=0.01 -> acc=0.99 >= 0.98)
    assert recorded == ["u_best"]


def test_stage2_hpf_declick_and_true_peak() -> None:
    sr = 24000
    t = np.linspace(0, 0.5, int(sr * 0.5), endpoint=False)
    rumble = 0.5 * np.sin(2 * np.pi * 30.0 * t)
    voice = 0.2 * np.sin(2 * np.pi * 220.0 * t)
    sig = rumble + voice
    sig[3000] = 5.0  # click spike

    enh = Stage2AcousticEnhancer(mode="MOCK")
    out, _, out_sr = enh.condition_waveform(sig, sr)
    assert out_sr == 24000
    assert np.max(np.abs(out)) <= 0.90


def test_should_promote_checkpoint_gate(tmp_path: Path) -> None:
    state = tmp_path / "train_state.json"
    assert _should_promote_checkpoint(2.50, 25, state) is True
    assert _should_promote_checkpoint(2.40, 25, state) is True
    assert _should_promote_checkpoint(2.60, 25, state) is False  # > 2.40 * 1.02
    assert _should_promote_checkpoint(2.42, 25, state) is True   # <= 2.40 * 1.02

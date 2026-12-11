"""Unit tests for Studio v2 spectrogram_auditor and audio_mastering."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
from scipy import signal

from voice_pipeline.audio.audio_mastering import (
    STUDIO_V2_MASTERING_VERSION,
    TARGET_LUFS,
    TARGET_SAMPLE_RATE,
    TRAILING_POST_SPEECH_PAD_MS,
    TRUE_PEAK_LIMIT_DBTP,
    build_navarro_ltas_profile,
    is_already_mastered,
    master_audio_file,
    master_waveform,
    measure_integrated_lufs,
    measure_true_peak_dbtp,
)
from voice_pipeline.audio.spectrogram_auditor import (
    NAVARRO_REAL_DIR,
    audit_audio_file,
    audit_waveform,
    build_navarro_spectral_profile,
    compare_against_navarro,
    evaluate_phrase_completeness,
    generate_pre_b41k_comparison,
)


def _synth_vowel_like(
    duration_sec: float = 1.0,
    sr: int = TARGET_SAMPLE_RATE,
    f0: float = 135.0,
    formants: tuple[float, float, float] = (520.0, 1450.0, 2550.0),
) -> np.ndarray:
    """Synthesize a voiced vowel-like signal with F1, F2, F3 resonances via glottal pulse train."""
    n = int(round(duration_sec * sr))
    t = np.arange(n, dtype=np.float64) / float(sr)
    # Band-limited pulse train
    exc = np.zeros(n, dtype=np.float64)
    for h in range(1, 25):
        if h * f0 < 0.45 * sr:
            exc += np.sin(2.0 * math.pi * h * f0 * t) / math.sqrt(h)
    exc /= max(1e-6, float(np.max(np.abs(exc))))

    y = exc.copy()
    for fc, bw in zip(formants, (70.0, 110.0, 160.0)):
        r = math.exp(-math.pi * bw / sr)
        theta = 2.0 * math.pi * fc / sr
        a = np.array([1.0, -2.0 * r * math.cos(theta), r * r], dtype=np.float64)
        b = np.array([1.0 - r], dtype=np.float64)
        y = signal.lfilter(b, a, y)
    y /= max(1e-6, float(np.max(np.abs(y)))) * 2.0
    return y


def test_spectrogram_auditor_metrics_and_formants() -> None:
    sr = TARGET_SAMPLE_RATE
    vowel = _synth_vowel_like(1.0, sr=sr, f0=140.0, formants=(500.0, 1500.0, 2600.0))
    # Add subgrave rumble (45 Hz) + metallic harshness (5.8 kHz)
    t = np.arange(len(vowel), dtype=np.float64) / float(sr)
    rumble = 0.25 * np.sin(2.0 * math.pi * 45.0 * t)
    harsh = 0.12 * np.sin(2.0 * math.pi * 5800.0 * t)
    noisy = vowel + rumble + harsh

    res = audit_waveform(noisy, sr)
    assert res.duration_sec == pytest.approx(1.0, abs=0.02)
    assert res.subgrave_energy_db > -25.0
    assert res.f1_median_hz > 250.0
    assert res.f2_median_hz > res.f1_median_hz + 250.0
    assert res.f3_median_hz > res.f2_median_hz + 300.0
    assert res.formant_integrity_score > 0.5
    assert res.harshness_spectral_flatness >= 0.0
    assert res.abrupt_end_cut is True  # No trailing silence pad


def test_prosodic_break_vs_glottal_stop_detection() -> None:
    sr = TARGET_SAMPLE_RATE
    seg = _synth_vowel_like(0.4, sr=sr)
    glottal_gap = np.zeros(int(0.080 * sr), dtype=np.float64)  # 80 ms glottal stop /ʔ/
    long_break = np.zeros(int(0.240 * sr), dtype=np.float64)   # 240 ms prosodic break (>180 ms)
    pad = np.zeros(int(0.060 * sr), dtype=np.float64)

    with_glottal = np.concatenate([pad, seg, glottal_gap, seg, pad])
    res_glottal = audit_waveform(with_glottal, sr)
    assert res_glottal.prosodic_break_count == 0
    assert res_glottal.has_prosodic_break is False
    assert res_glottal.glottal_pause_count >= 1
    assert res_glottal.abrupt_end_cut is False

    with_break = np.concatenate([pad, seg, long_break, seg, pad])
    res_break = audit_waveform(with_break, sr)
    assert res_break.prosodic_break_count == 1
    assert res_break.has_prosodic_break is True
    assert res_break.max_internal_silence_ms >= 200.0


def test_mastering_subgrave_lufs_true_peak_and_glottal_preservation() -> None:
    sr = TARGET_SAMPLE_RATE
    seg = _synth_vowel_like(0.5, sr=sr)
    t_seg = np.arange(len(seg), dtype=np.float64) / float(sr)
    seg_harsh = seg + 0.15 * np.sin(2.0 * math.pi * 5500.0 * t_seg)
    glottal_gap = np.zeros(int(0.080 * sr), dtype=np.float64)
    raw = np.concatenate([seg_harsh, glottal_gap, seg_harsh])
    t = np.arange(len(raw), dtype=np.float64) / float(sr)
    # Inject DC offset and 40 Hz subgrave rumble across the recording
    raw = raw + 0.08 + 0.06 * np.sin(2.0 * math.pi * 40.0 * t)

    raw_audit = audit_waveform(raw, sr)
    mastered, meta = master_waveform(raw, sr)
    mastered_2, _ = master_waveform(raw, sr)

    # Deterministic float32 16 kHz output
    assert mastered.dtype == np.float32
    assert np.allclose(mastered, mastered_2, atol=1e-7)
    assert meta["sample_rate"] == TARGET_SAMPLE_RATE

    # Integrated loudness -20.0 LUFS and True Peak <= -1.0 dBTP
    lufs = measure_integrated_lufs(mastered, sr)
    tp_db = measure_true_peak_dbtp(mastered, oversample=4)
    assert lufs == pytest.approx(TARGET_LUFS, abs=0.5)
    assert tp_db <= TRUE_PEAK_LIMIT_DBTP + 0.01

    # Subgrave (<80 Hz) dramatically reduced & edges clean (>=50 ms silence pad)
    mast_audit = audit_waveform(mastered, sr)
    assert mast_audit.subgrave_energy_db < raw_audit.subgrave_energy_db - 12.0
    assert mast_audit.abrupt_end_cut is False
    assert np.max(np.abs(mastered[: int(0.045 * sr)])) < 1e-6
    assert np.max(np.abs(mastered[-int(0.045 * sr) :])) < 1e-6

    # Glottal pause (~80 ms) preserved without turning into a >180 ms prosodic break
    assert mast_audit.glottal_pause_count >= 1
    assert mast_audit.prosodic_break_count == 0
    assert abs(meta["boxiness_eq_delta_db"]) <= 2.5
    assert meta["max_eq_abs_db"] <= 2.5


def test_pre_b41k_comparison_and_navarro_profile(tmp_path: Path) -> None:
    if not NAVARRO_REAL_DIR.exists():
        pytest.skip("Navarro real dataset directory not present")

    ltas_path = tmp_path / "navarro_ltas_profile.json"
    ltas_prof = build_navarro_ltas_profile(NAVARRO_REAL_DIR, output_path=ltas_path, max_files=8)
    assert ltas_prof["num_recordings"] >= 1
    assert ltas_path.exists()

    spec_prof = build_navarro_spectral_profile(NAVARRO_REAL_DIR, max_files=8)
    assert "metrics_summary" in spec_prof

    raw_paths: list[Path] = []
    mast_paths: list[Path] = []
    import soundfile as sf

    for i in range(2):
        raw_wav = tmp_path / f"raw_{i}.wav"
        mast_wav = tmp_path / f"mast_{i}.wav"
        sig = _synth_vowel_like(0.6)
        sf.write(str(raw_wav), sig, TARGET_SAMPLE_RATE, subtype="FLOAT")
        master_audio_file(raw_wav, mast_wav, navarro_profile=ltas_prof)
        raw_paths.append(raw_wav)
        mast_paths.append(mast_wav)

    report = generate_pre_b41k_comparison(
        raw_paths=raw_paths,
        mastered_paths=mast_paths,
        navarro_profile_or_dir=spec_prof,
        output_png_path=tmp_path / "pre_b41k_comparison.png",
        output_json_path=tmp_path / "pre_b41k_spectral_report.json",
    )
    assert (tmp_path / "pre_b41k_spectral_report.json").exists()
    loaded = json.loads((tmp_path / "pre_b41k_spectral_report.json").read_text(encoding="utf-8"))
    assert "mastering_deltas" in loaded
    assert "raw_vs_navarro_deltas" in loaded
    assert "mastered_vs_navarro_deltas" in loaded
    deltas = compare_against_navarro(audit_audio_file(mast_paths[0]), spec_prof)
    assert "delta_boxiness_index_db" in deltas


def test_studio_v2_strict_folder_isolation(tmp_path: Path) -> None:
    from voice_pipeline.scripts.run_colab_native_loop import (
        _assert_not_legacy_write,
        drive_layout,
    )

    legacy_root = tmp_path / "Tupi Áudios"
    legacy_root.mkdir(parents=True)
    v2_root = tmp_path / "Tupi Áudios Studio v2"

    with pytest.raises(PermissionError):
        _assert_not_legacy_write(legacy_root / "checkpoints" / "tupi_vits_api_v1.pt", legacy_root, studio_v2=True)

    with pytest.raises(PermissionError):
        _assert_not_legacy_write(legacy_root, legacy_root, studio_v2=True)

    # Writes inside Studio v2 root are allowed and do not touch legacy_root
    _assert_not_legacy_write(v2_root / "checkpoints" / "tupi_vits_studio_v2.pt", legacy_root, studio_v2=True)
    layout = drive_layout(v2_root, studio_v2=True)
    assert layout["mastered_base"].exists()
    assert (layout["mastered_base"] / "real").exists()
    assert (layout["mastered_base"] / "platinum").exists()
    assert (layout["mastered_base"] / "gold").exists()
    assert layout["final_samples"].exists()
    assert list(legacy_root.iterdir()) == []


def test_studio_v2_build_training_pool_blocks_silver_and_rejected() -> None:
    from voice_pipeline.data_plane.colab_trainer import build_training_pool
    from voice_pipeline.schemas import TrainTupiModelRequest

    samples = [
        {"utterance_id": "r1", "source_type": "real", "quality_tier": "real", "text_tupi": "aba", "audio_path": "r1.wav"},
        {"utterance_id": "p1", "source_type": "synth", "quality_tier": "platinum", "text_tupi": "sy", "audio_path": "p1.wav"},
        {"utterance_id": "g1", "source_type": "synth", "quality_tier": "gold", "text_tupi": "ka", "audio_path": "g1.wav"},
        {"utterance_id": "s1", "source_type": "synth", "quality_tier": "silver", "text_tupi": "ita", "audio_path": "s1.wav"},
        {"utterance_id": "x1", "source_type": "synth", "quality_tier": "rejected", "text_tupi": "oka", "audio_path": "x1.wav"},
    ]
    req = TrainTupiModelRequest(
        include_tiers=["real", "platinum", "gold"],
        val_fraction=0.0,
        real_repeat=1,
    )
    train_items, val_items, counts = build_training_pool(samples, req)
    all_tiers = {item["tier"] for item in (train_items + val_items)}
    assert "silver" not in all_tiers
    assert "rejected" not in all_tiers
    assert counts["silver"] == 0
    assert all_tiers == {"real", "platinum", "gold"}
    assert len(train_items) == 3


def test_master_audio_file_strict_pcm16_and_trailing_padding(tmp_path: Path) -> None:
    import soundfile as sf

    sr = TARGET_SAMPLE_RATE
    speech = _synth_vowel_like(0.45, sr=sr)
    # Append a quiet glottal release 40 ms after speech end to verify 120-150 ms tail preservation
    gap = np.zeros(int(0.040 * sr), dtype=np.float64)
    release = 0.05 * _synth_vowel_like(0.030, sr=sr)
    raw = np.concatenate([speech, gap, release])

    raw_wav = tmp_path / "raw_pcm.wav"
    out_wav = tmp_path / "mastered_pcm.wav"
    sf.write(str(raw_wav), raw, sr, subtype="FLOAT")

    meta = master_audio_file(raw_wav, out_wav)
    info = sf.info(str(out_wav))
    assert info.subtype == "PCM_16"
    assert info.samplerate == TARGET_SAMPLE_RATE
    assert info.channels == 1
    assert meta["subtype"] == "PCM_16"
    assert 120.0 <= meta["trailing_post_speech_pad_ms"] <= 150.0
    assert TRAILING_POST_SPEECH_PAD_MS == meta["trailing_post_speech_pad_ms"]

    # Mastered length includes >= 50ms lead pad + speech + 135ms trailing pad + >= 50ms end pad
    loaded, _ = sf.read(str(out_wav), dtype="float32")
    min_expected_samples = len(speech) + int(round((0.050 + 0.120 + 0.050) * sr))
    assert len(loaded) >= min_expected_samples
    assert np.max(np.abs(loaded[-int(0.045 * sr) :])) < 1e-4


def test_master_waveform_short_clip_under_half_second_fallback() -> None:
    sr = TARGET_SAMPLE_RATE
    short_sig = _synth_vowel_like(0.18, sr=sr) * 0.02  # 180 ms (< 0.5 s) quiet clip
    mastered, meta = master_waveform(short_sig, sr)

    assert meta["short_clip_fallback"] is True
    assert mastered.dtype == np.float32
    assert np.all(np.isfinite(mastered))
    assert math.isfinite(meta["lufs"])
    assert math.isfinite(meta["true_peak_dbtp"])
    assert meta["true_peak_dbtp"] <= TRUE_PEAK_LIMIT_DBTP + 0.01
    assert float(np.max(np.abs(mastered))) > 0.01


def test_phrase_completeness_tail_deletion_and_duration_floor_with_bunker() -> None:
    from voice_pipeline.data_plane.audio_packager import encode_wav_pcm
    from voice_pipeline.data_plane.bunker.bunker_runner import SecurityBunkerRunner

    sr = TARGET_SAMPLE_RATE
    # 3-word phrase: 10 phonemes
    expected_ipa = "o i k o  t a β a  k a t u"

    # 1. Adequate active duration (~800 ms >= 60 ms/phoneme * 10 = 600 ms), complete tail -> PASS
    good_sig = _synth_vowel_like(0.80, sr=sr)
    res_ok = evaluate_phrase_completeness(
        good_sig, sr, expected_ipa, "o i k o t a β a k a t u", expected_duration_ms=900.0
    )
    assert res_ok.passed is True
    assert res_ok.tail_coverage_failed is False
    assert res_ok.duration_floor_failed is False

    # 2a. Last 2-3 phonemes deleted -> FAIL
    res_tail_del = evaluate_phrase_completeness(
        good_sig, sr, expected_ipa, "o i k o t a β a", expected_duration_ms=900.0
    )
    assert res_tail_del.passed is False
    assert res_tail_del.tail_coverage_failed is True
    assert res_tail_del.tail_deleted_count >= 2

    # 2b. Entire last word deleted -> FAIL (last_word_deleted=True)
    res_last_word_del = evaluate_phrase_completeness(
        good_sig, sr, "o i k o  t a β a  p e", "o i k o t a β a", expected_duration_ms=900.0
    )
    assert res_last_word_del.passed is False
    assert res_last_word_del.tail_coverage_failed is True
    assert res_last_word_del.last_word_deleted is True

    # 3. Active speech < 60 ms/phoneme on 3+ word phrase -> FAIL
    rushed_sig = _synth_vowel_like(0.35, sr=sr)  # 350 ms / 10 ph = 35 ms/ph (< 60)
    res_rushed = evaluate_phrase_completeness(
        rushed_sig, sr, expected_ipa, "o i k o t a β a k a t u"
    )
    assert res_rushed.passed is False
    assert res_rushed.duration_floor_failed is True

    # 4. Active speech < 55% of expected duration on 3+ word phrase -> FAIL
    res_ratio = evaluate_phrase_completeness(
        good_sig, sr, expected_ipa, "o i k o t a β a k a t u", expected_duration_ms=2000.0
    )
    assert res_ratio.passed is False
    assert res_ratio.duration_floor_failed is True
    assert res_ratio.duration_ratio is not None and res_ratio.duration_ratio < 0.55

    # 5. Isolated 1-2 syllable word (< 3 words) is protected against duration floor false-negative
    short_word_sig = _synth_vowel_like(0.16, sr=sr)  # 160 ms / 4 ph = 40 ms/ph (< 60), 1 word
    res_short_word = evaluate_phrase_completeness(
        short_word_sig, sr, "k a t u", "k a t u", expected_duration_ms=500.0
    )
    assert res_short_word.passed is True
    assert res_short_word.short_utterance_protected is True
    assert res_short_word.duration_floor_failed is False

    # 6. Integrated SecurityBunkerRunner rejects tail deletion via GATE_2_PER
    pad = np.zeros(int(0.060 * sr), dtype=np.float64)
    padded_good = np.concatenate([pad, good_sig, pad]).astype(np.float32)
    wav_bytes = encode_wav_pcm(padded_good, sr)
    runner = SecurityBunkerRunner(
        mode="TEST_MOCK",
        gate2_recognizer_fn=lambda _audio, _exp: "o i k o t a β a",
    )
    bunker_res = runner.evaluate_detailed(wav_bytes, expected_ipa, "spk_1", "tupinamba")
    assert bunker_res.approved is False
    assert bunker_res.failed_gate == "GATE_2_PER"
    assert bunker_res.gate2 is not None
    assert bunker_res.gate2.completeness_passed is False


def test_phrase_completeness_two_word_polysyllabic_truncated_vs_short_word() -> None:
    sr = TARGET_SAMPLE_RATE
    # "Ybyrapytanga retama." -> 2 words, 9 syllables (>= 6), 17 phonemes (>= 12)
    yby_ipa = "ɨβɨɾapɨtãŋa  ɾetama"

    # 1a. Truncated duration (< 50% expected & < 60 ms/phoneme) must FAIL even on 2 words
    truncated_sig = _synth_vowel_like(0.55, sr=sr)
    res_trunc = evaluate_phrase_completeness(
        truncated_sig,
        sr,
        yby_ipa,
        "ɨ β ɨ ɾ a p ɨ t ã ŋ a ɾ e t a m a",
        expected_duration_ms=1300.0,
    )
    assert res_trunc.word_count == 2
    assert res_trunc.short_utterance_protected is False
    assert res_trunc.duration_floor_failed is True
    assert res_trunc.duration_ratio is not None and res_trunc.duration_ratio < 0.50
    assert res_trunc.passed is False

    # 1b. Tail/last-word deletion on 2-word polysyllabic phrase must FAIL
    good_sig = _synth_vowel_like(1.15, sr=sr)
    res_tail = evaluate_phrase_completeness(
        good_sig,
        sr,
        yby_ipa,
        "ɨ β ɨ ɾ a p ɨ t ã ŋ",
        expected_duration_ms=1300.0,
    )
    assert res_tail.passed is False
    assert res_tail.tail_coverage_failed is True
    assert res_tail.last_word_deleted is True

    # 1c. Complete 2-word polysyllabic phrase with adequate duration must PASS
    res_ok = evaluate_phrase_completeness(
        good_sig,
        sr,
        yby_ipa,
        "ɨ β ɨ ɾ a p ɨ t ã ŋ a ɾ e t a m a",
        expected_duration_ms=1300.0,
    )
    assert res_ok.short_utterance_protected is False
    assert res_ok.passed is True

    # 2. Short 2-word phrase (< 6 syllables and < 12 phonemes) remains protected
    short_two_sig = _synth_vowel_like(0.20, sr=sr)
    res_short_two = evaluate_phrase_completeness(
        short_two_sig, sr, "ka  tu", "k a t u", expected_duration_ms=600.0
    )
    assert res_short_two.word_count == 2
    assert res_short_two.short_utterance_protected is True
    assert res_short_two.duration_floor_failed is False
    assert res_short_two.passed is True

    # 3. Isolated 1-2 syllable word remains protected
    isolated_sig = _synth_vowel_like(0.14, sr=sr)
    res_iso = evaluate_phrase_completeness(
        isolated_sig, sr, "s ɨ", "s ɨ", expected_duration_ms=400.0
    )
    assert res_iso.word_count == 1
    assert res_iso.short_utterance_protected is True
    assert res_iso.duration_floor_failed is False
    assert res_iso.passed is True


def test_mastering_pcm16_16khz_no_nan_and_no_double_mastering(tmp_path: Path) -> None:
    import soundfile as sf

    raw_sr = 22050
    raw = _synth_vowel_like(0.6, sr=raw_sr)
    mastered, meta = master_waveform(raw, raw_sr)

    assert mastered.dtype == np.float32
    assert np.all(np.isfinite(mastered))
    assert meta["sample_rate"] == 16000
    assert meta["studio_v2_mastered"] is True
    assert meta["mastering_version"] == STUDIO_V2_MASTERING_VERSION
    assert is_already_mastered(meta) is True

    # Refuses double mastering when metadata from studio_v2 is passed
    with pytest.raises(ValueError, match="already mastered"):
        master_waveform(mastered, TARGET_SAMPLE_RATE, source_metadata=meta)

    # File-level check: PCM_16, 16 kHz, no NaN, and sidecar JSON blocks double mastering
    raw_wav = tmp_path / "raw_22k.wav"
    mast_wav = tmp_path / "mast_16k.wav"
    sf.write(str(raw_wav), raw, raw_sr, subtype="FLOAT")

    file_meta = master_audio_file(raw_wav, mast_wav)
    info = sf.info(str(mast_wav))
    assert info.subtype == "PCM_16"
    assert info.samplerate == 16000
    assert info.channels == 1

    loaded, loaded_sr = sf.read(str(mast_wav), dtype="float32")
    assert loaded_sr == 16000
    assert np.all(np.isfinite(loaded))

    mast_wav.with_suffix(".json").write_text(json.dumps(file_meta), encoding="utf-8")
    assert is_already_mastered(audio_path=mast_wav) is True
    with pytest.raises(ValueError, match="already mastered"):
        master_audio_file(mast_wav, tmp_path / "mast_twice.wav")


def test_native_service_studio_v2_postprocess_locks_16khz_pcm16(tmp_path: Path) -> None:
    import io
    import soundfile as sf
    from voice_pipeline.data_plane.audio_packager import encode_wav_pcm
    from voice_pipeline.data_plane.native_service import NativeSynthesisService

    sig_24k = _synth_vowel_like(0.8, sr=24000)
    wav_24k_bytes = encode_wav_pcm(sig_24k, 24000, bits_per_sample=16)

    svc = NativeSynthesisService.__new__(NativeSynthesisService)
    from voice_pipeline.data_plane.audio_packager import AudioPackager
    svc.audio_packager = AudioPackager(sample_rate=16000, bits_per_sample=16, default_format="wav")

    out_bytes, out_sr, dur_sec, spec_metrics = svc._apply_studio_v2_postprocess(wav_24k_bytes, "wav")
    assert out_sr == 16000
    assert dur_sec > 0.5
    info = sf.info(io.BytesIO(out_bytes))
    assert info.samplerate == 16000
    assert info.channels == 1
    assert info.subtype == "PCM_16"
    assert spec_metrics is not None


def test_sync_studio_v2_training_pool_and_val_holdout_cap(tmp_path):
    import json
    from voice_pipeline.data_plane.colab_trainer import ColabTupiVITSTrainer, build_training_pool
    from voice_pipeline.schemas import TrainTupiModelRequest
    from voice_pipeline.scripts.run_colab_native_loop import _read_manifest_jsonl, sync_studio_v2_training_pool

    drive_root = tmp_path / "TupiLingo Áudios (Organizado)"
    manifests = drive_root / "05_Manifests_e_Logs"
    base_manifest_dir = manifests / "trainer_dataset_studio_v2"
    (base_manifest_dir / "audio").mkdir(parents=True)
    mastered_base = drive_root / "02_Base_Masterizada_Studio_v2"
    mastered_base.mkdir(parents=True)
    batches = drive_root / "01_Sessoes_Por_Lote"
    (batches / "b41k_studio_v2" / "aprovados" / "platinum").mkdir(parents=True)
    (batches / "b41k_studio_v2" / "aprovados" / "silver").mkdir(parents=True)
    ckpts = drive_root / "03_Checkpoints_VITS"
    ckpts.mkdir(parents=True)

    records = []
    for i in range(64):
        w = base_manifest_dir / "audio" / f"real_{i}.wav"
        w.write_bytes(b"RIFF")
        records.append({"utterance_id": f"real_{i}", "text": f"t_{i}", "audio_path": str(w), "source_type": "real"})
    for i in range(160):
        w = base_manifest_dir / "audio" / f"plat_{i}.wav"
        w.write_bytes(b"RIFF")
        records.append({"utterance_id": f"plat_{i}", "text": f"p_{i}", "audio_path": str(w), "source_type": "synthetic", "quality_tier": "platinum"})
    for i in range(230):
        w = base_manifest_dir / "audio" / f"gold_{i}.wav"
        w.write_bytes(b"RIFF")
        records.append({"utterance_id": f"gold_{i}", "text": f"g_{i}", "audio_path": str(w), "source_type": "synthetic", "quality_tier": "gold"})
    (base_manifest_dir / "manifest.jsonl").write_text(
        "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
    )

    new_p = batches / "b41k_studio_v2" / "aprovados" / "platinum" / "new_p1.wav"
    new_p.write_bytes(b"RIFF")
    (batches / "b41k_studio_v2" / "aprovados" / "platinum" / "new_p1.json").write_text(
        json.dumps({"text": "xe sy"}), encoding="utf-8"
    )
    new_s = batches / "b41k_studio_v2" / "aprovados" / "silver" / "new_s1.wav"
    new_s.write_bytes(b"RIFF")

    trainer = ColabTupiVITSTrainer(dataset_dir=mastered_base, checkpoints_dir=ckpts)
    layout = {"manifests": manifests, "batches": batches, "trainer_dataset": mastered_base, "mastered_base": mastered_base}
    counts = sync_studio_v2_training_pool(layout, trainer)
    assert counts["real"] == 64
    assert counts["platinum"] == 161
    assert counts["gold"] == 230
    assert counts["total"] == 455

    req = TrainTupiModelRequest(
        include_tiers=["real", "platinum", "gold"],
        val_fraction=0.25,
        min_val_samples=50,
        max_val_samples=68,
        max_samples=None,
        real_repeat=3,
    )
    _, val_items, _ = build_training_pool(_read_manifest_jsonl(trainer.manifest_path), req)
    assert len(val_items) == 68

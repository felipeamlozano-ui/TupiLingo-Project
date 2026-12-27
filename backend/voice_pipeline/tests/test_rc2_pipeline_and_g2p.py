"""Testes unitários das correções estruturais da RC2 (espaços IPA, golden G2P, curadoria, export ONNX)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from voice_pipeline.control_plane.g2p.phoneme_inventory import tokenize_ipa
from voice_pipeline.control_plane.g2p.rc2_tokens import (
    BOS_ID,
    EOS_ID,
    RC2_TOKEN_TO_ID,
    RC2_TOKENS,
    RC2_VOCAB_SET,
    SPACE_ID,
    SPACE_TOKEN,
    ids_to_tokens,
    tokens_to_ids,
    tupi_text_to_tts_tokens,
)
from voice_pipeline.scripts.export_rc2_onnx import build_rc2_onnx_config
from voice_pipeline.scripts.prepare_rc2_dataset import (
    check_row_for_leak,
    curate_rc2_records,
)
from voice_pipeline.scripts.run_rc2_unseen_synth import _validate_teacher_path

REPO_ROOT = Path(__file__).resolve().parents[3]
GOLDEN_PATH = REPO_ROOT / "shared" / "g2p_golden_cases.json"


def test_tokenize_ipa_keep_word_spaces_modes() -> None:
    ipa = "/kuˈɾumĩ   ˈoka puˈpe oiˈko./"
    no_space = tokenize_ipa(ipa)  # padrão False (compatibilidade PER)
    with_space = tokenize_ipa(ipa, keep_word_spaces=True)

    assert SPACE_TOKEN not in no_space
    assert with_space.count(SPACE_TOKEN) == 3
    assert with_space[0] != SPACE_TOKEN
    assert with_space[-1] != SPACE_TOKEN
    assert "".join(with_space).replace(" ", "") == "".join(no_space)


def test_golden_cases_python_and_roundtrip_zero_oov() -> None:
    payload = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    cases = payload["cases"]
    assert len(cases) >= 60

    for case in cases:
        toks = tupi_text_to_tts_tokens(case["text_tupi"])
        assert toks == case["expected_tokens"], f"Mismatch on {case['id']}: {case['text_tupi']}"
        assert all(t in RC2_VOCAB_SET for t in toks), f"OOV in {case['text_tupi']}"
        ids = tokens_to_ids(toks, add_bos_eos=True)
        assert ids == case["expected_ids_bos_eos_nopad"]
        assert ids[0] == BOS_ID and ids[-1] == EOS_ID
        assert ids_to_tokens(ids, strip_bos_eos=True) == toks
        if len(case["text_tupi"].split()) >= 2:
            assert SPACE_TOKEN in toks and SPACE_ID in ids


def test_rc2_tokens_no_oov_for_j_and_y_tilde_and_o_tilde() -> None:
    toks_j = tupi_text_to_tts_tokens("Jasy îakaré")
    assert "ʒ" not in toks_j
    assert toks_j.count("j") == 2

    toks_yt = tupi_text_to_tts_tokens("Mỹba")
    assert "ɨ̃" not in toks_yt
    assert "ɨ" in toks_yt

    toks_ot = tupi_text_to_tts_tokens("Pindõ")
    assert "õ" not in toks_ot
    assert "o" in toks_ot


def test_prepare_rc2_leak_assert_rejects_bad_rows() -> None:
    assert check_row_for_leak({"text_tupi": "navarro 01 133904 seg04 ref"}) is not None
    assert check_row_for_leak({"text_tupi": "utt_cls_b1k_8ae192a4d1_b12k"}) is not None
    assert check_row_for_leak({"text_tupi": "audio_teste.wav"}) is not None
    assert check_row_for_leak({"text_tupi": "Kurumĩ oka pupé o-ikó."}) is None


def test_curate_rc2_disjoint_split_and_caps() -> None:
    rows = []
    # 50 frases únicas com 3 repetições cada
    for i in range(50):
        # Vogais/consoantes simples válidas (sem dígitos!)
        suffix = chr(ord("a") + (i % 26)) + chr(ord("a") + ((i // 26) % 26))
        text = f"Kurumĩ {suffix} pupé o-ikó."
        for rep in range(3):
            rows.append(
                {
                    "utterance_id": f"ok_{i}_{rep}",
                    "text_tupi": text,
                    "tier": "platinum" if rep == 0 else "gold",
                    "metallic_harshness_score": 0.12 + (i % 10) * 0.012,
                    "audio_path": f"/tmp/clip_{i}_{rep}.wav",
                }
            )
    train_items, val_items, audit = curate_rc2_records(
        rows,
        mh_cap=0.25,
        rare_mh_cap=0.30,
        max_repeats=2,
        val_fraction=0.20,
        min_val_unique=10,
        strict_leak_assert=True,
    )
    assert audit["text_overlap_train_val"] == 0
    assert audit["id_overlap_train_val"] == 0
    assert len({r["holdout_key"] for r in train_items} & {r["holdout_key"] for r in val_items}) == 0
    # max_repeats=2 -> máximo 100 clipes (50 * 2)
    assert audit["kept_total"] == 100
    assert audit["val_unique_texts"] >= 10


def test_export_rc2_onnx_config_exact_parity_with_tokens_txt() -> None:
    cfg = build_rc2_onnx_config()
    assert cfg["phoneme_type"] == "text"
    assert cfg["add_blank"] is False
    assert cfg["num_symbols"] == len(RC2_TOKENS) == 37
    assert len(cfg["phoneme_id_map"]) == len(RC2_TOKENS) == 37
    assert cfg["inference"]["noise_scale"] == 0.45
    assert cfg["inference"]["length_scale"] == 1.0
    assert cfg["inference"]["slow_length_scale"] == 1.25
    assert cfg["inference"]["noise_w"] == 0.6
    assert cfg["inference"]["scales_order"] == ["noise_scale", "length_scale", "noise_w"]
    for sym, expected_id in RC2_TOKEN_TO_ID.items():
        assert cfg["phoneme_id_map"][sym] == [expected_id]


def test_run_rc2_unseen_synth_forbids_rc1_contaminated_teacher() -> None:
    with pytest.raises(ValueError, match="Teacher proibido"):
        _validate_teacher_path(Path("/drive/teacher_studio_v2_rc1.pt"))
    _validate_teacher_path(Path("/drive/best_val_tupi_vits_studio_v2.pt"))

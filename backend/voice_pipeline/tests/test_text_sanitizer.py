"""Testes unitários e de integração para sanitização pré-G2P/pré-VITS e quarentena fonotática."""

from __future__ import annotations

import json
import tarfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from voice_pipeline.control_plane.db_wal import AsyncWALCheckpointDB
from voice_pipeline.control_plane.g2p.fst_compiler import TupiG2PCompiler
from voice_pipeline.control_plane.orchestrator import PingPongVoiceOrchestrator
from voice_pipeline.control_plane.text_sanitizer import (
    TupiTextSanitizer,
    record_quarantine_entry,
    sanitize_tupi_text,
)
from voice_pipeline.control_plane.webdataset_packager import WebDatasetPackager
from voice_pipeline.data_plane.app import create_data_plane_app
from voice_pipeline.schemas import UtteranceItem


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("o-ikó", "oikó"),
        ("o-epîak", "oepîak"),
        ("o-monhang", "omonhang"),
        ("o-pohano", "opohano"),
        ("a-'u", "a'u"),
        ("a-só", "asó"),
        ("ere-îur", "ereîur"),
    ],
)
def test_strip_morphological_hyphens_preserves_glottal(raw: str, expected: str) -> None:
    res = sanitize_tupi_text(raw, variant="TUPI_CLASSICO")
    assert res.sanitized_text == expected
    assert res.original_text == raw
    assert not res.quarantined
    assert "strip_morphological_hyphens" in res.applied_rules


@pytest.mark.parametrize(
    ("ocr_word", "expected_word"),
    [
        ("agúará", "agûará"),
        ("agúapé", "agûapé"),
        ("agúasá", "agûasá"),
        ("agúamyranga", "agûamyranga"),
        ("agúarapondá", "agûarapondá"),
        ("agúaíxima", "agûaíxima"),
        ("agúana", "agûana"),
        ("agúari", "agûari"),
        ("agúarausá", "agûarausá"),
        ("agúapekaka", "agûapekaka"),
        ("agúaiá", "agûaiá"),
    ],
)
def test_ocr_agu_vowel_correction_and_stress(ocr_word: str, expected_word: str) -> None:
    res = sanitize_tupi_text(ocr_word, variant="TUPI_CLASSICO")
    assert res.sanitized_text == expected_word
    assert not res.quarantined
    assert "ocr_agu_to_agu_circumflex" in res.applied_rules

    g2p = TupiG2PCompiler()
    ipa = g2p.grapheme_to_ipa(ocr_word, "TUPI_CLASSICO")
    assert "ɡʷ" in ipa
    if ocr_word == "agúará":
        assert ipa == "/aɡʷaˈɾa/"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Ywy", "Yby"),
        ("ywy", "yby"),
        ("guasu", "gûasu"),
        ("kuarasy", "kûarasy"),
        ("yande", "îandé"),
        ("Yande", "Îandé"),
        ("Cunhambebe", "Kunhambebe"),
    ],
)
def test_navarro_orthographic_unification(raw: str, expected: str) -> None:
    res = sanitize_tupi_text(raw, variant="TUPI_CLASSICO")
    assert res.sanitized_text == expected
    assert not res.quarantined


def test_g2p_integration_cunhambebe_and_glottal_hyphen() -> None:
    g2p = TupiG2PCompiler()
    assert g2p.grapheme_to_ipa("Cunhambebe", "TUPI_CLASSICO") == "/kuɲaᵐbeˈβe/"
    assert g2p.grapheme_to_ipa("a-'u", "TUPI_CLASSICO") == "/aˈʔu/"
    assert g2p.grapheme_to_ipa("yande", "TUPI_CLASSICO") == "/jaˈⁿde/"
    bridge = g2p.to_guarani_bridge("Cunhambebe", "TUPI_CLASSICO")
    assert bridge.startswith("ku")


@pytest.mark.parametrize(
    ("bad_text", "expected_reason_prefix"),
    [
        ("agdarakaba", "invalid_consonant_cluster:gd"),
        ("aiurupy'", "trailing_glottal_apostrophe"),
        ("Wane", "non_tupi_"),
    ],
)
def test_phonotactic_quarantine_rejects_invalid_tokens(
    bad_text: str, expected_reason_prefix: str
) -> None:
    res = sanitize_tupi_text(bad_text, variant="TUPI_CLASSICO")
    assert res.quarantined is True
    assert any(r.startswith(expected_reason_prefix) for r in res.quarantine_reasons)
    assert bad_text in res.flagged_tokens


def test_valid_revitalizado_yawaraté_not_quarantined() -> None:
    res = sanitize_tupi_text("yawaraté", variant="TUPI_REVITALIZADO")
    assert not res.quarantined


def test_record_quarantine_entry_writes_jsonl(tmp_path: Path) -> None:
    q_path = tmp_path / "corpus_quarantine.jsonl"
    out = record_quarantine_entry(
        q_path,
        utterance_id="utt_bad_1",
        original_text="agdarakaba",
        sanitized_text="agdarakaba",
        variant="TUPI_CLASSICO",
        reasons=["invalid_consonant_cluster:gd"],
        flagged_tokens=["agdarakaba"],
        metadata={"speaker_id": "spk_f_01"},
    )
    assert out == q_path
    lines = q_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["utterance_id"] == "utt_bad_1"
    assert payload["original_text"] == "agdarakaba"
    assert "invalid_consonant_cluster:gd" in payload["reasons"]


@pytest.mark.asyncio
async def test_orchestrator_sanitizes_preserves_metadata_and_quarantines(tmp_path: Path) -> None:
    cache_dir = tmp_path / "rtx_cache"
    output_dir = tmp_path / "output_shards"
    wal_path = tmp_path / "voice_checkpoint.db"
    quarantine_path = tmp_path / "corpus_quarantine.jsonl"

    data_app = create_data_plane_app(cache_dir=cache_dir, mode="TEST_MOCK")
    sent_payloads: list[dict[str, Any]] = []

    async def _on_resp(response: httpx.Response) -> None:
        if response.request.content:
            sent_payloads.append(json.loads(response.request.content.decode("utf-8")))

    packager = WebDatasetPackager(output_dir=output_dir, max_items_per_shard=100, audio_format="flac")
    items = [
        UtteranceItem(
            id="utt_ok_hyphen",
            variant="TUPI_CLASSICO",
            speaker_id="spk_f_01",
            raw_text="o-ikó agúará",
            ipa_phonemes="",
        ),
        UtteranceItem(
            id="utt_bad_gd",
            variant="TUPI_CLASSICO",
            speaker_id="spk_f_01",
            raw_text="agdarakaba",
            ipa_phonemes="",
        ),
        UtteranceItem(
            id="utt_bad_apos",
            variant="TUPI_CLASSICO",
            speaker_id="spk_f_01",
            raw_text="aiurupy'",
            ipa_phonemes="",
        ),
        UtteranceItem(
            id="utt_bad_wane",
            variant="TUPI_CLASSICO",
            speaker_id="spk_f_01",
            raw_text="Wane",
            ipa_phonemes="",
        ),
    ]

    transport = httpx.ASGITransport(app=data_app)
    async with AsyncWALCheckpointDB(wal_path) as db:
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test-data-plane",
            event_hooks={"response": [_on_resp]},
        ) as client:
            orch = PingPongVoiceOrchestrator(
                client=client,
                db=db,
                packager=packager,
                sanitizer=TupiTextSanitizer(),
                quarantine_path=quarantine_path,
                max_concurrency=2,
                engine="auto",
                audio_format="flac",
            )
            summary = await orch.process_batch(items)

    assert summary["total"] == 4
    assert summary["approved"] == 1
    assert summary["quarantined"] == 3

    # Apenas o item válido foi enviado ao Data Plane (VITS/Kokoro), já sanitizado
    assert len(sent_payloads) == 1
    assert sent_payloads[0]["id"] == "utt_ok_hyphen"
    assert sent_payloads[0]["raw_text"] == "oikó agûará"

    # Metadados do WebDataset preservam o texto original
    shard_files = list(output_dir.glob("*.tar"))
    assert len(shard_files) == 1
    with tarfile.open(shard_files[0], "r") as tf:
        meta_member = tf.getmember("utt_ok_hyphen.json")
        meta = json.loads(tf.extractfile(meta_member).read().decode("utf-8"))  # type: ignore[union-attr]
    assert meta["raw_text"] == "oikó agûará"
    assert meta["diagnostics"]["original_raw_text"] == "o-ikó agúará"

    # Quarentena gravada em corpus_quarantine.jsonl
    q_lines = [
        json.loads(line)
        for line in quarantine_path.read_text(encoding="utf-8").strip().splitlines()
    ]
    assert {entry["utterance_id"] for entry in q_lines} == {
        "utt_bad_gd",
        "utt_bad_apos",
        "utt_bad_wane",
    }

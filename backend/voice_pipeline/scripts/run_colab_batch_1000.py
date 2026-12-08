"""1,000-utterance Classical Tupi Antigo Colab Pro batch generator with coherence checks & Google Drive mirror.

Option B strict rule: ONLY classical Tupi Antigo utterances (TUPI_CLASSICO). Never mixes
Nheengatu, Guarani, or PT-BR. Retains both approved and rejected audios locally in
`data/generated/` (marking rejected with `excluded_from_training: True` and never
ingesting them into DatasetFactory), computes full acoustic coherence metrics, and
optionally mirrors artifacts & manifests to Google Drive (`Tupi Áudios`).

Usage:
    PYTHONPATH=c:\\Users\\Felipe\\Desktop\\TupiLingo-voice-colab\\backend \\
        c:\\Users\\Felipe\\Desktop\\TupiLingo\\backend\\venv\\Scripts\\python.exe \\
        voice_pipeline/scripts/run_colab_batch_1000.py --max-items 1000 --mirror-gdrive
"""

from __future__ import annotations

import argparse
import asyncio
import base64
from collections import Counter
import contextlib
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Awaitable, Callable, Optional

import httpx
import numpy as np

from voice_pipeline.config import settings
from voice_pipeline.control_plane.rag_extractor import TupiCorpusExtractor
from voice_pipeline.phonetic_engine.dataset.builder import (
    DEFAULT_DATASET_ROOT,
    DatasetFactory,
    DatasetSampleMetadata,
)
from voice_pipeline.phonetic_engine.phonology.ground_truth import NAVARRO_22_CORPUS
from voice_pipeline.phonetic_engine.phonology.rules import tokenize_tupi_ipa
from voice_pipeline.phonetic_engine.verification.acoustic_verifier import load_wav_mono_float32
from voice_pipeline.phonetic_engine.verification.adaptive_filter import (
    RARE_TUPI_MARKERS,
    AdaptiveCurriculumFilter,
)
from voice_pipeline.schemas import UtteranceItem

DEFAULT_COLAB_URL = "https://workshops-attendance-newsletter-heated.trycloudflare.com"
DEFAULT_COLAB_TOKEN = "cIFbSi6EcjyxOrsUK13oGQGvH3kUAIL-"
TIMEOUT_SEC = 120.0
TARGET_COUNT = 1000

VOICE_PIPELINE_DIR = Path(__file__).resolve().parents[1]
GENERATED_DIR = VOICE_PIPELINE_DIR / "data" / "generated"
MANIFESTS_DIR = DEFAULT_DATASET_ROOT / "manifests"
CHECKPOINT_PATH = MANIFESTS_DIR / "batch_1000_checkpoint.jsonl"
REPORT_PATH = MANIFESTS_DIR / "batch_1000_report.json"
GDRIVE_FOLDERS_PATH = MANIFESTS_DIR / "gdrive_folders.json"

DEFAULT_GDRIVE_FOLDERS: dict[str, str] = {
    "approved": "1qkr_g1yfMG_MkrsozokzLZEG3AaeOPV2",
    "rejected": "1JsBM0YxsNO6kBSjFP5q8rY2IjlEBg3vb",
    "manifests": "1AxFUms-4d6oDZHIDC8tL-wrkXJ2_GF6P",
}

_NORM_RE = re.compile(r"[^\w\s'’áéíóúýãẽĩõũỹâêîôûŷ]", re.UNICODE)


def _norm_key(text: str) -> str:
    return _NORM_RE.sub("", text.lower()).strip()


def load_gdrive_folders(path: Path = GDRIVE_FOLDERS_PATH) -> dict[str, str]:
    """Load Google Drive folder IDs from gdrive_folders.json with safe defaults."""
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            sub = data.get("subfolders") or {}
            return {
                "approved": str(sub.get("approved") or DEFAULT_GDRIVE_FOLDERS["approved"]),
                "rejected": str(sub.get("rejected") or DEFAULT_GDRIVE_FOLDERS["rejected"]),
                "manifests": str(sub.get("manifests") or DEFAULT_GDRIVE_FOLDERS["manifests"]),
            }
        except Exception:
            pass
    return dict(DEFAULT_GDRIVE_FOLDERS)


def _generate_classical_tupi_expansions(
    extractor: TupiCorpusExtractor,
    seen: set[str],
    needed: int,
) -> list[UtteranceItem]:
    """Deterministically generate grammatical classical Tupi Antigo phrases/sentences."""
    subjects = [
        "Abá",
        "Apŷaba",
        "Kunhã",
        "Sy",
        "Tuba",
        "Îagûara",
        "Îakaré",
        "Mboîa",
        "Pirá",
        "Uîrá",
        "Kurumĩ",
        "Tupã",
        "Morubixaba",
        "Paîé",
        "Tamũîa",
    ]
    locations = [
        "ka'a",
        "taba",
        "nhũ",
        "paranã",
        "'y",
        "yby",
        "oka",
        "ybaka",
        "ko",
        "ybytyra",
    ]
    objects = [
        "pirá",
        "tatá",
        "mba'e",
        "nhe'enga",
        "îakaré",
        "mboîa",
        "taba",
        "kuarasy",
        "îasy",
        "ka'a",
        "ybyrá",
        "endy",
        "poranga",
        "akanga",
    ]
    adjectives = ["katu", "eté", "mirĩ", "gûasu", "poxy"]
    numerals = ["oîepé", "mokõî", "mosapyr"]
    pronouns_subj = [("Xe", "a-"), ("Nde", "ere-"), ("Îandé", "îa-"), ("Oré", "oro-")]

    candidates: list[str] = []

    # 1. Subject + Location + pupé + o-ikó (Subject lives/is in Location)
    for subj in subjects:
        for loc in locations:
            candidates.append(f"{subj} {loc} pupé o-ikó.")

    # 2. Subject + Location + suí + o-sẽm (Subject comes out of Location)
    for subj in subjects:
        for loc in locations:
            candidates.append(f"{subj} {loc} suí o-sẽm.")

    # 3. Subject + Object + o-epîak / o-monhang / o-enõî
    for subj in subjects:
        for obj in objects:
            if subj.lower() != obj.lower():
                candidates.append(f"{subj} {obj} o-epîak.")
                candidates.append(f"{subj} {obj} o-monhang.")

    # 4. Subject + Adjective + Object + o-epîak
    for subj in subjects[:10]:
        for adj in adjectives:
            for obj in objects[:8]:
                if subj.lower() != obj.lower():
                    candidates.append(f"{subj} {obj} {adj} o-epîak.")

    # 5. Subject + Numeral + Object + o-epîak
    for subj in subjects[:10]:
        for num in numerals:
            for obj in objects[:8]:
                if subj.lower() != obj.lower():
                    candidates.append(f"{subj} {num} {obj} o-epîak.")

    # 6. Pronoun + Location + pupé + prefix-ikó / Pronoun + Object + prefix-epîak
    for pron, pref in pronouns_subj:
        for loc in locations:
            candidates.append(f"{pron} {loc} pupé {pref}ikó.")
        for obj in objects:
            for adj in adjectives[:3]:
                candidates.append(f"{pron} {obj} {adj} {pref}epîak.")

    # 7. Negation with e'yma
    for subj in subjects[:10]:
        for obj in objects[:8]:
            if subj.lower() != obj.lower():
                candidates.append(f"{subj} {obj} e'yma o-ikó.")

    out: list[UtteranceItem] = []
    idx = 0
    for text in candidates:
        if len(out) >= needed:
            break
        key = _norm_key(text)
        if not key or key in seen:
            continue
        item = extractor._build_item(
            raw_text=text,
            variant="TUPI_CLASSICO",
            source_tag="b1k",
            speaker_idx=idx,
            chapter_id="batch_1000",
            rag_id=f"b1k_exp_{idx:04d}",
            prosody_tag="declarativa",
        )
        if item is not None and item.ipa_phonemes:
            seen.add(key)
            out.append(item.model_copy(update={"speaker_id": "navarro"}))
            idx += 1

    return out


def gather_classical_tupi_utterances(target_count: int = TARGET_COUNT) -> list[UtteranceItem]:
    """Deterministically collect `target_count` unique classical Tupi Antigo utterances (Option B)."""
    extractor = TupiCorpusExtractor()
    seen: set[str] = set()
    collected: list[UtteranceItem] = []

    def _add_items(items: list[UtteranceItem]) -> None:
        for item in items:
            if len(collected) >= target_count:
                return
            if item.variant != "TUPI_CLASSICO":
                continue
            key = _norm_key(item.raw_text)
            if not key or key in seen or not item.ipa_phonemes:
                continue
            seen.add(key)
            collected.append(item.model_copy(update={"speaker_id": "navarro"}))

    if hasattr(extractor, "extract_full_sentences"):
        _add_items(extractor.extract_full_sentences(limit=2000, speaker_id="navarro"))
    _add_items(extractor.extract_from_navarro(include_pending=True))
    _add_items(extractor.extract_from_lexicon())
    _add_items(extractor.extract_from_vector_store(limit=500))

    # Include Navarro 22 ground truth entries
    for idx, entry in enumerate(NAVARRO_22_CORPUS):
        if len(collected) >= target_count:
            break
        key = _norm_key(entry.grafia)
        if not key or key in seen:
            continue
        item = extractor._build_item(
            raw_text=entry.grafia,
            variant="TUPI_CLASSICO",
            source_tag="nav22",
            speaker_idx=idx,
            chapter_id="navarro_22",
            rag_id=entry.word_id,
            prosody_tag="declarativa",
        )
        if item is not None:
            seen.add(key)
            collected.append(item.model_copy(update={"speaker_id": "navarro"}))

    needed = target_count - len(collected)
    if needed > 0:
        collected.extend(_generate_classical_tupi_expansions(extractor, seen, needed))

    return collected[:target_count]


def compute_coherence_metrics(
    wav_path: Path,
    per: Optional[float],
    speaker_sim: Optional[float],
    utmos: Optional[float],
) -> dict[str, Any]:
    """Compute acoustic coherence metrics and detect anomalies for Audit Queue alerts."""
    samples, sr = load_wav_mono_float32(wav_path)
    duration_sec = round(float(len(samples) / sr), 4) if sr > 0 else 0.0
    if len(samples) > 0:
        rms = float(np.sqrt(np.mean(np.square(samples.astype(np.float64)))))
        rms_db = round(float(20.0 * np.log10(max(rms, 1e-9))), 2)
        peak_amp = round(float(np.max(np.abs(samples))), 4)
        frame_len = max(1, int(0.02 * sr))
        n_frames = max(1, len(samples) // frame_len)
        speech_frames = 0
        for i in range(n_frames):
            seg = samples[i * frame_len : (i + 1) * frame_len]
            if len(seg) > 0 and float(np.sqrt(np.mean(seg * seg))) > 0.01:
                speech_frames += 1
        vad_speech_ratio = round(float(speech_frames / n_frames), 4)
    else:
        rms_db = -90.0
        peak_amp = 0.0
        vad_speech_ratio = 0.0

    f0_median_hz: Optional[float] = None
    f1_mean_hz: Optional[float] = None
    f2_mean_hz: Optional[float] = None
    f3_mean_hz: Optional[float] = None

    if len(samples) > 0 and sr > 0:
        try:
            import parselmouth

            proc = samples.astype(np.float64)
            min_len = int(0.08 * sr)
            if len(proc) < min_len:
                proc = np.pad(proc, (0, min_len - len(proc)))
            snd = parselmouth.Sound(proc, sampling_frequency=float(sr))
            pitch = snd.to_pitch(time_step=0.015, pitch_floor=65.0, pitch_ceiling=400.0)
            p_freqs = pitch.selected_array["frequency"]
            voiced = [float(f) for f in p_freqs if f > 0.0 and np.isfinite(f)]
            if voiced:
                f0_median_hz = round(float(np.median(voiced)), 2)

            formant = snd.to_formant_burg(
                time_step=0.015,
                max_number_of_formants=5,
                maximum_formant=5500.0,
            )
            f1s, f2s, f3s = [], [], []
            for t_val in formant.xs():
                f1 = float(formant.get_value_at_time(1, float(t_val)))
                f2 = float(formant.get_value_at_time(2, float(t_val)))
                f3 = float(formant.get_value_at_time(3, float(t_val)))
                if np.isfinite(f1) and np.isfinite(f2) and np.isfinite(f3) and f1 > 0 and f2 > 0 and f3 > 0:
                    f1s.append(f1)
                    f2s.append(f2)
                    f3s.append(f3)
            if f1s:
                f1_mean_hz = round(float(np.mean(f1s)), 1)
                f2_mean_hz = round(float(np.mean(f2s)), 1)
                f3_mean_hz = round(float(np.mean(f3s)), 1)
        except Exception:
            pass

    reasons: list[str] = []
    if duration_sec < 0.25 or duration_sec > 15.0:
        reasons.append(f"anomalous_duration:{duration_sec}s")
    if rms_db < -45.0 or rms_db > -3.0:
        reasons.append(f"anomalous_rms:{rms_db}dB")
    if peak_amp >= 0.99:
        reasons.append(f"clipping:{peak_amp}")
    if f0_median_hz is None or f0_median_hz < 65.0 or f0_median_hz > 380.0:
        reasons.append(f"anomalous_f0:{f0_median_hz}")
    if isinstance(per, (int, float)) and float(per) > 0.35:
        reasons.append(f"high_per:{round(float(per), 4)}")

    phoneme_acc_pct = round(max(0.0, 1.0 - float(per)) * 100.0, 2) if isinstance(per, (int, float)) else None
    return {
        "duration_sec": duration_sec,
        "rms_db": rms_db,
        "peak_amp": peak_amp,
        "vad_speech_ratio": vad_speech_ratio,
        "f0_median_hz": f0_median_hz,
        "f1_mean_hz": f1_mean_hz,
        "f2_mean_hz": f2_mean_hz,
        "f3_mean_hz": f3_mean_hz,
        "per": round(float(per), 4) if isinstance(per, (int, float)) else None,
        "phoneme_accuracy_pct": phoneme_acc_pct,
        "speaker_sim": round(float(speaker_sim), 4) if isinstance(speaker_sim, (int, float)) else None,
        "utmos": round(float(utmos), 4) if isinstance(utmos, (int, float)) else None,
        "coherence_alert": len(reasons) > 0,
        "coherence_reasons": reasons,
    }


_GDRIVE_ID_RE = re.compile(r"\(ID:\s*([A-Za-z0-9_-]+)\)")


def upload_to_gdrive(filepath: Path, folder_id: str, max_retries: int = 3) -> Optional[str]:
    """Mirror a local file to Google Drive via `gdrive mutate upload`, returning file ID or None."""
    gdrive_bin = shutil.which("gdrive") or "gdrive"
    for attempt in range(max_retries):
        try:
            proc = subprocess.run(
                [
                    gdrive_bin,
                    "mutate",
                    "upload",
                    str(filepath),
                    "--parent",
                    folder_id,
                    "--json",
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            out = (proc.stdout or "").strip()
            if proc.returncode == 0 and out:
                if out.startswith("{"):
                    try:
                        payload = json.loads(out)
                        file_id = payload.get("id") or (payload.get("file") or {}).get("id")
                        if file_id:
                            return str(file_id)
                    except Exception:
                        pass
                m = _GDRIVE_ID_RE.search(out)
                if m:
                    return m.group(1)
                return "uploaded"
            err_msg = (proc.stderr or out or f"exit {proc.returncode}").strip()
            print(
                f"[gdrive] upload failed (attempt {attempt + 1}/{max_retries}) for {filepath.name}: {err_msg}",
                file=sys.stderr,
            )
        except Exception as exc:
            print(
                f"[gdrive] upload exception (attempt {attempt + 1}/{max_retries}) for {filepath.name}: {exc}",
                file=sys.stderr,
            )
        if attempt < max_retries - 1:
            time.sleep(1.5 * (attempt + 1))
    return None


async def _synthesize_one(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    index: int,
    item: UtteranceItem,
    colab_url: str,
    colab_token: str,
) -> dict[str, Any]:
    payload = {
        "id": item.id,
        "variant": "TUPI_CLASSICO",
        "speaker_id": "navarro",
        "raw_text": item.raw_text,
        "ipa_phonemes": item.ipa_phonemes,
        "guarani_bridge_text": item.guarani_bridge_text,
        "kokoro_ipa_text": item.kokoro_ipa_text,
        "prosody_tag": item.prosody_tag,
        "engine": "mms_grn_seedvc",
        "audio_format": "wav",
    }
    headers = {"x-colab-token": colab_token} if colab_token else {}
    async with sem:
        last_err: Optional[str] = None
        for attempt in range(3):
            try:
                resp = await client.post(
                    f"{colab_url.rstrip('/')}/synthesize_and_verify",
                    headers=headers,
                    json=payload,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    data["_index"] = index
                    data["_item"] = item
                    return data
                last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
            if attempt < 2:
                await asyncio.sleep(2.0 * (attempt + 1))

        return {
            "_index": index,
            "_item": item,
            "id": item.id,
            "status": "ERROR",
            "failed_gate": "REQUEST_ERROR",
            "failure_reason": last_err or "Unknown error",
            "security_metrics": {},
            "phonetic_fidelity": {},
        }


def _load_checkpoint_ids(checkpoint_path: Path) -> set[str]:
    done: set[str] = set()
    if not checkpoint_path.is_file():
        return done
    for line in checkpoint_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if obj.get("artifact_id") and obj.get("status") != "ERROR" and obj.get("has_audio", True):
                done.add(str(obj["artifact_id"]))
        except Exception:
            continue
    return done


def _round_file_prefix(round_tag: str) -> str:
    tag = (round_tag or "b1k").strip()
    if tag == "b1k":
        return "batch_1000"
    if tag == "b2k":
        return "batch_2000"
    return f"batch_{tag}"


def _round_artifact_id(base_id: str, round_tag: str) -> str:
    tag = (round_tag or "b1k").strip()
    if tag == "b1k":
        return base_id
    return f"{base_id}_{tag}"


async def run_batch_1000(
    *,
    colab_url: str,
    colab_token: str,
    batch_size: int = 100,
    start_batch: int = 1,
    end_batch: int = 10,
    max_items: int = TARGET_COUNT,
    resume: bool = False,
    mirror_gdrive: bool = False,
    concurrency: int = 2,
    round_tag: str = "b1k",
    generated_dir: Path = GENERATED_DIR,
    manifests_dir: Path = MANIFESTS_DIR,
    dataset_root: Path = DEFAULT_DATASET_ROOT,
    synth_fn: Optional[Callable[[UtteranceItem], Awaitable[dict[str, Any]]]] = None,
    on_chunk_done: Optional[Callable[[int, list[dict[str, Any]], Path], None]] = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    utterances = gather_classical_tupi_utterances(target_count=max_items)
    generated_dir.mkdir(parents=True, exist_ok=True)
    manifests_dir.mkdir(parents=True, exist_ok=True)

    file_prefix = _round_file_prefix(round_tag)
    checkpoint_path = manifests_dir / f"{file_prefix}_checkpoint.jsonl"
    report_path = manifests_dir / f"{file_prefix}_report.json"

    completed_ids = _load_checkpoint_ids(checkpoint_path) if resume else set()
    gdrive_folders = load_gdrive_folders(manifests_dir / "gdrive_folders.json")

    ds_factory = DatasetFactory(root_dir=dataset_root)
    ds_factory.ensure_layout()
    ds_factory.load_catalog()

    cur_filter = AdaptiveCurriculumFilter(state_path=manifests_dir / "curriculum_state.json")

    total_batches = max(1, (len(utterances) + batch_size - 1) // batch_size)
    s_batch = max(1, start_batch)
    e_batch = min(total_batches, end_batch)

    sem = asyncio.Semaphore(max(1, concurrency))
    timeout = httpx.Timeout(TIMEOUT_SEC, connect=30.0)

    overall_tiers: Counter[str] = Counter()
    overall_alerts = 0
    overall_errors = 0
    batch_reports: list[dict[str, Any]] = []
    curriculum_samples: list[dict[str, Any]] = []
    marker_pers: dict[str, list[float]] = {m: [] for m in RARE_TUPI_MARKERS}

    client_cm = contextlib.nullcontext(None) if synth_fn is not None else httpx.AsyncClient(timeout=timeout)
    async with client_cm as client:
        for b_idx in range(s_batch, e_batch + 1):
            b_start = (b_idx - 1) * batch_size
            b_end = min(len(utterances), b_idx * batch_size)
            batch_items = [
                (i, utterances[i])
                for i in range(b_start, b_end)
                if _round_artifact_id(utterances[i].id, round_tag) not in completed_ids
            ]
            if not batch_items:
                continue

            if synth_fn is None and hasattr(client, "get"):
                try:
                    h_headers = {"x-colab-token": colab_token} if colab_token else {}
                    h_resp = await client.get(f"{colab_url.rstrip('/')}/health", headers=h_headers)
                    if h_resp.status_code >= 500:
                        raise RuntimeError(
                            f"Colab tunnel offline / health check HTTP {h_resp.status_code} before batch {b_idx}"
                        )
                except httpx.RequestError as exc:
                    raise RuntimeError(
                        f"Colab tunnel offline / health check failed before batch {b_idx}: {exc}"
                    ) from exc

            if synth_fn is not None:
                async def _call_synth_fn(idx: int, item: UtteranceItem) -> dict[str, Any]:
                    async with sem:
                        try:
                            data = await synth_fn(item)
                            data["_index"] = idx
                            data["_item"] = item
                            return data
                        except Exception as exc:
                            return {
                                "_index": idx,
                                "_item": item,
                                "id": item.id,
                                "status": "ERROR",
                                "failed_gate": "REQUEST_ERROR",
                                "failure_reason": f"{type(exc).__name__}: {exc}",
                                "security_metrics": {},
                                "phonetic_fidelity": {},
                            }

                tasks = [_call_synth_fn(idx, item) for idx, item in batch_items]
            else:
                tasks = [
                    _synthesize_one(client, sem, idx, item, colab_url, colab_token)
                    for idx, item in batch_items
                ]
            results = await asyncio.gather(*tasks)
            results.sort(key=lambda r: r["_index"])

            req_errors = sum(
                1 for r in results if r.get("status") == "ERROR" or not r.get("audio_b64")
            )
            if req_errors >= 8:
                raise RuntimeError(
                    f"Colab tunnel offline / repeated HTTP 530 or REQUEST_ERROR in batch {b_idx} "
                    f"({req_errors}/{len(results)} failed)"
                )

            batch_summary_items: list[dict[str, Any]] = []
            batch_tiers: Counter[str] = Counter()
            batch_alerts = 0
            batch_errors = 0
            pending_uploads: list[tuple[Path, Path, dict[str, Any], str, dict[str, Any]]] = []

            for res in results:
                item: UtteranceItem = res["_item"]
                status = res.get("status", "ERROR")
                failed_gate = res.get("failed_gate")
                sec = res.get("security_metrics") or {}
                fidelity = res.get("phonetic_fidelity") or {}
                per_val = sec.get("per")
                sim_val = sec.get("speaker_sim")
                utmos_val = sec.get("utmos")

                approved = status == "APPROVED_ALL_5_GATES"
                p_acc = max(0.0, 1.0 - float(per_val)) if isinstance(per_val, (int, float)) else 0.0
                tier = cur_filter.classify_tier(
                    phoneme_acc=p_acc,
                    speaker_sim=float(sim_val or 0.0),
                    utmos=float(utmos_val or 0.0),
                    acoustic_passed=approved,
                    phonetic_passed=approved,
                )
                is_rejected = (not approved) or (tier == "rejected")
                if is_rejected:
                    tier = "rejected"

                audio_b64 = res.get("audio_b64") or ""
                artifact_id = _round_artifact_id(item.id, round_tag)
                if isinstance(per_val, (int, float)):
                    curriculum_samples.append(
                        {
                            "phoneme_acc": p_acc,
                            "speaker_sim": float(sim_val) if sim_val is not None else None,
                            "utmos": float(utmos_val) if utmos_val is not None else None,
                            "acoustic_passed": approved,
                            "phonetic_passed": approved,
                        }
                    )
                    ipa_str = item.ipa_phonemes or ""
                    for marker in RARE_TUPI_MARKERS:
                        if marker.strip("/") in ipa_str:
                            marker_pers[marker].append(float(per_val))
                coherence: dict[str, Any] = {
                    "duration_sec": res.get("duration_sec") or 0.0,
                    "per": per_val,
                    "phoneme_accuracy_pct": round(p_acc * 100.0, 2) if isinstance(per_val, (int, float)) else None,
                    "speaker_sim": sim_val,
                    "utmos": utmos_val,
                    "coherence_alert": False,
                    "coherence_reasons": [],
                }
                ds_dump: Optional[dict[str, Any]] = None
                gdrive_wav_id: Optional[str] = None
                gdrive_json_id: Optional[str] = None

                if audio_b64:
                    gen_wav = generated_dir / f"{artifact_id}.wav"
                    gen_wav.write_bytes(base64.b64decode(audio_b64))
                    coherence = compute_coherence_metrics(gen_wav, per_val, sim_val, utmos_val)

                    if not is_rejected:
                        phonemes = tokenize_tupi_ipa(item.ipa_phonemes)
                        ds_meta = DatasetSampleMetadata(
                            sample_id=artifact_id,
                            source_type="synthetic_neural",
                            source_recording_id=item.rag_id,
                            word=item.raw_text,
                            ipa=item.ipa_phonemes,
                            phonemes=phonemes,
                            speaker_id="navarro",
                            generation_method="mms_grn_seedvc",
                            generation_parameters={
                                "engine": "mms_grn_seedvc",
                                "variant": "TUPI_CLASSICO",
                                "batch": f"batch_1000_b{b_idx:02d}",
                            },
                            sample_rate=int(res.get("sample_rate") or 24000),
                            duration=coherence.get("duration_sec"),
                            phonetic_quality_status="approved",
                            quality_score=round(
                                AdaptiveCurriculumFilter.compute_composite_score(
                                    p_acc, float(sim_val or 0.0), float(utmos_val or 0.0)
                                )
                                * 100.0,
                                2,
                            ),
                            review_status="auto_approved",
                            corpus_version="navarro-2013-v1",
                            audio_path=str(gen_wav),
                            quality_tier=tier,
                            curriculum_run_id=str(cur_filter.run_index),
                            phoneme_accuracy_pct=coherence.get("phoneme_accuracy_pct"),
                        )
                        ingested = ds_factory.ingest_sample(ds_meta, audio_source_path=gen_wav, copy_audio=True)
                        ds_dump = ingested.model_dump()

                    gen_record = {
                        "artifact_id": artifact_id,
                        "word": item.raw_text,
                        "word_id": item.id,
                        "ipa": item.ipa_phonemes,
                        "method": "mms_grn_seedvc",
                        "source_type": "synthetic_neural",
                        "quality_tier": tier,
                        "excluded_from_training": is_rejected,
                        "sample_rate": int(res.get("sample_rate") or 24000),
                        "duration_sec": coherence.get("duration_sec"),
                        "audio_url": f"/api/navarro/generated/{artifact_id}/audio",
                        "waveform_url": f"/api/navarro/generated/{artifact_id}/waveform",
                        "inspection_url": f"/api/navarro/inspection/generated/{artifact_id}",
                        "coherence_alert": coherence["coherence_alert"],
                        "coherence_reasons": coherence["coherence_reasons"],
                        "coherence_metrics": coherence,
                        "gdrive_file_id": None,
                        "gdrive_meta_file_id": None,
                        "validation": {
                            "final_status": "approved" if not is_rejected else "rejected",
                            "failed_gate": failed_gate,
                            "failure_reason": res.get("failure_reason"),
                            "recognized_ipa": res.get("recognized_ipa", ""),
                            "security_metrics": sec,
                            "phonetic_fidelity": fidelity,
                        },
                        "dataset_sample": ds_dump,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    }
                    gen_json = generated_dir / f"{artifact_id}.json"
                    gen_json.write_text(json.dumps(gen_record, ensure_ascii=False, indent=2), encoding="utf-8")

                    ckpt_entry = {
                        "artifact_id": artifact_id,
                        "batch_index": b_idx,
                        "raw_text": item.raw_text,
                        "status": status,
                        "has_audio": True,
                        "quality_tier": tier,
                        "excluded_from_training": is_rejected,
                        "coherence_alert": coherence["coherence_alert"],
                        "gdrive_file_id": None,
                        "gdrive_meta_file_id": None,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                    if mirror_gdrive:
                        folder_id = gdrive_folders["rejected" if is_rejected else "approved"]
                        pending_uploads.append((gen_wav, gen_json, gen_record, folder_id, ckpt_entry))
                else:
                    batch_errors += 1
                    overall_errors += 1
                    ckpt_entry = {
                        "artifact_id": artifact_id,
                        "batch_index": b_idx,
                        "raw_text": item.raw_text,
                        "status": status,
                        "has_audio": False,
                        "quality_tier": tier,
                        "excluded_from_training": is_rejected,
                        "coherence_alert": coherence["coherence_alert"],
                        "gdrive_file_id": None,
                        "gdrive_meta_file_id": None,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }

                batch_tiers[tier] += 1
                overall_tiers[tier] += 1
                if coherence["coherence_alert"]:
                    batch_alerts += 1
                    overall_alerts += 1

                batch_summary_items.append(ckpt_entry)

            if mirror_gdrive and pending_uploads:
                upload_sem = asyncio.Semaphore(4)

                async def _mirror_item(
                    wav_p: Path,
                    json_p: Path,
                    rec: dict[str, Any],
                    folder_id: str,
                    ckpt: dict[str, Any],
                ) -> None:
                    async with upload_sem:
                        wav_id = await asyncio.to_thread(upload_to_gdrive, wav_p, folder_id)
                        if wav_id:
                            rec["gdrive_file_id"] = wav_id
                            ckpt["gdrive_file_id"] = wav_id
                            json_p.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
                        meta_id = await asyncio.to_thread(upload_to_gdrive, json_p, folder_id)
                        if meta_id:
                            rec["gdrive_meta_file_id"] = meta_id
                            ckpt["gdrive_meta_file_id"] = meta_id
                            json_p.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

                await asyncio.gather(*[_mirror_item(*args) for args in pending_uploads])

            with checkpoint_path.open("a", encoding="utf-8") as cf:
                for ckpt_entry in batch_summary_items:
                    if ckpt_entry.get("status") != "ERROR" and ckpt_entry.get("has_audio", False):
                        cf.write(json.dumps(ckpt_entry, ensure_ascii=False) + "\n")

            batch_manifest = {
                "batch_index": b_idx,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "count": len(batch_summary_items),
                "tier_counts": dict(batch_tiers),
                "coherence_alerts": batch_alerts,
                "errors": batch_errors,
                "items": batch_summary_items,
            }
            batch_manifest_path = manifests_dir / f"{file_prefix}_batch_{b_idx:02d}.json"
            batch_manifest_path.write_text(
                json.dumps(batch_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if on_chunk_done is not None:
                on_chunk_done(b_idx, batch_summary_items, checkpoint_path)
            if mirror_gdrive:
                await asyncio.to_thread(upload_to_gdrive, batch_manifest_path, gdrive_folders["manifests"])
            batch_reports.append(
                {
                    "batch_index": b_idx,
                    "count": len(batch_summary_items),
                    "tier_counts": dict(batch_tiers),
                    "coherence_alerts": batch_alerts,
                    "errors": batch_errors,
                }
            )

    ds_factory.write_catalog_jsonl("catalog.jsonl")
    curriculum_rec: Optional[dict[str, Any]] = None
    if curriculum_samples:
        mean_marker_per = {
            m: round(sum(vals) / len(vals), 6)
            for m, vals in marker_pers.items()
            if vals
        }
        rec_obj = cur_filter.record_run(curriculum_samples, marker_per=mean_marker_per)
        curriculum_rec = rec_obj.model_dump()

    final_report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "elapsed_sec": round(time.perf_counter() - t0, 2),
        "colab_url": colab_url,
        "variant": "TUPI_CLASSICO",
        "round_tag": round_tag,
        "target_count": len(utterances),
        "tier_counts": dict(overall_tiers),
        "coherence_alerts": overall_alerts,
        "errors": overall_errors,
        "batches": batch_reports,
        "curriculum_run": curriculum_rec,
        "checkpoint_path": str(checkpoint_path),
    }
    report_path.write_text(json.dumps(final_report, ensure_ascii=False, indent=2), encoding="utf-8")
    if mirror_gdrive:
        await asyncio.to_thread(upload_to_gdrive, report_path, gdrive_folders["manifests"])
    return final_report


def consolidate_and_backfill(
    *,
    batch_size: int = 100,
    mirror_gdrive: bool = True,
    generated_dir: Path = GENERATED_DIR,
    manifests_dir: Path = MANIFESTS_DIR,
) -> dict[str, Any]:
    """Backfill missing Google Drive IDs sequentially (1.0s spacing, 5 retries) and rebuild consolidated manifests."""
    t0 = time.perf_counter()
    checkpoint_path = manifests_dir / "batch_1000_checkpoint.jsonl"
    report_path = manifests_dir / "batch_1000_report.json"
    gdrive_folders = load_gdrive_folders(manifests_dir / "gdrive_folders.json")

    if not checkpoint_path.is_file():
        raise FileNotFoundError(f"Checkpoint not found: {checkpoint_path}")

    # Deduplicate by artifact_id preserving order
    ordered_ids: list[str] = []
    ckpt_by_id: dict[str, dict[str, Any]] = {}
    for line in checkpoint_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        aid = obj.get("artifact_id")
        if not aid:
            continue
        aid = str(aid)
        if aid not in ckpt_by_id:
            ordered_ids.append(aid)
        ckpt_by_id[aid] = obj

    tier_counts: Counter[str] = Counter()
    approved_for_training_count = 0
    rejected_retained_audible_count = 0
    coherence_alerts = 0
    gdrive_mirrored_wavs = 0
    gdrive_mirrored_metas = 0
    backfilled_wavs = 0
    backfilled_metas = 0

    pers: list[float] = []
    utmos_vals: list[float] = []
    sim_vals: list[float] = []
    f0_vals: list[float] = []

    updated_ckpts: list[dict[str, Any]] = []
    batches_map: dict[int, list[dict[str, Any]]] = {}

    for idx, aid in enumerate(ordered_ids):
        ckpt = dict(ckpt_by_id[aid])
        b_idx = int(ckpt.get("batch_index") or (idx // batch_size) + 1)
        json_p = generated_dir / f"{aid}.json"
        wav_p = generated_dir / f"{aid}.wav"

        rec: dict[str, Any] = {}
        if json_p.is_file():
            try:
                rec = json.loads(json_p.read_text(encoding="utf-8"))
            except Exception:
                rec = {}

        tier = str(rec.get("quality_tier") or ckpt.get("quality_tier") or "rejected")
        is_rejected = bool(rec.get("excluded_from_training", tier == "rejected"))
        folder_id = gdrive_folders["rejected" if is_rejected else "approved"]

        if mirror_gdrive and json_p.is_file():
            changed = False
            if not rec.get("gdrive_file_id") and wav_p.is_file():
                wav_id = upload_to_gdrive(wav_p, folder_id, max_retries=5)
                if wav_id:
                    rec["gdrive_file_id"] = wav_id
                    backfilled_wavs += 1
                    changed = True
                time.sleep(1.0)
            if not rec.get("gdrive_meta_file_id"):
                if changed:
                    json_p.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
                meta_id = upload_to_gdrive(json_p, folder_id, max_retries=5)
                if meta_id:
                    rec["gdrive_meta_file_id"] = meta_id
                    backfilled_metas += 1
                    changed = True
                time.sleep(1.0)
            if changed:
                json_p.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

        wav_gid = rec.get("gdrive_file_id") or ckpt.get("gdrive_file_id")
        meta_gid = rec.get("gdrive_meta_file_id") or ckpt.get("gdrive_meta_file_id")
        if wav_gid:
            gdrive_mirrored_wavs += 1
        if meta_gid:
            gdrive_mirrored_metas += 1

        alert = bool(rec.get("coherence_alert", ckpt.get("coherence_alert", False)))
        if alert:
            coherence_alerts += 1

        tier_counts[tier] += 1
        if is_rejected:
            rejected_retained_audible_count += 1
        else:
            approved_for_training_count += 1

        cm = rec.get("coherence_metrics") or {}
        sec = (rec.get("validation") or {}).get("security_metrics") or {}
        per_v = cm.get("per") if cm.get("per") is not None else sec.get("per")
        utmos_v = cm.get("utmos") if cm.get("utmos") is not None else sec.get("utmos")
        sim_v = cm.get("speaker_sim") if cm.get("speaker_sim") is not None else sec.get("speaker_sim")
        f0_v = cm.get("f0_median_hz")

        if isinstance(per_v, (int, float)):
            pers.append(float(per_v))
        if isinstance(utmos_v, (int, float)):
            utmos_vals.append(float(utmos_v))
        if isinstance(sim_v, (int, float)):
            sim_vals.append(float(sim_v))
        if isinstance(f0_v, (int, float)):
            f0_vals.append(float(f0_v))

        ckpt["batch_index"] = b_idx
        ckpt["quality_tier"] = tier
        ckpt["excluded_from_training"] = is_rejected
        ckpt["coherence_alert"] = alert
        ckpt["gdrive_file_id"] = wav_gid
        ckpt["gdrive_meta_file_id"] = meta_gid
        updated_ckpts.append(ckpt)
        batches_map.setdefault(b_idx, []).append(ckpt)

    # Rewrite deduplicated/backfilled checkpoint
    checkpoint_path.write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in updated_ckpts) + ("\n" if updated_ckpts else ""),
        encoding="utf-8",
    )

    # Rebuild per-batch manifests cleanly
    batch_summaries: list[dict[str, Any]] = []
    for b_idx in sorted(batches_map.keys()):
        b_items = batches_map[b_idx]
        b_tiers: Counter[str] = Counter(str(it.get("quality_tier") or "rejected") for it in b_items)
        b_alerts = sum(1 for it in b_items if it.get("coherence_alert"))
        b_manifest = {
            "batch_index": b_idx,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "count": len(b_items),
            "tier_counts": dict(b_tiers),
            "coherence_alerts": b_alerts,
            "errors": 0,
            "items": b_items,
        }
        b_path = manifests_dir / f"batch_1000_batch_{b_idx:02d}.json"
        b_path.write_text(json.dumps(b_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        batch_summaries.append(
            {
                "batch_index": b_idx,
                "count": len(b_items),
                "tier_counts": dict(b_tiers),
                "coherence_alerts": b_alerts,
                "errors": 0,
            }
        )

    def _mean(xs: list[float]) -> Optional[float]:
        return round(sum(xs) / len(xs), 4) if xs else None

    mean_per = _mean(pers)
    mean_acc = round((1.0 - mean_per) * 100.0, 2) if mean_per is not None else None
    consolidated_report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "elapsed_sec": round(time.perf_counter() - t0, 2),
        "variant": "TUPI_CLASSICO",
        "total_items": len(updated_ckpts),
        "tier_counts": dict(tier_counts),
        "approved_for_training_count": approved_for_training_count,
        "rejected_retained_audible_count": rejected_retained_audible_count,
        "coherence_alerts": coherence_alerts,
        "gdrive_mirrored_wavs": gdrive_mirrored_wavs,
        "gdrive_mirrored_metas": gdrive_mirrored_metas,
        "backfilled_wavs": backfilled_wavs,
        "backfilled_metas": backfilled_metas,
        "mean_per": mean_per,
        "mean_phoneme_accuracy_pct": mean_acc,
        "mean_utmos": _mean(utmos_vals),
        "mean_speaker_sim": _mean(sim_vals),
        "mean_f0_median_hz": _mean(f0_vals),
        "batches": batch_summaries,
        "checkpoint_path": str(checkpoint_path),
    }
    report_path.write_text(json.dumps(consolidated_report, ensure_ascii=False, indent=2), encoding="utf-8")
    if mirror_gdrive:
        upload_to_gdrive(report_path, gdrive_folders["manifests"], max_retries=5)
    return consolidated_report


def _parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run 1,000-audio Classical Tupi Antigo Colab batch.")
    parser.add_argument("--colab-url", default=DEFAULT_COLAB_URL)
    parser.add_argument("--colab-token", default=getattr(settings, "colab_auth_token", "") or DEFAULT_COLAB_TOKEN)
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--start-batch", type=int, default=1)
    parser.add_argument("--end-batch", type=int, default=10)
    parser.add_argument("--max-items", type=int, default=TARGET_COUNT)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--mirror-gdrive", action="store_true")
    parser.add_argument("--consolidate-and-backfill", action="store_true")
    parser.add_argument("--round-tag", default="b1k")
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = _parse_args()
    if args.consolidate_and_backfill:
        summary = consolidate_and_backfill(
            batch_size=args.batch_size,
            mirror_gdrive=args.mirror_gdrive,
        )
    else:
        summary = asyncio.run(
            run_batch_1000(
                colab_url=args.colab_url,
                colab_token=args.colab_token,
                batch_size=args.batch_size,
                start_batch=args.start_batch,
                end_batch=args.end_batch,
                max_items=args.max_items,
                resume=args.resume,
                mirror_gdrive=args.mirror_gdrive,
                concurrency=args.concurrency,
                round_tag=args.round_tag,
            )
        )
    print(json.dumps(summary, indent=2, ensure_ascii=False))

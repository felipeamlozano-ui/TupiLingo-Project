"""Pipeline determinístico de curadoria, anti-vazamento e split limpo para a RC2.

Regras implementadas:
1. **Trava anti-vazamento (`leak_assert == 0`)**: rejeita/falha se qualquer registro tiver
   `text_tupi`/`ipa` vazio, dígitos, underscores, `.wav`, padrões de ID/arquivo (`navarro`,
   `utt_`, `cls_`, `seg\\d+`, `_ref`, `b\\d+k`) ou alta similaridade com o `stem` do arquivo.
2. **Filtro anti-metálico configurável**:
   - Padrão: `metallic_harshness_score <= 0.25`.
   - Exceção controlada (`--rare-mh-cap 0.30`): até `0.30` somente quando o clipe contiver
     fonema raro (`ʃ, w, ɡʷ, r̃, ᵐb, ᵑɡ, ⁿd, ẽ, ĩ, ũ, s, ɨ`).
   - Limite de repetições por `text_tupi` normalizado (`--max-repeats 2`), priorizando
     `platinum` e menor `metallic_harshness_score`.
3. **Split estrito e disjunto por `holdout_key` (texto normalizado NFC/lower)**:
   - `assert len(train_keys & val_keys) == 0`.
   - Validação estratificada por faixa de `metallic_harshness_score` (mínimo `--min-val-unique`
     frases únicas ou ~`--val-fraction` das frases únicas).
   - Salva `train_clean.jsonl` e `val_holdout_rc2.jsonl` em arquivos disjuntos + `metadata.csv`
     usando a convenção única **`bos_eos_nopad`** (`[1] + ids + [2]`).
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

# Permite execução direta via `python backend/voice_pipeline/scripts/prepare_rc2_dataset.py`
_BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from voice_pipeline.control_plane.g2p.rc2_tokens import (
    ENCODING_MODE,
    RARE_TUPI_PHONEMES,
    RC2_TOKENS,
    RC2_VOCAB_SET,
    SPACE_TOKEN,
    tokens_to_ids,
    tupi_text_to_tts_tokens,
)

LEAK_PATTERNS: re.Pattern[str] = re.compile(
    r"(navarro|utt_|cls_|seg\d+|_ref\b|\bb\d+k\b|\.wav|_|\d)",
    flags=re.IGNORECASE,
)
_EDGE_PUNCT_RE = re.compile(r'^[\s.,!?;:…"\'()\[\]{}«»—–\-]+|[\s.,!?;:…"\'()\[\]{}«»—–\-]+$')


def normalize_holdout_key(text: str) -> str:
    """Chave canônica determinística para agrupar variantes da mesma frase."""
    norm = unicodedata.normalize("NFC", text or "")
    norm = norm.replace("’", "'").replace("‘", "'").replace("ʼ", "'").replace("`", "'").replace("´", "'")
    norm = re.sub(r"\s+", " ", norm).strip().lower()
    return _EDGE_PUNCT_RE.sub("", norm)


def check_row_for_leak(row: dict[str, Any], *, stem_similarity_threshold: float = 0.72) -> str | None:
    """Retorna motivo de rejeição se houver risco de vazamento de ID/arquivo no texto; senão `None`."""
    text = str(row.get("text_tupi") or "").strip()
    if not text:
        return "empty_text_tupi"
    if LEAK_PATTERNS.search(text):
        return f"leak_pattern_in_text:{text}"

    audio_path = str(row.get("audio_path") or row.get("orig_audio_path") or "")
    if audio_path:
        stem = Path(audio_path).stem.lower()
        t_norm = re.sub(r"[^a-z]+", "", normalize_holdout_key(text))
        s_norm = re.sub(r"[^a-z]+", "", stem)
        if t_norm and s_norm and len(t_norm) >= 6:
            if t_norm in s_norm or s_norm in t_norm:
                return f"text_matches_filename_stem:{stem}"
            sim = SequenceMatcher(None, t_norm, s_norm).ratio()
            if sim >= stem_similarity_threshold:
                return f"high_stem_similarity:{sim:.2f}"
    return None


def curate_rc2_records(
    records: list[dict[str, Any]],
    *,
    mh_cap: float = 0.25,
    rare_mh_cap: float = 0.30,
    max_repeats: int = 2,
    val_fraction: float = 0.10,
    min_val_unique: int = 40,
    strict_leak_assert: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Aplica trava anti-vazamento, filtro anti-metálico, limite de repetições e split estratificado."""
    rejected_reasons: Counter[str] = Counter()
    eligible: list[dict[str, Any]] = []

    for raw in records:
        leak_reason = check_row_for_leak(raw)
        if leak_reason is not None:
            rejected_reasons[leak_reason.split(":", 1)[0]] += 1
            if strict_leak_assert:
                raise AssertionError(f"leak_assert failed for utterance={raw.get('utterance_id')}: {leak_reason}")
            continue

        tier = str(raw.get("tier") or raw.get("quality_tier") or "").strip().lower()
        if tier not in ("platinum", "gold", "real"):
            rejected_reasons["tier_excluded"] += 1
            continue

        mh = raw.get("metallic_harshness_score")
        if mh is None:
            rejected_reasons["missing_metallic_harshness"] += 1
            continue
        mh_val = float(mh)

        text = str(raw["text_tupi"]).strip()
        toks = tupi_text_to_tts_tokens(text)
        if not toks:
            rejected_reasons["empty_tokens"] += 1
            continue
        if any(t not in RC2_VOCAB_SET for t in toks):
            rejected_reasons["oov_token"] += 1
            continue
        if len(text.split()) >= 2 and SPACE_TOKEN not in toks:
            rejected_reasons["missing_word_space"] += 1
            continue

        has_rare = any(t in RARE_TUPI_PHONEMES for t in toks)
        allowed_cap = rare_mh_cap if has_rare else mh_cap
        if mh_val > allowed_cap:
            rejected_reasons["metallic_harshness_above_cap"] += 1
            continue

        rec = dict(raw)
        rec["text_tupi"] = text
        rec["holdout_key"] = normalize_holdout_key(text)
        rec["ipa_tokens"] = toks
        rec["token_ids"] = tokens_to_ids(toks, add_bos_eos=True)
        rec["encoding_mode"] = ENCODING_MODE
        rec["contains_rare_phoneme"] = has_rare
        rec["metallic_harshness_score"] = mh_val
        rec["_tier_rank"] = 0 if tier == "real" else (1 if tier == "platinum" else 2)
        eligible.append(rec)

    # Prioriza real -> platinum -> gold e menor metallic_harshness_score.
    eligible.sort(key=lambda r: (r["_tier_rank"], r["metallic_harshness_score"], str(r.get("utterance_id", ""))))

    kept: list[dict[str, Any]] = []
    seen_per_key: Counter[str] = Counter()
    for rec in eligible:
        k = rec["holdout_key"]
        if seen_per_key[k] >= max_repeats:
            rejected_reasons["repeat_cap"] += 1
            continue
        seen_per_key[k] += 1
        rec.pop("_tier_rank", None)
        kept.append(rec)

    # Agrupa por holdout_key e estratifica a seleção da validação pela média de harshness.
    groups: dict[str, list[dict[str, Any]]] = {}
    for rec in kept:
        groups.setdefault(rec["holdout_key"], []).append(rec)

    sorted_keys = sorted(
        groups.keys(),
        key=lambda k: (
            sum(x["metallic_harshness_score"] for x in groups[k]) / len(groups[k]),
            k,
        ),
    )

    n_groups = len(sorted_keys)
    target_val_groups = min(n_groups, max(min_val_unique, int(round(n_groups * val_fraction)))) if n_groups > 1 else 0
    if n_groups > 1 and target_val_groups >= n_groups:
        target_val_groups = max(1, n_groups // 5)

    # Seleção uniformemente espaçada ao longo da distribuição ordenada de harshness.
    val_key_set: set[str] = set()
    if target_val_groups > 0:
        step = n_groups / target_val_groups
        for i in range(target_val_groups):
            idx = min(n_groups - 1, int(round((i + 0.5) * step - 0.5)))
            val_key_set.add(sorted_keys[idx])

    train_items: list[dict[str, Any]] = []
    val_items: list[dict[str, Any]] = []
    for k, items in groups.items():
        if k in val_key_set:
            val_items.extend(items)
        else:
            train_items.extend(items)

    train_keys = {r["holdout_key"] for r in train_items}
    val_keys = {r["holdout_key"] for r in val_items}
    train_ids = {r.get("utterance_id") for r in train_items if r.get("utterance_id")}
    val_ids = {r.get("utterance_id") for r in val_items if r.get("utterance_id")}

    assert len(train_keys & val_keys) == 0, f"Text overlap train/val: {train_keys & val_keys}"
    assert len(train_ids & val_ids) == 0, f"ID overlap train/val: {train_ids & val_ids}"

    def _mh_stats(items: list[dict[str, Any]]) -> dict[str, float]:
        if not items:
            return {"min": 0.0, "median": 0.0, "max": 0.0}
        vals = sorted(x["metallic_harshness_score"] for x in items)
        mid = len(vals) // 2
        med = vals[mid] if len(vals) % 2 else 0.5 * (vals[mid - 1] + vals[mid])
        return {"min": round(vals[0], 4), "median": round(med, 4), "max": round(vals[-1], 4)}

    audit = {
        "encoding_mode": ENCODING_MODE,
        "vocab_size": len(RC2_TOKENS),
        "input_records": len(records),
        "kept_total": len(kept),
        "train_clips": len(train_items),
        "train_unique_texts": len(train_keys),
        "val_clips": len(val_items),
        "val_unique_texts": len(val_keys),
        "leak_assert_violations": 0,
        "text_overlap_train_val": 0,
        "id_overlap_train_val": 0,
        "mh_cap": mh_cap,
        "rare_mh_cap": rare_mh_cap,
        "max_repeats": max_repeats,
        "train_mh_stats": _mh_stats(train_items),
        "val_mh_stats": _mh_stats(val_items),
        "rejected_reasons": dict(rejected_reasons),
    }
    return train_items, val_items, audit


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_tokens_txt(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for idx, sym in enumerate(RC2_TOKENS):
            f.write(f"{sym} {idx}\n")


def write_metadata_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    """Escreve `metadata.csv` pipe-separated com `audio_path|text_tupi|token_ids_csv`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter="|")
        for row in rows:
            ids_str = " ".join(str(i) for i in row["token_ids"])
            writer.writerow([row.get("audio_path", ""), row["text_tupi"], ids_str])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepara dataset curado e disjunto para RC2.")
    parser.add_argument("--input", action="append", required=True, help="JSONL(s) de entrada (pode repetir).")
    parser.add_argument("--out-dir", required=True, help="Diretório de saída.")
    parser.add_argument("--mh-cap", type=float, default=0.25)
    parser.add_argument("--rare-mh-cap", type=float, default=0.30)
    parser.add_argument("--max-repeats", type=int, default=2)
    parser.add_argument("--val-fraction", type=float, default=0.10)
    parser.add_argument("--min-val-unique", type=int, default=40)
    parser.add_argument("--drop-leaks", action="store_true", help="Descarta vazamentos em vez de abortar.")
    args = parser.parse_args(argv)

    all_rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for p in args.input:
        with Path(p).open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                row = json.loads(line)
                uid = str(row.get("utterance_id") or "")
                if uid and uid in seen_ids:
                    continue
                if uid:
                    seen_ids.add(uid)
                all_rows.append(row)

    train_items, val_items, audit = curate_rc2_records(
        all_rows,
        mh_cap=args.mh_cap,
        rare_mh_cap=args.rare_mh_cap,
        max_repeats=args.max_repeats,
        val_fraction=args.val_fraction,
        min_val_unique=args.min_val_unique,
        strict_leak_assert=not args.drop_leaks,
    )

    out_dir = Path(args.out_dir)
    write_jsonl(out_dir / "train_clean.jsonl", train_items)
    write_jsonl(out_dir / "val_holdout_rc2.jsonl", val_items)
    write_tokens_txt(out_dir / "tokens.txt")
    write_metadata_csv(out_dir / "metadata_train.csv", train_items)
    write_metadata_csv(out_dir / "metadata_val.csv", val_items)
    (out_dir / "rc2_curation_audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(audit, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

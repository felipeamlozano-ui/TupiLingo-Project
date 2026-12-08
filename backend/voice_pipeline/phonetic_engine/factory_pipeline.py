"""End-to-end Navarro Phonetic Factory orchestrator (Fase 9/10).

Wires together:
- Corpus & segmentation manifests (`corpus_manifest.json`, `segmentation_report.json`)
- Classical Tupi PhoneticIR compilation (`phonology/`)
- Acoustic feature extraction (`acoustic/feature_extraction.py`)
- Strategy A (`reference_generator.py`), Strategy B (`augmentation.py`),
  Strategy C (`articulatory_generator.py`), Strategy D (`neural_adapter.py`)
- Verification (`PhoneticQualityGate` + `IndependentAuditorV2` + `reconcile_gate_and_audit`)
- `DatasetFactory`, leak-free `split_grouped_by_recording`, `verify_no_group_leakage`,
  `validate_dataset`, and `export_all_formats`
- `ReproducibleBenchmarkRunner` & consolidated `factory_report.json`.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Optional

import numpy as np
from pydantic import BaseModel, Field

from voice_pipeline.phonetic_engine.acoustic.feature_extraction import (
    extract_acoustic_features,
    load_audio_mono,
)
from voice_pipeline.phonetic_engine.dataset import (
    DatasetFactory,
    DatasetSampleMetadata,
    export_all_formats,
    split_grouped_by_recording,
    validate_dataset,
    verify_no_group_leakage,
)
from voice_pipeline.phonetic_engine.experiments import (
    BenchmarkConfig,
    BenchmarkSampleInput,
    ExperimentRegistry,
    GeneratedArtifact,
    ReproducibleBenchmarkRunner,
)
from voice_pipeline.phonetic_engine.generation import (
    AugmentationParams,
    augment_audio,
    generate_articulatory_audio,
    process_reference_segment,
)
from voice_pipeline.phonetic_engine.linguistic_ground_truth import TupiGroundTruthRegistry
from voice_pipeline.phonetic_engine.phonetic_compiler import PhoneticIR, TupiPhoneticCompiler
from voice_pipeline.phonetic_engine.phonology import (
    NAVARRO_22_CORPUS,
    normalize_lookup_key,
)
from voice_pipeline.phonetic_engine.verification import (
    IndependentAuditorV2,
    PhoneticQualityGate,
    reconcile_gate_and_audit,
)

DEFAULT_UNSEEN_WORDS: tuple[str, ...] = ("kunumĩ", "îasy", "ygarusu")

DEFAULT_AUGMENTATION_PRESETS: tuple[AugmentationParams, ...] = (
    AugmentationParams(
        speed_factor=0.96,
        gain_db=0.5,
        noise_snr_db=38.0,
        eq_tilt_db=0.5,
        seed=101,
    ),
    AugmentationParams(
        speed_factor=1.04,
        gain_db=-0.5,
        noise_snr_db=36.0,
        eq_tilt_db=-0.5,
        seed=202,
    ),
)


class FactoryPipelineConfig(BaseModel):
    """Configuration for the end-to-end Navarro Phonetic Factory run."""

    corpus_manifest_path: Path = Field(
        default_factory=lambda: (
            Path(__file__).resolve().parents[1]
            / "data"
            / "corpus"
            / "manifests"
            / "corpus_manifest.json"
        )
    )
    segmentation_report_path: Path = Field(
        default_factory=lambda: (
            Path(__file__).resolve().parents[1]
            / "data"
            / "corpus"
            / "manifests"
            / "segmentation_report.json"
        )
    )
    dataset_root: Path = Field(
        default_factory=lambda: Path(__file__).resolve().parents[1] / "data" / "dataset"
    )
    experiments_dir: Path = Field(
        default_factory=lambda: Path(__file__).resolve().parents[1] / "data" / "experiments"
    )
    corpus_version: str = "navarro-2013-v1"
    experiment_id: str = "navarro_factory_benchmark_v1"
    seed: int = 42
    unseen_words: list[str] = Field(default_factory=lambda: list(DEFAULT_UNSEEN_WORDS))
    augmentation_presets: list[AugmentationParams] = Field(
        default_factory=lambda: list(DEFAULT_AUGMENTATION_PRESETS)
    )
    run_benchmark: bool = True


def _clean_dataset_buckets(dataset_root: Path) -> None:
    """Reset generated dataset directories for idempotent factory runs."""
    if dataset_root.exists():
        for sub in (
            "real",
            "augmented",
            "synthetic",
            "rejected",
            "pending_review",
            "metadata",
            "manifests",
            "exports",
        ):
            target = dataset_root / sub
            if target.exists():
                shutil.rmtree(target)


def run_factory_pipeline(
    config: Optional[FactoryPipelineConfig] = None,
    clean_dataset: bool = True,
) -> dict[str, Any]:
    """Execute the full Navarro Phonetic Factory pipeline and return the consolidated report."""
    cfg = config or FactoryPipelineConfig()

    if not cfg.corpus_manifest_path.exists():
        raise FileNotFoundError(f"Missing corpus manifest: {cfg.corpus_manifest_path}")
    if not cfg.segmentation_report_path.exists():
        raise FileNotFoundError(f"Missing segmentation report: {cfg.segmentation_report_path}")

    corpus_manifest = json.loads(cfg.corpus_manifest_path.read_text(encoding="utf-8"))
    segmentation_report = json.loads(cfg.segmentation_report_path.read_text(encoding="utf-8"))

    if clean_dataset:
        _clean_dataset_buckets(cfg.dataset_root)

    factory = DatasetFactory(root_dir=cfg.dataset_root)
    factory.ensure_layout()

    # 1. Compile PhoneticIR for all 22 Navarro words + unseen Tupi Antigo words
    gt_registry = TupiGroundTruthRegistry()
    compiler = TupiPhoneticCompiler()

    navarro_keys = {normalize_lookup_key(e.grafia) for e in NAVARRO_22_CORPUS}
    ir_by_word_key: dict[str, PhoneticIR] = {}
    phonemes_by_word_key: dict[str, list[str]] = {}

    for entry in NAVARRO_22_CORPUS:
        rec = gt_registry.analyze_word(entry.grafia)
        ir = compiler.compile(rec)
        key = normalize_lookup_key(entry.grafia)
        ir_by_word_key[key] = ir
        phonemes_by_word_key[key] = list(rec.fonemas)

    unseen_irs: list[tuple[str, PhoneticIR, list[str]]] = []
    for word in cfg.unseen_words:
        rec = gt_registry.analyze_word(word)
        ir = compiler.compile(rec)
        key = normalize_lookup_key(word)
        ir_by_word_key[key] = ir
        phonemes_by_word_key[key] = list(rec.fonemas)
        unseen_irs.append((word, ir, list(rec.fonemas)))

    # 2. Initialize QualityGate and Blind Auditor
    quality_gate = PhoneticQualityGate(navarro_words=navarro_keys)
    blind_auditor = IndependentAuditorV2(navarro_words=navarro_keys)

    speaker_name = str(corpus_manifest.get("speaker") or "Prof. Eduardo de Almeida Navarro")
    corpus_entries = corpus_manifest.get("entries", [])
    corpus_status_counts = Counter(
        str(e.get("processing_status") or "unknown") for e in corpus_entries
    )

    segments: list[dict[str, Any]] = segmentation_report.get("segments", [])
    segment_review_breakdown: Counter[str] = Counter()

    # Track approved reference WAVs per word for Strategy B/C verification
    word_reference_paths: dict[str, Path] = {}
    word_reference_rec_ids: dict[str, str] = {}
    approved_real_records: list[tuple[DatasetSampleMetadata, dict[str, Any]]] = []

    acoustic_f0_means: list[float] = []
    acoustic_f2_means: list[float] = []
    acoustic_nasality_indices: list[float] = []
    glottal_detected_count = 0

    quality_scores: list[float] = []
    acoustic_gate_passes = 0
    phonetic_gate_passes = 0
    gate_evaluated_total = 0

    with tempfile.TemporaryDirectory(prefix="tupilingo_factory_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)

        # 3. Process segmented realizations: acoustic extraction + Strategy A + separation of pending/priority_manual_review
        for seg in segments:
            seg_id = str(seg["segment_id"])
            rec_id = str(seg["recording_id"])
            word = str(seg["word"])
            ipa = str(seg["ipa"])
            seg_review_status = str(seg.get("review_status") or "pending")
            segment_review_breakdown[seg_review_status] += 1

            word_key = normalize_lookup_key(word)
            ir = ir_by_word_key.get(word_key)
            phonemes = phonemes_by_word_key.get(word_key, [])
            seg_wav = Path(seg["segment_wav_path"])

            # Extract acoustic features on every segmented realization
            feat_bundle = extract_acoustic_features(
                seg_wav,
                syllable_count=len(ir.syllables) if ir else None,
                phoneme_count=len(phonemes) if phonemes else None,
                expected_glottal=("ʔ" in phonemes or "ʔ" in ipa),
            )
            if feat_bundle.prosody.f0_median_hz > 0:
                acoustic_f0_means.append(feat_bundle.prosody.f0_median_hz)
            if feat_bundle.formants.median_f2_hz > 0:
                acoustic_f2_means.append(feat_bundle.formants.median_f2_hz)
            acoustic_nasality_indices.append(feat_bundle.cues.nasality.nasalization_index)
            if feat_bundle.cues.glottal_stop.detected:
                glottal_detected_count += 1

            # Keep pending / priority_manual_review segments strictly separated without forcing approval!
            if seg_review_status in ("pending", "priority_manual_review", "rejected"):
                mapped_status = "rejected" if seg_review_status == "rejected" else "pending_review"
                meta = DatasetSampleMetadata(
                    sample_id=seg_id,
                    source_type="real",
                    source_recording_id=rec_id,
                    parent_sample_id=rec_id,
                    word=word,
                    ipa=ipa,
                    phonemes=phonemes,
                    speaker_id=speaker_name,
                    generation_method="corpus_segmentation_unapproved_passthrough",
                    generation_parameters={
                        "segmentation_confidence": seg.get("segmentation_confidence"),
                        "priority_review": seg.get("priority_review", False),
                        "start_time": seg.get("start_time"),
                        "end_time": seg.get("end_time"),
                    },
                    segmentation_status=seg_review_status,
                    phonetic_quality_status=mapped_status,
                    quality_score=None,
                    review_status=mapped_status,
                    corpus_version=cfg.corpus_version,
                )
                factory.ingest_sample(meta, audio_source_path=seg_wav, copy_audio=True)
                continue

            # Strategy A on approved / auto_approved segments
            stage_wav = tmp_dir / f"{seg_id}_a.wav"
            art_a, _ = process_reference_segment(
                audio_input=seg_wav,
                sample_id=f"{seg_id}_ref",
                source_recording_id=rec_id,
                word=word,
                ipa=ipa,
                output_path=stage_wav,
            )

            gate_dec = quality_gate.evaluate(
                audio=stage_wav,
                word=word,
                ipa=ipa,
                expected_phonemes=phonemes,
                reference_audio=None,
                reference_recording_id=rec_id,
                in_navarro_corpus=True,
            )
            blind_rep = blind_auditor.audit_blind(
                audio=stage_wav,
                blind_metadata={
                    "sample_id": art_a.sample_id,
                    "word": word,
                    "ipa": ipa,
                    "phonemes": phonemes,
                    "source_recording_id": rec_id,
                },
                expected_phonemes=phonemes,
                reference_audio=None,
            )
            final_status = reconcile_gate_and_audit(gate_dec, blind_rep)

            gate_evaluated_total += 1
            quality_scores.append(gate_dec.quality_score)
            if gate_dec.acoustic_result.passed:
                acoustic_gate_passes += 1
            if gate_dec.phonetic_result and gate_dec.phonetic_result.passed:
                phonetic_gate_passes += 1

            meta_a = DatasetSampleMetadata(
                sample_id=art_a.sample_id,
                source_type="real",
                source_recording_id=rec_id,
                parent_sample_id=seg_id,
                word=word,
                ipa=ipa,
                phonemes=phonemes,
                speaker_id=speaker_name,
                generation_method=art_a.generation_method,
                generation_parameters=art_a.generation_parameters,
                sample_rate=art_a.sample_rate,
                duration=art_a.duration_sec,
                segmentation_status=seg_review_status,
                phonetic_quality_status=final_status,
                quality_score=gate_dec.quality_score,
                review_status="auto_approved" if final_status == "approved" else final_status,
                corpus_version=cfg.corpus_version,
            )
            ingested_a = factory.ingest_sample(meta_a, audio_source_path=stage_wav, copy_audio=True)

            if word_key not in word_reference_paths and ingested_a.audio_path:
                word_reference_paths[word_key] = Path(ingested_a.audio_path)
                word_reference_rec_ids[word_key] = rec_id

            if final_status == "approved" or seg_review_status == "auto_approved":
                approved_real_records.append((ingested_a, seg))

        # 4. Strategy B: Conservative pitch-preserving augmentation on approved real segments
        for parent_meta, seg in approved_real_records:
            if not parent_meta.audio_path:
                continue
            parent_wav = Path(parent_meta.audio_path)
            word_key = normalize_lookup_key(parent_meta.word)
            for idx, preset in enumerate(cfg.augmentation_presets, start=1):
                aug_id = f"{parent_meta.sample_id}_aug{idx}"
                aug_wav = tmp_dir / f"{aug_id}.wav"
                art_b, _ = augment_audio(
                    audio_input=parent_wav,
                    sample_id=aug_id,
                    parent_sample_id=parent_meta.sample_id,
                    source_recording_id=parent_meta.source_recording_id or "",
                    params=preset,
                    word=parent_meta.word,
                    ipa=parent_meta.ipa,
                    output_path=aug_wav,
                )
                gate_dec = quality_gate.evaluate(
                    audio=aug_wav,
                    word=parent_meta.word,
                    ipa=parent_meta.ipa,
                    expected_phonemes=parent_meta.phonemes,
                    reference_audio=parent_wav,
                    reference_recording_id=parent_meta.source_recording_id,
                    in_navarro_corpus=True,
                )
                blind_rep = blind_auditor.audit_blind(
                    audio=aug_wav,
                    blind_metadata={
                        "sample_id": aug_id,
                        "word": parent_meta.word,
                        "ipa": parent_meta.ipa,
                        "phonemes": parent_meta.phonemes,
                        "source_recording_id": parent_meta.source_recording_id,
                    },
                    expected_phonemes=parent_meta.phonemes,
                    reference_audio=parent_wav,
                )
                final_status = reconcile_gate_and_audit(gate_dec, blind_rep)

                gate_evaluated_total += 1
                quality_scores.append(gate_dec.quality_score)
                if gate_dec.acoustic_result.passed:
                    acoustic_gate_passes += 1
                if gate_dec.phonetic_result and gate_dec.phonetic_result.passed:
                    phonetic_gate_passes += 1

                meta_b = DatasetSampleMetadata(
                    sample_id=aug_id,
                    source_type="augmented",
                    source_recording_id=parent_meta.source_recording_id,
                    parent_sample_id=parent_meta.sample_id,
                    word=parent_meta.word,
                    ipa=parent_meta.ipa,
                    phonemes=parent_meta.phonemes,
                    speaker_id=parent_meta.speaker_id,
                    generation_method=art_b.generation_method,
                    generation_parameters=art_b.generation_parameters,
                    sample_rate=art_b.sample_rate,
                    duration=art_b.duration_sec,
                    segmentation_status=parent_meta.segmentation_status,
                    phonetic_quality_status=final_status,
                    quality_score=gate_dec.quality_score,
                    review_status="auto_approved" if final_status == "approved" else final_status,
                    corpus_version=cfg.corpus_version,
                )
                factory.ingest_sample(meta_b, audio_source_path=aug_wav, copy_audio=True)

        # 5. Strategy C: Articulatory synthesis on 22 Navarro words + unseen Tupi Antigo words
        synth_targets: list[tuple[str, PhoneticIR, list[str], bool]] = [
            (
                entry.grafia,
                ir_by_word_key[normalize_lookup_key(entry.grafia)],
                phonemes_by_word_key[normalize_lookup_key(entry.grafia)],
                True,
            )
            for entry in NAVARRO_22_CORPUS
        ] + [(w, ir, ph, False) for w, ir, ph in unseen_irs]

        for idx, (word, ir, phonemes, in_corpus) in enumerate(synth_targets, start=1):
            word_key = normalize_lookup_key(word)
            synth_id = f"articulatory_{idx:02d}_{ir.record_id}"
            synth_wav = tmp_dir / f"{synth_id}.wav"
            art_c, _, _ = generate_articulatory_audio(
                ir=ir,
                word=word,
                sample_id=synth_id,
                seed=cfg.seed + idx,
                output_path=synth_wav,
            )

            ref_path = word_reference_paths.get(word_key) if in_corpus else None
            ref_rec_id = word_reference_rec_ids.get(word_key) if in_corpus else None

            gate_dec = quality_gate.evaluate(
                audio=synth_wav,
                word=word,
                ipa=ir.ipa_canonica,
                expected_phonemes=phonemes,
                reference_audio=ref_path,
                reference_recording_id=ref_rec_id,
                in_navarro_corpus=in_corpus,
            )
            blind_rep = blind_auditor.audit_blind(
                audio=synth_wav,
                blind_metadata={
                    "sample_id": synth_id,
                    "word": word,
                    "ipa": ir.ipa_canonica,
                    "phonemes": phonemes,
                    "source_recording_id": ref_rec_id,
                },
                expected_phonemes=phonemes,
                reference_audio=ref_path,
            )
            final_status = reconcile_gate_and_audit(gate_dec, blind_rep)

            gate_evaluated_total += 1
            quality_scores.append(gate_dec.quality_score)
            if gate_dec.acoustic_result.passed:
                acoustic_gate_passes += 1
            if gate_dec.phonetic_result and gate_dec.phonetic_result.passed:
                phonetic_gate_passes += 1

            meta_c = DatasetSampleMetadata(
                sample_id=synth_id,
                source_type="synthetic_articulatory",
                source_recording_id=None,
                parent_sample_id=None,
                word=word,
                ipa=ir.ipa_canonica,
                phonemes=phonemes,
                speaker_id="articulatory_lf_synth_v1",
                generation_method=art_c.generation_method,
                generation_parameters={
                    **art_c.generation_parameters,
                    "in_navarro_corpus": in_corpus,
                    "parameter_provenance": art_c.parameter_provenance,
                },
                sample_rate=art_c.sample_rate,
                duration=art_c.duration_sec,
                segmentation_status=None,
                phonetic_quality_status=final_status,
                quality_score=gate_dec.quality_score,
                review_status="auto_approved" if final_status == "approved" else final_status,
                corpus_version=cfg.corpus_version,
            )
            factory.ingest_sample(meta_c, audio_source_path=synth_wav, copy_audio=True)

    # 6. Persist catalog, leak-free split, validate & export
    catalog_path = factory.write_catalog_jsonl()
    records = factory.records
    split_result = split_grouped_by_recording(records, seed=cfg.seed)
    no_leakage, leakage_errors = verify_no_group_leakage(split_result)
    validation_report = validate_dataset(
        records,
        split_result=split_result,
        require_audio_files=True,
    )
    export_summary = export_all_formats(
        factory.root_dir,
        records,
        split_result,
        verify_wavs=True,
    )

    # Exact category counts matching bucket placement
    category_counts: dict[str, int] = {
        "real": 0,
        "augmented": 0,
        "synthetic_articulatory": 0,
        "synthetic_neural": 0,
        "pending_review": 0,
        "rejected": 0,
    }
    for r in records:
        if r.phonetic_quality_status == "rejected" or r.review_status == "rejected":
            category_counts["rejected"] += 1
        elif r.phonetic_quality_status == "pending_review" or r.review_status == "pending_review":
            category_counts["pending_review"] += 1
        else:
            category_counts[r.source_type] += 1

    # 7. ReproducibleBenchmarkRunner comparing Strategies A, B, C, D
    benchmark_payload: Optional[dict[str, Any]] = None
    if cfg.run_benchmark:
        bench_inputs: list[BenchmarkSampleInput] = []
        for entry in NAVARRO_22_CORPUS:
            key = normalize_lookup_key(entry.grafia)
            if key not in word_reference_paths:
                continue
            bench_inputs.append(
                BenchmarkSampleInput(
                    sample_id=f"bench_{entry.word_id}",
                    word=entry.grafia,
                    ipa=entry.ipa,
                    phonemes=phonemes_by_word_key[key],
                    source_recording_id=word_reference_rec_ids[key],
                    speaker_id=speaker_name,
                    in_navarro_corpus=True,
                )
            )

        def _strat_a(
            item: BenchmarkSampleInput,
            sample_rate: int,
            rng: np.random.Generator,
        ) -> GeneratedArtifact:
            key = normalize_lookup_key(item.word)
            ref_path = word_reference_paths[key]
            wav, sr = load_audio_mono(ref_path)
            return GeneratedArtifact(
                sample_id=item.sample_id,
                strategy="strategy_a_real",
                available=True,
                audio_samples=wav,
                sample_rate=sr,
                reference_samples=None,
                reference_sample_rate=sr,
                generation_method="strategy_a_reference_trim_normalize",
            )

        def _strat_b(
            item: BenchmarkSampleInput,
            sample_rate: int,
            rng: np.random.Generator,
        ) -> GeneratedArtifact:
            key = normalize_lookup_key(item.word)
            ref_path = word_reference_paths[key]
            ref_wav, ref_sr = load_audio_mono(ref_path)
            preset = cfg.augmentation_presets[0]
            art, wav_bytes = augment_audio(
                audio_input=ref_path,
                sample_id=f"{item.sample_id}_b",
                parent_sample_id=item.sample_id,
                source_recording_id=item.source_recording_id or "",
                params=preset,
                word=item.word,
                ipa=item.ipa,
            )
            aug_wav, aug_sr = load_audio_mono(wav_bytes)
            return GeneratedArtifact(
                sample_id=item.sample_id,
                strategy="strategy_b_augmented",
                available=True,
                audio_samples=aug_wav,
                sample_rate=aug_sr,
                reference_samples=ref_wav,
                reference_sample_rate=ref_sr,
                generation_method=art.generation_method,
                generation_parameters=art.generation_parameters,
            )

        def _strat_c(
            item: BenchmarkSampleInput,
            sample_rate: int,
            rng: np.random.Generator,
        ) -> GeneratedArtifact:
            key = normalize_lookup_key(item.word)
            ref_path = word_reference_paths[key]
            ref_wav, ref_sr = load_audio_mono(ref_path)
            ir = ir_by_word_key[key]
            art, wav_bytes, _ = generate_articulatory_audio(
                ir=ir,
                word=item.word,
                sample_id=f"{item.sample_id}_c",
                seed=cfg.seed,
            )
            syn_wav, syn_sr = load_audio_mono(wav_bytes)
            return GeneratedArtifact(
                sample_id=item.sample_id,
                strategy="strategy_c_articulatory",
                available=True,
                audio_samples=syn_wav,
                sample_rate=syn_sr,
                reference_samples=ref_wav,
                reference_sample_rate=ref_sr,
                generation_method=art.generation_method,
                generation_parameters=art.generation_parameters,
            )

        runner = ReproducibleBenchmarkRunner(
            registry=ExperimentRegistry(cfg.experiments_dir),
            quality_gate=quality_gate,
            blind_auditor=blind_auditor,
        )
        exp_record = runner.run(
            config=BenchmarkConfig(
                experiment_id=cfg.experiment_id,
                corpus_version=cfg.corpus_version,
                seed=cfg.seed,
            ),
            samples=bench_inputs,
            handlers={
                "strategy_a_real": _strat_a,
                "strategy_b_augmented": _strat_b,
                "strategy_c_articulatory": _strat_c,
            },
            persist=True,
        )
        benchmark_payload = exp_record.model_dump()

    # 8. Save consolidated factory_report.json
    total_duration_sec = round(sum(r.duration or 0.0 for r in records), 4)
    report: dict[str, Any] = {
        "corpus_version": cfg.corpus_version,
        "corpus_summary": {
            "total_recordings": len(corpus_entries),
            "processing_status_counts": dict(corpus_status_counts),
        },
        "segment_review_breakdown": {
            "total_segments": len(segments),
            "counts": dict(segment_review_breakdown),
        },
        "counts_by_category": {
            **category_counts,
            "total_ingested": len(records),
        },
        "acoustic_feature_summary": {
            "segments_analyzed": len(segments),
            "mean_f0_hz": round(float(np.mean(acoustic_f0_means)), 2) if acoustic_f0_means else 0.0,
            "mean_f2_hz": round(float(np.mean(acoustic_f2_means)), 2) if acoustic_f2_means else 0.0,
            "mean_nasality_index": (
                round(float(np.mean(acoustic_nasality_indices)), 4)
                if acoustic_nasality_indices
                else 0.0
            ),
            "glottal_stop_detected_segments": glottal_detected_count,
        },
        "quality_metrics": {
            "evaluated_samples": gate_evaluated_total,
            "mean_quality_score": (
                round(float(np.mean(quality_scores)), 2) if quality_scores else 0.0
            ),
            "min_quality_score": (
                round(float(np.min(quality_scores)), 2) if quality_scores else 0.0
            ),
            "max_quality_score": (
                round(float(np.max(quality_scores)), 2) if quality_scores else 0.0
            ),
            "acoustic_pass_rate": (
                round(acoustic_gate_passes / float(gate_evaluated_total), 4)
                if gate_evaluated_total
                else 0.0
            ),
            "phonetic_pass_rate": (
                round(phonetic_gate_passes / float(gate_evaluated_total), 4)
                if gate_evaluated_total
                else 0.0
            ),
        },
        "dataset_stats": {
            "dataset_root": str(factory.root_dir),
            "catalog_path": str(catalog_path),
            "total_duration_sec": total_duration_sec,
            "splits": {
                "train": len(split_result.train),
                "val": len(split_result.val),
                "test": len(split_result.test),
            },
            "no_group_leakage": no_leakage,
            "leakage_errors": leakage_errors,
            "validation": validation_report.model_dump(),
            "exports": export_summary,
        },
        "benchmark": benchmark_payload,
    }

    report_path = factory.root_dir / "manifests" / "factory_report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return report


if __name__ == "__main__":
    result = run_factory_pipeline()
    print(json.dumps(result["counts_by_category"], ensure_ascii=False, indent=2))

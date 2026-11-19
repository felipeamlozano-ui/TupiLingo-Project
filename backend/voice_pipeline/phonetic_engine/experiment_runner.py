"""Controlled 10-Batch x 8-Audio (80-Audio) Tupi Antigo Benchmark & Iterative Optimization Loop."""

from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

from voice_pipeline.config import settings
from voice_pipeline.phonetic_engine.acoustic_synthesis import (
    ARCHITECTURES,
    ArchitectureId,
    MultiArchSynthesizer,
)
from voice_pipeline.phonetic_engine.fidelity_score import (
    PhoneticFidelityReport,
    compute_phonetic_fidelity_score,
)
from voice_pipeline.phonetic_engine.linguistic_ground_truth import (
    TupiGroundTruthRegistry,
    TupiLexicalRecord,
)
from voice_pipeline.phonetic_engine.phonetic_compiler import (
    PhoneticIR,
    TupiPhoneticCompiler,
)
from voice_pipeline.phonetic_engine.phonetic_verifier import (
    AcousticMeasurements,
    AcousticPhoneticAnalyzer,
)

DEFAULT_EXPERIMENT_DIR = (
    Path(__file__).resolve().parent.parent / "experiments" / "phonetic_perfection_80"
)
SPEAKERS_ALL = ["spk_f_01", "spk_f_02", "spk_m_01", "spk_m_02"]


class BatchSpec(BaseModel):
    """Specification for one 8-audio experimental batch."""

    batch_index: int
    batch_id: str
    architecture: ArchitectureId
    focus: str
    speakers: list[str]
    selection_filter: str
    is_optimized: bool = False
    glottal_dip_ms: Optional[float] = None
    f2_boost_gain: Optional[float] = None
    nasal_shelf_db: Optional[float] = None


class BatchSummary(BaseModel):
    """Aggregated metrics and diagnostics for one 8-audio batch."""

    batch_index: int
    batch_id: str
    architecture: str
    engine: str
    focus: str
    params: dict[str, Any]
    num_audios: int
    approved_count: int
    critical_failure_count: int
    avg_global_score: float
    avg_identidade_fonemica: float
    avg_qualidade_vocalica: float
    avg_nasalizacao: float
    avg_naturalidade: float
    avg_strict_per: float
    avg_allophone_per: float
    issues: list[str] = Field(default_factory=list)


class OptimizationParams(BaseModel):
    """Calibrated DSP parameters derived from diagnostic pass."""

    winning_architecture: ArchitectureId
    glottal_dip_ms: float = 38.0
    f2_boost_gain: float = 0.38
    nasal_shelf_db: float = 2.8
    diagnostic_reasons: list[str] = Field(default_factory=list)


def build_default_batch_specs() -> list[BatchSpec]:
    """Define the 10-batch x 8-audio = 80-audio controlled experimental plan."""
    return [
        BatchSpec(
            batch_index=1,
            batch_id="batch_01",
            architecture="arch_c_mms_seedvc_whisper",
            focus="Baseline Seed-VC Whisper (spk_f_01/m_01)",
            speakers=["spk_f_01", "spk_m_01"],
            selection_filter="general",
        ),
        BatchSpec(
            batch_index=2,
            batch_id="batch_02",
            architecture="arch_a_mms_direct_ir",
            focus="IR Guarani bridge + speaking_rate=0.84 (spk_m_01)",
            speakers=["spk_m_01"],
            selection_filter="general",
        ),
        BatchSpec(
            batch_index=3,
            batch_id="batch_03",
            architecture="arch_d_hybrid_formant_vits",
            focus="IR + Hybrid Formant/Nasal/Glottal Sculptor (spk_m_01/m_02)",
            speakers=["spk_m_01", "spk_m_02"],
            selection_filter="general",
        ),
        BatchSpec(
            batch_index=4,
            batch_id="batch_04",
            architecture="arch_e_kokoro_pt",
            focus="PT-BR Kokoro control batch (exposes Tupi contrast loss)",
            speakers=["spk_f_01", "spk_m_01"],
            selection_filter="glottal_central",
        ),
        BatchSpec(
            batch_index=5,
            batch_id="batch_05",
            architecture="arch_b_mms_seedvc_xlsr",
            focus="Seed-VC XLS-R / mms_grn_seedvc w/ IR bridge & multi-speaker",
            speakers=SPEAKERS_ALL,
            selection_filter="general",
        ),
        BatchSpec(
            batch_index=6,
            batch_id="batch_06",
            architecture="arch_d_hybrid_formant_vits",
            focus="Complex /ʔ/ & /ɨ/ stress batch (glottal + central vowels)",
            speakers=["spk_f_01", "spk_m_01"],
            selection_filter="glottal_central",
        ),
        BatchSpec(
            batch_index=7,
            batch_id="batch_07",
            architecture="arch_d_hybrid_formant_vits",
            focus="Nasal harmony & prenasalized stops (/ᵐb, ⁿd, ᵑɡ, ɲ, r̃/)",
            speakers=["spk_f_02", "spk_m_02"],
            selection_filter="nasal_prenasal",
        ),
        BatchSpec(
            batch_index=8,
            batch_id="batch_08",
            architecture="arch_a_mms_direct_ir",
            focus="Long Tupi Antigo sentences & hiatuses (oo, aa, ka'a, kuarasy)",
            speakers=["spk_m_01", "spk_f_01"],
            selection_filter="long_hiatus",
        ),
        BatchSpec(
            batch_index=9,
            batch_id="batch_09",
            architecture="arch_d_hybrid_formant_vits",
            focus="Optimized winning architecture (post-diagnostic calibration pass 1)",
            speakers=["spk_f_01", "spk_m_01"],
            selection_filter="glottal_central",
            is_optimized=True,
        ),
        BatchSpec(
            batch_index=10,
            batch_id="batch_10",
            architecture="arch_d_hybrid_formant_vits",
            focus="Optimized winning architecture on final held-out multi-speaker set",
            speakers=SPEAKERS_ALL,
            selection_filter="final_complex",
            is_optimized=True,
        ),
    ]


def _select_batch_records(
    benchmark_pool: list[TupiLexicalRecord],
    selection_filter: str,
    batch_index: int,
    count: int = 8,
) -> list[TupiLexicalRecord]:
    """Select 8 held-out benchmark records matching the batch focus."""
    if not benchmark_pool:
        raise ValueError("Benchmark pool is empty.")

    def has_glottal_or_central(r: TupiLexicalRecord) -> bool:
        return "ʔ" in r.transcricao_ipa or "ɨ" in r.transcricao_ipa

    def has_nasal(r: TupiLexicalRecord) -> bool:
        return bool(r.nasalizacao.get("has_nasal")) or any(
            m in r.transcricao_ipa for m in ("̃", "ᵐb", "ⁿd", "ᵑɡ", "ɲ", "r̃")
        )

    def is_long_or_hiatus(r: TupiLexicalRecord) -> bool:
        g = r.grafia_original.lower()
        return (
            " " in g
            or "'" in g
            or any(h in g for h in ("oo", "aa", "ee", "ii", "uu"))
            or len(r.segmentacao_silabica) >= 3
        )

    if selection_filter == "glottal_central":
        filtered = [r for r in benchmark_pool if has_glottal_or_central(r)]
    elif selection_filter == "nasal_prenasal":
        filtered = [r for r in benchmark_pool if has_nasal(r)]
    elif selection_filter == "long_hiatus":
        filtered = [r for r in benchmark_pool if is_long_or_hiatus(r)]
    elif selection_filter == "final_complex":
        filtered = [
            r
            for r in benchmark_pool
            if (has_glottal_or_central(r) or has_nasal(r)) and len(r.segmentacao_silabica) >= 2
        ]
    else:
        filtered = list(benchmark_pool)

    if len(filtered) < count:
        for item in benchmark_pool:
            if item not in filtered:
                filtered.append(item)
            if len(filtered) >= count:
                break

    offset = ((batch_index - 1) * 3) % len(filtered)
    rotated = filtered[offset:] + filtered[:offset]
    selected: list[TupiLexicalRecord] = []
    for i in range(count):
        selected.append(rotated[i % len(rotated)])
    return selected


def _diagnose_and_optimize(
    batch_summaries: list[BatchSummary],
    records_so_far: list[dict[str, Any]],
) -> OptimizationParams:
    """GERAÇÃO -> MEDIÇÃO -> DIAGNÓSTICO -> OTIMIZAÇÃO: pick winner & tune DSP params."""
    # Exclude control baseline arch_e_kokoro_pt when selecting winning architecture
    candidates = [
        s for s in batch_summaries if s.architecture != "arch_e_kokoro_pt"
    ]
    if not candidates:
        return OptimizationParams(winning_architecture="arch_d_hybrid_formant_vits")

    arch_scores: dict[str, list[float]] = {}
    for s in candidates:
        arch_scores.setdefault(s.architecture, []).append(s.avg_global_score)

    winner_str = max(
        arch_scores.keys(),
        key=lambda k: statistics.mean(arch_scores[k]),
    )
    winner: ArchitectureId = winner_str  # type: ignore[assignment]
    base_cfg = ARCHITECTURES[winner]

    glottal_scores = [
        r["measurements"]["glottal_stop_score"]
        for r in records_so_far
        if r["measurements"].get("glottal_stop_score") is not None
        and r["architecture"] == winner
    ]
    f2_scores = [
        r["measurements"]["central_vowel_f2_score"]
        for r in records_so_far
        if r["measurements"].get("central_vowel_f2_score") is not None
        and r["architecture"] == winner
    ]
    nasal_scores = [
        r["fidelity_report"]["nasalizacao"]
        for r in records_so_far
        if r["architecture"] == winner
    ]

    reasons: list[str] = []
    dip_ms = base_cfg.glottal_dip_ms
    f2_gain = base_cfg.f2_boost_gain
    nasal_db = base_cfg.nasal_shelf_db

    if glottal_scores and statistics.mean(glottal_scores) < 0.78:
        dip_ms = min(43.0, dip_ms + 5.0)
        reasons.append(
            f"Mean glottal_stop_score={statistics.mean(glottal_scores):.3f} < 0.78 -> increased glottal_dip_ms to {dip_ms:.1f}ms"
        )
    if f2_scores and statistics.mean(f2_scores) < 0.78:
        f2_gain = min(0.45, f2_gain + 0.08)
        reasons.append(
            f"Mean central_vowel_f2_score={statistics.mean(f2_scores):.3f} < 0.78 -> increased f2_boost_gain to {f2_gain:.2f}"
        )
    if nasal_scores and statistics.mean(nasal_scores) < 82.0:
        nasal_db = min(3.5, nasal_db + 0.5)
        reasons.append(
            f"Mean nasalizacao={statistics.mean(nasal_scores):.1f} < 82.0 -> increased nasal_shelf_db to {nasal_db:.1f}dB"
        )
    if not reasons:
        dip_ms = min(42.0, dip_ms + 2.0)
        f2_gain = min(0.42, f2_gain + 0.03)
        reasons.append(
            f"Winner {winner} already strong; fine-tuned glottal_dip_ms={dip_ms:.1f}ms, f2_boost_gain={f2_gain:.2f}."
        )

    return OptimizationParams(
        winning_architecture=winner,
        glottal_dip_ms=dip_ms,
        f2_boost_gain=f2_gain,
        nasal_shelf_db=nasal_db,
        diagnostic_reasons=reasons,
    )


class ControlledExperimentRunner:
    """Runs the 10-Batch x 8-Audio (80-Audio) benchmark and persists full audit artifacts."""

    def __init__(
        self,
        *,
        mode: Optional[str] = None,
        output_dir: Optional[Path] = None,
        colab_url: Optional[str] = None,
        colab_token: Optional[str] = None,
    ) -> None:
        self.mode = mode or settings.execution_mode
        self.output_dir = Path(output_dir) if output_dir else DEFAULT_EXPERIMENT_DIR
        self.registry = TupiGroundTruthRegistry()
        self.compiler = TupiPhoneticCompiler()
        self.synthesizer = MultiArchSynthesizer(
            mode=self.mode,
            colab_url=colab_url,
            colab_token=colab_token,
        )
        self.analyzer = AcousticPhoneticAnalyzer(mode=self.mode)

    def _ir_summary(self, ir: PhoneticIR) -> dict[str, Any]:
        return {
            "record_id": ir.record_id,
            "grafia_original": ir.grafia_original,
            "ipa_canonica": ir.ipa_canonica,
            "guarani_bridge_sequence": ir.guarani_bridge_sequence,
            "espeak_ipa_sequence": ir.espeak_ipa_sequence,
            "num_segments": len(ir.segments),
            "diacritics_preserved": ir.diacritics_preserved,
            "ambiguous_segments": list(ir.ambiguous_segments),
        }

    def run(self) -> dict[str, Any]:
        """Execute all 10 batches (80 audios), run iterative optimization, and export JSON/FLAC."""
        t_start = time.perf_counter()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        batches_root = self.output_dir / "batches"
        batches_root.mkdir(parents=True, exist_ok=True)

        benchmark_pool = self.registry.get_benchmark_set(n=48)
        batch_specs = build_default_batch_specs()

        all_audit_records: list[dict[str, Any]] = []
        batch_summaries: list[BatchSummary] = []
        opt_params: Optional[OptimizationParams] = None

        for spec in batch_specs:
            if spec.is_optimized and opt_params is None:
                opt_params = _diagnose_and_optimize(batch_summaries, all_audit_records)

            if spec.is_optimized and opt_params is not None:
                arch_id = opt_params.winning_architecture
                dip_ms = opt_params.glottal_dip_ms
                f2_gain = opt_params.f2_boost_gain
                nasal_db = opt_params.nasal_shelf_db
            else:
                arch_id = spec.architecture
                arch_cfg = ARCHITECTURES[arch_id]
                dip_ms = spec.glottal_dip_ms if spec.glottal_dip_ms is not None else arch_cfg.glottal_dip_ms
                f2_gain = spec.f2_boost_gain if spec.f2_boost_gain is not None else arch_cfg.f2_boost_gain
                nasal_db = spec.nasal_shelf_db if spec.nasal_shelf_db is not None else arch_cfg.nasal_shelf_db

            arch_cfg = ARCHITECTURES[arch_id]
            batch_dir = batches_root / spec.batch_id
            batch_dir.mkdir(parents=True, exist_ok=True)

            selected_records = _select_batch_records(
                benchmark_pool, spec.selection_filter, spec.batch_index, count=8
            )

            batch_reports: list[PhoneticFidelityReport] = []
            batch_measurements: list[AcousticMeasurements] = []
            batch_issues: list[str] = []

            for item_idx, lex_rec in enumerate(selected_records, start=1):
                speaker_id = spec.speakers[(item_idx - 1) % len(spec.speakers)]
                utt_id = f"{spec.batch_id}_{item_idx:02d}_{lex_rec.id}"
                ir = self.compiler.compile(lex_rec)

                synth_res = self.synthesizer.synthesize(
                    ir,
                    architecture=arch_id,
                    speaker_id=speaker_id,
                    utterance_id=utt_id,
                    glottal_dip_ms=dip_ms,
                    f2_boost_gain=f2_gain,
                    nasal_shelf_db=nasal_db,
                )

                flac_path = batch_dir / f"{item_idx:02d}_{lex_rec.id}_{speaker_id}.flac"
                flac_path.write_bytes(synth_res.audio_bytes)

                meas = self.analyzer.analyze(
                    synth_res.audio_bytes,
                    ir,
                    mode=self.mode,
                    recognized_ipa=synth_res.recognized_ipa or None,
                    bunker_metrics=synth_res.bunker_metrics or None,
                )
                fidelity = compute_phonetic_fidelity_score(meas, ir)

                batch_reports.append(fidelity)
                batch_measurements.append(meas)
                for cf in fidelity.critical_failures:
                    if cf not in batch_issues:
                        batch_issues.append(cf)

                audit_a = {
                    "source": "phonetic_verifier + bunker",
                    "recognized_ipa": meas.recognized_ipa,
                    "strict_per": meas.strict_per,
                    "allophone_per": meas.allophone_per,
                    "fallback_used": synth_res.fallback_used,
                    "fallback_reason": synth_res.fallback_reason,
                }

                all_audit_records.append(
                    {
                        "utterance_id": utt_id,
                        "batch_index": spec.batch_index,
                        "batch_id": spec.batch_id,
                        "architecture": arch_id,
                        "speaker_id": speaker_id,
                        "audio_path": str(flac_path),
                        "is_optimized": spec.is_optimized,
                        "lexicon_record": lex_rec.model_dump(),
                        "ir_summary": self._ir_summary(ir),
                        "measurements": meas.model_dump(),
                        "audit_a": audit_a,
                        "fidelity_report": fidelity.model_dump(),
                    }
                )

            summary = BatchSummary(
                batch_index=spec.batch_index,
                batch_id=spec.batch_id,
                architecture=arch_id,
                engine=arch_cfg.engine,
                focus=spec.focus,
                params={
                    "speaking_rate": arch_cfg.speaking_rate,
                    "glottal_dip_ms": dip_ms,
                    "f2_boost_gain": f2_gain,
                    "nasal_shelf_db": nasal_db,
                    "is_optimized": spec.is_optimized,
                    "speakers": spec.speakers,
                },
                num_audios=len(batch_reports),
                approved_count=sum(1 for r in batch_reports if r.approved),
                critical_failure_count=sum(len(r.critical_failures) for r in batch_reports),
                avg_global_score=round(statistics.mean(r.global_score for r in batch_reports), 2),
                avg_identidade_fonemica=round(
                    statistics.mean(r.identidade_fonemica for r in batch_reports), 2
                ),
                avg_qualidade_vocalica=round(
                    statistics.mean(r.qualidade_vocalica for r in batch_reports), 2
                ),
                avg_nasalizacao=round(statistics.mean(r.nasalizacao for r in batch_reports), 2),
                avg_naturalidade=round(statistics.mean(r.naturalidade for r in batch_reports), 2),
                avg_strict_per=round(statistics.mean(m.strict_per for m in batch_measurements), 4),
                avg_allophone_per=round(
                    statistics.mean(m.allophone_per for m in batch_measurements), 4
                ),
                issues=batch_issues,
            )
            batch_summaries.append(summary)

        # Build architecture comparison (arch_a..arch_e + Before vs After Optimization)
        arch_comparison: dict[str, Any] = {"by_architecture": {}, "before_vs_after": {}}
        for arch_key in ARCHITECTURES:
            subset = [r for r in all_audit_records if r["architecture"] == arch_key]
            if not subset:
                continue
            arch_comparison["by_architecture"][arch_key] = {
                "count": len(subset),
                "avg_global_score": round(
                    statistics.mean(r["fidelity_report"]["global_score"] for r in subset), 2
                ),
                "approved_rate": round(
                    sum(1 for r in subset if r["fidelity_report"]["approved"]) / len(subset), 4
                ),
                "avg_strict_per": round(
                    statistics.mean(r["measurements"]["strict_per"] for r in subset), 4
                ),
                "avg_allophone_per": round(
                    statistics.mean(r["measurements"]["allophone_per"] for r in subset), 4
                ),
                "critical_failures_total": sum(
                    len(r["fidelity_report"]["critical_failures"]) for r in subset
                ),
            }

        pre_opt = [r for r in all_audit_records if not r["is_optimized"] and r["architecture"] != "arch_e_kokoro_pt"]
        post_opt = [r for r in all_audit_records if r["is_optimized"]]
        arch_comparison["before_vs_after"] = {
            "optimization_params": opt_params.model_dump() if opt_params else {},
            "before_avg_global_score": round(
                statistics.mean(r["fidelity_report"]["global_score"] for r in pre_opt), 2
            )
            if pre_opt
            else 0.0,
            "after_avg_global_score": round(
                statistics.mean(r["fidelity_report"]["global_score"] for r in post_opt), 2
            )
            if post_opt
            else 0.0,
            "before_approved_rate": round(
                sum(1 for r in pre_opt if r["fidelity_report"]["approved"]) / len(pre_opt), 4
            )
            if pre_opt
            else 0.0,
            "after_approved_rate": round(
                sum(1 for r in post_opt if r["fidelity_report"]["approved"]) / len(post_opt), 4
            )
            if post_opt
            else 0.0,
        }

        (self.output_dir / "batch_summaries.json").write_text(
            json.dumps([s.model_dump() for s in batch_summaries], indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        (self.output_dir / "audit_records_80.json").write_text(
            json.dumps(all_audit_records, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        (self.output_dir / "architecture_comparison.json").write_text(
            json.dumps(arch_comparison, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

        return {
            "status": "completed",
            "mode": self.mode,
            "total_audios": len(all_audit_records),
            "total_batches": len(batch_summaries),
            "output_dir": str(self.output_dir),
            "elapsed_sec": round(time.perf_counter() - t_start, 2),
            "architecture_comparison": arch_comparison,
        }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the 10-Batch x 8-Audio (80-Audio) Tupi Antigo Controlled Benchmark."
    )
    parser.add_argument(
        "--mode",
        default=settings.execution_mode,
        choices=["REMOTE_GPU", "TEST_MOCK"],
        help="Execution mode (REMOTE_GPU against Colab or TEST_MOCK dry-run).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_EXPERIMENT_DIR,
        help="Directory to write batches/*.flac and JSON audit artifacts.",
    )
    args = parser.parse_args()
    runner = ControlledExperimentRunner(mode=args.mode, output_dir=args.output_dir)
    summary = runner.run()
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

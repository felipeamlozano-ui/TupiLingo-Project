"""Studio v2 audio mastering and spectrogram auditing package (16 kHz mono DSP)."""

from voice_pipeline.audio.audio_mastering import (
    TARGET_LUFS,
    TARGET_SAMPLE_RATE,
    TRUE_PEAK_LIMIT_DBTP,
    build_navarro_ltas_profile,
    load_navarro_ltas_profile,
    master_audio_file,
    master_waveform,
    measure_integrated_lufs,
    measure_true_peak_dbtp,
)
from voice_pipeline.audio.spectrogram_auditor import (
    NAVARRO_REAL_DIR,
    SpectralAuditResult,
    audit_audio_file,
    audit_waveform,
    build_navarro_spectral_profile,
    compare_against_navarro,
    generate_pre_b41k_comparison,
)

__all__ = [
    "NAVARRO_REAL_DIR",
    "SpectralAuditResult",
    "TARGET_LUFS",
    "TARGET_SAMPLE_RATE",
    "TRUE_PEAK_LIMIT_DBTP",
    "audit_audio_file",
    "audit_waveform",
    "build_navarro_ltas_profile",
    "build_navarro_spectral_profile",
    "compare_against_navarro",
    "generate_pre_b41k_comparison",
    "load_navarro_ltas_profile",
    "master_audio_file",
    "master_waveform",
    "measure_integrated_lufs",
    "measure_true_peak_dbtp",
]

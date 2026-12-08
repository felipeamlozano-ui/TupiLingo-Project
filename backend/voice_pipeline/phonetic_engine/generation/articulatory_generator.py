"""Strategy C: Genuine PhoneticIR -> ArticulatoryParameterSequence -> Waveform synthesizer.

Synthesizes any Tupi Antigo PhoneticIR or unseen IPA phoneme sequence using:
- Rosenberg-LF glottal flow derivative source + aspiration noise
- Time-varying cascade formant resonators (F1/F2/F3/F4)
- Nasal pole-zero branch (for ã, ẽ, ĩ, õ, ũ, ɨ̃, m, n, ɲ, ŋ, ᵐb, ⁿd, ᵑɡ)
- Stop closure, release burst, and VOT
- Frication noise shaping (/s/, /ʃ/, /h/, /β/)
- Distinct /ʔ/ glottalization & closure event

Explicitly tags parameter provenance as `measured`, `estimated`, `rule_derived`, or `experimental`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, Optional, Union
import unicodedata

import numpy as np
from pydantic import BaseModel, Field
from scipy.signal import lfilter

from voice_pipeline.control_plane.g2p.phoneme_inventory import (
    ALL_PHONEME_SPECS,
    tokenize_ipa,
)
from voice_pipeline.phonetic_engine.generation.reference_generator import (
    TARGET_SAMPLE_RATE,
    GeneratedAudioArtifact,
    encode_wav_22050_mono_pcm16,
    normalize_audio_safe,
)
from voice_pipeline.phonetic_engine.linguistic_ground_truth import TupiLexicalRecord
from voice_pipeline.phonetic_engine.phonetic_compiler import (
    PhoneticIR,
    TupiPhoneticCompiler,
)

ProvenanceTag = Literal["measured", "estimated", "rule_derived", "experimental"]


class ArticulatoryFrame(BaseModel):
    """Single 5 ms articulatory control frame."""

    time_sec: float
    ipa_symbol: str
    f0_hz: float
    voicing_amp: float
    aspiration_amp: float
    frication_amp: float
    frication_center_hz: float
    frication_bw_hz: float
    f1_hz: float
    f2_hz: float
    f3_hz: float
    f4_hz: float = 3550.0
    bw1_hz: float = 80.0
    bw2_hz: float = 110.0
    bw3_hz: float = 160.0
    bw4_hz: float = 240.0
    nasal_coupling: float = 0.0
    nasal_pole_hz: float = 270.0
    nasal_zero_hz: float = 1050.0
    glottal_closure: float = 0.0
    stop_closure: float = 0.0
    burst_amp: float = 0.0
    burst_center_hz: float = 1800.0


class ArticulatoryParameterSequence(BaseModel):
    """Complete frame-by-frame articulatory trajectory derived from PhoneticIR."""

    record_id: str
    ipa: str
    hop_ms: float = 5.0
    sample_rate: int = TARGET_SAMPLE_RATE
    frames: list[ArticulatoryFrame] = Field(default_factory=list)
    parameter_provenance: dict[str, ProvenanceTag] = Field(default_factory=dict)


# Default acoustic targets for unseen IPA symbols not carrying explicit targets
_DEFAULT_FORMANTS: dict[str, tuple[float, float, float]] = {
    "a": (730.0, 1280.0, 2550.0),
    "ã": (710.0, 1250.0, 2520.0),
    "e": (460.0, 1950.0, 2650.0),
    "ẽ": (450.0, 1900.0, 2620.0),
    "i": (310.0, 2250.0, 2950.0),
    "ĩ": (320.0, 2180.0, 2900.0),
    "o": (480.0, 920.0, 2450.0),
    "õ": (470.0, 900.0, 2420.0),
    "u": (330.0, 820.0, 2350.0),
    "ũ": (340.0, 840.0, 2340.0),
    "ɨ": (345.0, 1540.0, 2550.0),
    "ɨ̃": (355.0, 1500.0, 2520.0),
    "j": (320.0, 2150.0, 2850.0),
    "j̃": (325.0, 2100.0, 2800.0),
    "w": (350.0, 840.0, 2350.0),
    "w̃": (360.0, 860.0, 2340.0),
    "ɨ̯": (350.0, 1560.0, 2550.0),
}


def _burst_center_for_poa(poa: str, ipa: str) -> float:
    p = poa.lower()
    if "bilabial" in p or ipa in ("p", "b", "ᵐb"):
        return 850.0
    if "alveolar" in p or "dental" in p or ipa in ("t", "d", "ⁿd"):
        return 3100.0
    if "velar" in p or ipa in ("k", "ɡ", "g", "kʷ", "ɡʷ", "ᵑɡ"):
        return 1750.0
    return 1900.0


def _frication_for_symbol(ipa: str) -> tuple[float, float, float]:
    """Return (frication_amp, center_hz, bw_hz)."""
    if ipa == "s":
        return (0.42, 5400.0, 1800.0)
    if ipa in ("ʃ", "t͡ʃ"):
        return (0.40, 3300.0, 1400.0)
    if ipa == "h":
        return (0.28, 1600.0, 1200.0)
    if ipa in ("β", "v"):
        return (0.14, 1100.0, 800.0)
    return (0.0, 3000.0, 1000.0)


def _ir_from_unseen_ipa(ipa: str, word: str = "", record_id: str = "unseen_ipa") -> PhoneticIR:
    """Compile an arbitrary/unseen IPA string into a PhoneticIR for synthesis."""
    clean_ipa = unicodedata.normalize("NFC", ipa.strip())
    # Split syllables on '.' if present, otherwise treat as single syllable
    raw_syllables = [s for s in clean_ipa.strip("/").split(".") if s] or [clean_ipa]
    segments_data: list[dict[str, Any]] = []
    stressed_idx = max(0, len(raw_syllables) - 1)

    for syl_i, syl_text in enumerate(raw_syllables):
        is_stressed = "ˈ" in syl_text or (syl_i == stressed_idx and "ˈ" not in clean_ipa)
        tokens = tokenize_ipa(syl_text)
        for tok in tokens:
            spec = ALL_PHONEME_SPECS.get(tok)
            cat = spec.category if spec else ("vowel" if tok in _DEFAULT_FORMANTS else "plosive")
            f1, f2, f3 = _DEFAULT_FORMANTS.get(tok, (500.0, 1450.0, 2500.0))
            if spec is not None and spec.f1_hz > 0:
                f1, f2, f3 = spec.f1_hz, spec.f2_hz, spec.f3_hz
            voiced = spec.voiced if spec else (tok not in {"p", "t", "k", "kʷ", "s", "ʃ", "h", "ʔ"})
            nasal = spec.nasal if spec else (tok in {"m", "n", "ɲ", "ŋ", "ã", "ẽ", "ĩ", "õ", "ũ", "ɨ̃", "ᵐb", "ⁿd", "ᵑɡ"})
            dur = 95.0 if "vowel" in cat else (38.0 if tok == "ʔ" else (55.0 if cat == "tap" else 75.0))
            if is_stressed and "vowel" in cat:
                dur *= 1.2
            segments_data.append(
                {
                    "ipa_symbol": tok,
                    "phoneme_class": cat,
                    "poa": spec.articulation.split()[1] if spec and len(spec.articulation.split()) > 1 else "central",
                    "moa": cat,
                    "voiced": voiced,
                    "nasal": nasal,
                    "is_tupi_exclusive": tok in {"ɨ", "ɨ̃", "ʔ", "β", "ᵐb", "ⁿd", "ᵑɡ", "kʷ", "ɡʷ"},
                    "target_f1_hz": f1,
                    "target_f2_hz": f2,
                    "target_f3_hz": f3,
                    "target_duration_ms": dur,
                    "target_vot_ms": 22.0 if (cat == "plosive" and not voiced) else 0.0,
                    "glottal_closure_ms": 36.0 if tok == "ʔ" else 0.0,
                    "nasal_murmur_ms": 40.0 if nasal else 0.0,
                    "syllable_index": syl_i,
                    "is_stressed": is_stressed,
                    "guarani_bridge_token": tok,
                    "espeak_ipa_token": tok,
                }
            )

    from voice_pipeline.phonetic_engine.phonetic_compiler import IRProsodyContour, IRSegment

    ir_segs = [IRSegment(**d) for d in segments_data]
    total_ms = sum(s.target_duration_ms for s in ir_segs)
    f0_contour = [142.0 if i == stressed_idx else 124.0 for i in range(len(raw_syllables))]
    prosody = IRProsodyContour(
        stress_pattern="oxytone" if stressed_idx == len(raw_syllables) - 1 else "paroxytone",
        stressed_syllable_index=stressed_idx,
        syllable_count=len(raw_syllables),
        f0_contour_hz=f0_contour,
        duration_scale_per_syllable=[1.2 if i == stressed_idx else 1.0 for i in range(len(raw_syllables))],
        total_duration_ms=total_ms,
    )
    return PhoneticIR(
        record_id=record_id,
        grafia_original=word or clean_ipa,
        ipa_canonica=clean_ipa,
        segments=ir_segs,
        prosody=prosody,
        guarani_bridge_sequence=clean_ipa,
        espeak_ipa_sequence=clean_ipa,
        diacritics_preserved=True,
    )


def ir_to_articulatory_sequence(
    ir: PhoneticIR,
    base_f0_hz: float = 128.0,
    hop_ms: float = 5.0,
) -> ArticulatoryParameterSequence:
    """Convert a PhoneticIR into a smooth, coarticulated ArticulatoryParameterSequence."""
    frames: list[ArticulatoryFrame] = []
    f0_by_syl = ir.prosody.f0_contour_hz or [base_f0_hz]
    cur_t = 0.0

    # Lead-in silence (25 ms)
    lead_frames = max(2, int(round(25.0 / hop_ms)))
    first_seg = ir.segments[0] if ir.segments else None
    init_f1 = first_seg.target_f1_hz if (first_seg and first_seg.target_f1_hz > 0) else 500.0
    init_f2 = first_seg.target_f2_hz if (first_seg and first_seg.target_f2_hz > 0) else 1450.0
    init_f3 = first_seg.target_f3_hz if (first_seg and first_seg.target_f3_hz > 0) else 2500.0
    for _ in range(lead_frames):
        frames.append(
            ArticulatoryFrame(
                time_sec=round(cur_t, 4),
                ipa_symbol="<sil>",
                f0_hz=base_f0_hz,
                voicing_amp=0.0,
                aspiration_amp=0.0,
                frication_amp=0.0,
                frication_center_hz=3000.0,
                frication_bw_hz=1200.0,
                f1_hz=init_f1,
                f2_hz=init_f2,
                f3_hz=init_f3,
            )
        )
        cur_t += hop_ms / 1000.0

    for seg_idx, seg in enumerate(ir.segments):
        syl_f0 = f0_by_syl[min(seg.syllable_index, len(f0_by_syl) - 1)]
        if seg.is_stressed:
            syl_f0 = max(syl_f0, base_f0_hz * 1.12)
        dur_ms = max(20.0, float(seg.target_duration_ms))
        n_frames = max(3, int(round(dur_ms / hop_ms)))

        # Resolve target formants (borrow from neighboring vowel for consonants)
        f1, f2, f3 = seg.target_f1_hz, seg.target_f2_hz, seg.target_f3_hz
        if f1 <= 0 or f2 <= 0:
            neighbor = None
            for off in (1, -1, 2, -2):
                j = seg_idx + off
                if 0 <= j < len(ir.segments) and ir.segments[j].target_f1_hz > 0:
                    neighbor = ir.segments[j]
                    break
            if neighbor is not None:
                f1, f2, f3 = neighbor.target_f1_hz, neighbor.target_f2_hz, neighbor.target_f3_hz
            else:
                f1, f2, f3 = _DEFAULT_FORMANTS.get(seg.ipa_symbol, (500.0, 1450.0, 2500.0))

        pclass = seg.phoneme_class.lower()
        is_glottal = seg.ipa_symbol == "ʔ" or "glottal_stop" in pclass
        is_plosive = ("plosive" in pclass or "prenasalized" in pclass) and not is_glottal
        is_fricative = "fricative" in pclass
        is_nasal_cons = "nasal_consonant" in pclass
        is_tap = "tap" in pclass or seg.ipa_symbol in ("ɾ", "r̃")

        fric_amp, fric_fc, fric_bw = _frication_for_symbol(seg.ipa_symbol) if is_fricative else (0.0, 3000.0, 1000.0)
        burst_fc = _burst_center_for_poa(seg.poa, seg.ipa_symbol)

        for k in range(n_frames):
            frac = k / max(n_frames - 1, 1)
            # Natural slight declination across utterance
            f0_frame = syl_f0 * (1.0 - 0.04 * (seg_idx / max(len(ir.segments), 1)))

            voicing_amp = 0.0
            asp_amp = 0.0
            f_amp = fric_amp
            nasal_coup = 0.75 if (seg.nasal and not is_nasal_cons) else (0.95 if is_nasal_cons else 0.0)
            glottal_cl = 0.0
            stop_cl = 0.0
            b_amp = 0.0
            bw1 = 145.0 if nasal_coup > 0.3 else 75.0
            bw2 = 120.0

            if is_glottal:
                # Distinct /ʔ/ glottalization + brief closure + creaky recovery
                glottal_cl = 1.0 if 0.15 <= frac <= 0.80 else 0.45
                f0_frame *= 0.72
                voicing_amp = 0.06 if frac < 0.15 or frac > 0.82 else 0.0
                b_amp = 0.18 if 0.80 < frac <= 0.95 else 0.0
            elif is_plosive:
                if frac < 0.62:
                    stop_cl = 1.0
                    voicing_amp = 0.18 if seg.voiced else 0.0
                    if "prenasalized" in pclass:
                        nasal_coup = 0.85
                        voicing_amp = 0.35
                elif frac < 0.78:
                    b_amp = 0.55 if not seg.voiced else 0.25
                    asp_amp = 0.28 if not seg.voiced else 0.05
                    voicing_amp = 0.25 if seg.voiced else 0.0
                else:
                    asp_amp = 0.22 if not seg.voiced else 0.0
                    voicing_amp = 0.45 if seg.voiced else 0.12
            elif is_fricative:
                voicing_amp = 0.45 if seg.voiced else 0.0
                f_amp = fric_amp * (0.4 + 0.6 * np.sin(np.pi * frac))
            elif is_tap:
                # Brief 18 ms alveolar tap dip
                voicing_amp = 0.22 if 0.30 <= frac <= 0.65 else 0.72
            elif is_nasal_cons:
                voicing_amp = 0.68
                nasal_coup = 0.95
            else:
                # Vowel or semivowel
                voicing_amp = 0.88 if seg.is_stressed else 0.76

            frames.append(
                ArticulatoryFrame(
                    time_sec=round(cur_t, 4),
                    ipa_symbol=seg.ipa_symbol,
                    f0_hz=round(float(f0_frame), 2),
                    voicing_amp=round(float(voicing_amp), 3),
                    aspiration_amp=round(float(asp_amp), 3),
                    frication_amp=round(float(f_amp), 3),
                    frication_center_hz=fric_fc,
                    frication_bw_hz=fric_bw,
                    f1_hz=round(float(f1), 1),
                    f2_hz=round(float(f2), 1),
                    f3_hz=round(float(f3), 1),
                    bw1_hz=bw1,
                    bw2_hz=bw2,
                    nasal_coupling=round(float(nasal_coup), 3),
                    glottal_closure=round(float(glottal_cl), 3),
                    stop_closure=round(float(stop_cl), 3),
                    burst_amp=round(float(b_amp), 3),
                    burst_center_hz=burst_fc,
                )
            )
            cur_t += hop_ms / 1000.0

    # Smooth formant trajectories across segment boundaries for natural coarticulation
    if len(frames) >= 5:
        for attr in ("f1_hz", "f2_hz", "f3_hz"):
            vals = np.array([getattr(fr, attr) for fr in frames], dtype=np.float64)
            kernel = np.array([0.15, 0.2, 0.3, 0.2, 0.15], dtype=np.float64)
            padded = np.pad(vals, 2, mode="edge")
            smoothed = np.convolve(padded, kernel, mode="valid")
            for idx, fr in enumerate(frames):
                setattr(fr, attr, round(float(smoothed[idx]), 1))

    # Tail silence (30 ms)
    tail_frames = max(2, int(round(30.0 / hop_ms)))
    last_fr = frames[-1]
    for _ in range(tail_frames):
        frames.append(
            ArticulatoryFrame(
                time_sec=round(cur_t, 4),
                ipa_symbol="<sil>",
                f0_hz=last_fr.f0_hz,
                voicing_amp=0.0,
                aspiration_amp=0.0,
                frication_amp=0.0,
                frication_center_hz=3000.0,
                frication_bw_hz=1200.0,
                f1_hz=last_fr.f1_hz,
                f2_hz=last_fr.f2_hz,
                f3_hz=last_fr.f3_hz,
            )
        )
        cur_t += hop_ms / 1000.0

    return ArticulatoryParameterSequence(
        record_id=ir.record_id,
        ipa=ir.ipa_canonica,
        hop_ms=hop_ms,
        sample_rate=TARGET_SAMPLE_RATE,
        frames=frames,
        parameter_provenance={
            "f0_contour_hz": "rule_derived",
            "formant_targets_hz": "estimated",
            "segment_durations_ms": "rule_derived",
            "nasal_pole_zero": "experimental",
            "glottal_lf_source": "rule_derived",
            "stop_burst_spectra": "estimated",
        },
    )


def _apply_resonator(sig: np.ndarray, freq_hz: float, bw_hz: float, sr: int) -> np.ndarray:
    """Apply a 2nd-order vocal-tract formant resonator with unity resonance gain."""
    w0 = 2.0 * np.pi * np.clip(freq_hz, 80.0, sr * 0.45) / float(sr)
    r = float(np.exp(-np.pi * np.clip(bw_hz, 30.0, 900.0) / float(sr)))
    b0 = 1.0 - r
    a = np.array([1.0, -2.0 * r * np.cos(w0), r * r], dtype=np.float64)
    return lfilter([b0], a, sig)


def _apply_anti_resonator(sig: np.ndarray, freq_hz: float, bw_hz: float, sr: int) -> np.ndarray:
    """Apply a 2nd-order nasal anti-resonance (zero) notch filter."""
    w0 = 2.0 * np.pi * np.clip(freq_hz, 200.0, sr * 0.45) / float(sr)
    r = float(np.exp(-np.pi * np.clip(bw_hz, 80.0, 800.0) / float(sr)))
    b = np.array([1.0, -2.0 * r * np.cos(w0), r * r], dtype=np.float64)
    norm = max(float(np.sum(np.abs(b))), 1.0)
    return lfilter(b / norm, [1.0], sig)


def _bandpass_noise(n_samples: int, center_hz: float, bw_hz: float, sr: int, rng: np.random.Generator) -> np.ndarray:
    """Generate band-pass shaped noise for frication or stop burst."""
    if n_samples <= 0:
        return np.zeros(0, dtype=np.float64)
    white = rng.standard_normal(n_samples)
    return _apply_resonator(white, center_hz, bw_hz, sr)


def synthesize_articulatory_waveform(
    seq: ArticulatoryParameterSequence,
    seed: int = 42,
) -> np.ndarray:
    """Render an ArticulatoryParameterSequence into a 22050 Hz mono float32 waveform."""
    sr = seq.sample_rate
    hop_len = max(16, int(round(sr * seq.hop_ms / 1000.0)))
    total_len = len(seq.frames) * hop_len
    if total_len == 0:
        return np.zeros(0, dtype=np.float32)

    rng = np.random.default_rng(seed)
    out = np.zeros(total_len, dtype=np.float64)

    # Generate continuous Rosenberg-LF glottal derivative excitation
    glottal_src = np.zeros(total_len, dtype=np.float64)
    phase = 0.0
    for i, fr in enumerate(seq.frames):
        s_idx = i * hop_len
        e_idx = s_idx + hop_len
        f0 = max(60.0, fr.f0_hz)
        phase_inc = f0 / float(sr)
        for n in range(s_idx, e_idx):
            phase += phase_inc
            if phase >= 1.0:
                phase -= 1.0
            # Rosenberg-LF derivative: smooth open phase (0..0.55), sharp negative return (0.55..0.62)
            if phase < 0.55:
                val = 0.5 * np.sin(np.pi * (phase / 0.55))
            elif phase < 0.63:
                val = -1.2 * np.sin(np.pi * ((phase - 0.55) / 0.08))
            else:
                val = 0.0
            glottal_src[n] = val * fr.voicing_amp * (1.0 - 0.92 * fr.glottal_closure)

    # Frame-by-frame overlap-add vocal tract + nasal + frication + burst rendering
    win_len = hop_len * 2
    hann = np.hanning(win_len)

    for i, fr in enumerate(seq.frames):
        s_idx = i * hop_len
        e_idx = min(total_len, s_idx + win_len)
        seg_len = e_idx - s_idx
        if seg_len < 8:
            continue

        exc = glottal_src[s_idx:e_idx].copy()
        if fr.aspiration_amp > 0.01:
            exc += rng.standard_normal(seg_len) * (fr.aspiration_amp * 0.25)

        # Oral cascade formants F1 -> F2 -> F3 -> F4
        oral = _apply_resonator(exc, fr.f1_hz, fr.bw1_hz, sr)
        oral = _apply_resonator(oral, fr.f2_hz, fr.bw2_hz, sr)
        oral = _apply_resonator(oral, fr.f3_hz, fr.bw3_hz, sr)
        oral = _apply_resonator(oral, fr.f4_hz, fr.bw4_hz, sr)
        # Compensate 4-stage cascade attenuation so vocalic energy dominates over bursts
        oral *= 150.0

        # Nasal pole-zero branch
        if fr.nasal_coupling > 0.05:
            nasal_branch = _apply_resonator(exc, fr.nasal_pole_hz, 85.0, sr) * 28.0
            oral_notched = _apply_anti_resonator(oral, fr.nasal_zero_hz, 220.0, sr)
            vocal_tract = (1.0 - 0.45 * fr.nasal_coupling) * oral_notched + (0.65 * fr.nasal_coupling) * nasal_branch
        else:
            vocal_tract = oral

        # Frication & stop burst (physically calibrated ~12-18 dB below vocalic peak)
        if fr.frication_amp > 0.01:
            vocal_tract += _bandpass_noise(seg_len, fr.frication_center_hz, fr.frication_bw_hz, sr, rng) * fr.frication_amp * 0.25
        if fr.burst_amp > 0.01:
            burst = _bandpass_noise(seg_len, fr.burst_center_hz, 700.0, sr, rng) * fr.burst_amp * 0.06
            vocal_tract += burst

        # Stop/glottal closure attenuation
        if fr.stop_closure > 0.5:
            vocal_tract *= 0.12 if fr.voicing_amp > 0.05 else 0.02
        if fr.glottal_closure > 0.7:
            vocal_tract *= 0.03

        w = hann[:seg_len]
        out[s_idx:e_idx] += vocal_tract * w

    return np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)


def generate_articulatory_audio(
    ir: Optional[PhoneticIR] = None,
    record: Optional[TupiLexicalRecord] = None,
    ipa: Optional[str] = None,
    word: str = "",
    sample_id: str = "articulatory_sample",
    base_f0_hz: float = 128.0,
    seed: int = 42,
    output_path: Optional[Union[str, Path]] = None,
) -> tuple[GeneratedAudioArtifact, bytes, ArticulatoryParameterSequence]:
    """Strategy C end-to-end: PhoneticIR (or unseen IPA / record) -> WAV + provenance."""
    if ir is None:
        if record is not None:
            ir = TupiPhoneticCompiler().compile(record)
        elif ipa is not None:
            ir = _ir_from_unseen_ipa(ipa, word=word, record_id=sample_id)
        else:
            raise ValueError("Provide at least one of `ir`, `record`, or `ipa`.")

    art_seq = ir_to_articulatory_sequence(ir, base_f0_hz=base_f0_hz)
    raw_wave = synthesize_articulatory_waveform(art_seq, seed=seed)
    normed, _, _, _ = normalize_audio_safe(raw_wave, target_lufs=-18.0, peak_ceiling_dbfs=-1.0)
    wav_bytes, final_samples, peak_dbfs, lufs_approx, clipped = encode_wav_22050_mono_pcm16(
        normed,
        TARGET_SAMPLE_RATE,
        output_path=output_path,
    )

    artifact = GeneratedAudioArtifact(
        sample_id=sample_id,
        source_type="synthetic_articulatory",
        is_independent_recording=False,
        source_recording_id=ir.record_id,
        parent_sample_id=None,
        word=word or ir.grafia_original,
        ipa=ir.ipa_canonica,
        generation_method="strategy_c_articulatory_lf_formant_synth",
        generation_parameters={
            "base_f0_hz": base_f0_hz,
            "hop_ms": art_seq.hop_ms,
            "seed": seed,
            "segment_count": len(ir.segments),
        },
        parameter_provenance=art_seq.parameter_provenance,
        duration_sec=round(len(final_samples) / float(TARGET_SAMPLE_RATE), 4),
        peak_dbfs=peak_dbfs,
        lufs_approx=lufs_approx,
        clipped=clipped,
        output_path=str(output_path) if output_path is not None else None,
        provenance_note="Articulatory LF+formant+nasal+glottal synthesis from PhoneticIR.",
    )
    return (artifact, wav_bytes, art_seq)

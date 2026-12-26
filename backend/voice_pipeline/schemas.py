"""Modelos Pydantic v2 compartilhados entre Control Plane, Data Plane e Bunker."""

from typing import Literal, Optional

from pydantic import BaseModel, Field

TupiVariant = Literal["TUPI_CLASSICO", "TUPI_REVITALIZADO"]
AudioFormat = Literal["flac", "wav"]
EngineChoice = Literal["auto", "kokoro_ipa", "mms_grn_direct", "mms_grn_seedvc", "test_mock"]
FailedGateType = Literal[
    "GATE_1_DSP",
    "GATE_2_PER",
    "GATE_3_MOS",
    "GATE_4_SPEAKER",
    "GATE_5_VAD_EDGES",
]


class UtteranceItem(BaseModel):
    """Unidade linguística Tupi extraída do corpus e pronta para síntese neural v2."""

    id: str
    variant: TupiVariant
    speaker_id: str
    raw_text: str
    ipa_phonemes: str
    guarani_bridge_text: str = ""
    kokoro_ipa_text: str = ""
    prosody_tag: str = "declarativa"
    chapter_id: Optional[str] = None
    rag_id: Optional[str] = None


class Stage1Request(BaseModel):
    """Requisição do Ping 1 enviada ao Data Plane para síntese bruta em 24 kHz."""

    id: str
    variant: TupiVariant
    speaker_id: str
    raw_text: str
    ipa_phonemes: str


class Stage1Response(BaseModel):
    """Resposta do Ping 1 com token efêmero em RAM e WAV PCM 24 kHz em hexadecimal."""

    rtx_cache_token: str
    raw_wav_hex: str


class GeminiPreAuditResult(BaseModel):
    """Resultado da pré-auditoria prosódica/fonética executada no Node 1."""

    approved: bool
    phonetic_score: float
    reason: str


class SecurityMetrics(BaseModel):
    """Métricas objetivas retornadas pelos 5 Gates do Bunker de Segurança."""

    per: float
    utmos: float
    dnsmos: float
    speaker_sim: float
    raw_ctc_per: Optional[float] = None
    glottal_stop_score: Optional[float] = None
    central_vowel_f2_score: Optional[float] = None
    vad_edge_clean: Optional[bool] = None
    lufs: Optional[float] = None


class SynthesizeAndVerifyRequest(BaseModel):
    """Requisição single-pass enviada ao Data Plane RTX 5060 para síntese neural e Bunker 5-Gates."""

    id: str
    variant: TupiVariant
    speaker_id: str
    raw_text: str
    ipa_phonemes: str
    guarani_bridge_text: str = ""
    kokoro_ipa_text: str = ""
    prosody_tag: str = "declarativa"
    engine: EngineChoice = "auto"
    audio_format: AudioFormat = "flac"


class SynthesizeAndVerifyResponse(BaseModel):
    """Resposta single-pass com áudio lossless FLAC/WAV (base64) e auditoria acústica completa."""

    id: str
    status: Literal["APPROVED_ALL_5_GATES", "REJECTED"]
    failed_gate: Optional[FailedGateType] = None
    failure_reason: Optional[str] = None
    engine_used: str = ""
    recognized_ipa: str = ""
    sample_rate: int = 24000
    audio_format: AudioFormat = "flac"
    duration_sec: float = 0.0
    audio_b64: str = ""
    security_metrics: SecurityMetrics


class Stage2Request(BaseModel):
    """Requisição do Ping 2 para restauração 48 kHz, Bunker 5-Gates e encoding Opus."""

    rtx_cache_token: str
    expected_ipa: str
    speaker_id: str
    variant: TupiVariant


class Stage2Response(BaseModel):
    """Resposta do Ping 2 indicando aprovação nos 5 Gates ou rejeição com gate exato."""

    status: Literal["APPROVED_ALL_5_GATES", "REJECTED"]
    failed_gate: Optional[FailedGateType] = None
    compressed_opus_hex: str = ""
    security_metrics: SecurityMetrics


class DiscardCacheRequest(BaseModel):
    """Requisição para descarte imediato de áudio reprovado na pré-auditoria."""

    token: str


class DiscardCacheResponse(BaseModel):
    """Confirmação de limpeza zero-órfão do cache no Data Plane."""

    deleted: bool


class TrainTupiModelRequest(BaseModel):
    """Requisição para fine-tuning do modelo VITS Tupi no Colab/Data Plane."""

    epochs: int = Field(default=3, ge=1, le=50)
    learning_rate: float = Field(default=2e-5, gt=0.0, le=1e-2)
    encoder_lr: float = Field(default=5e-6, gt=0.0, le=1e-2)
    decoder_lr: float = Field(default=2e-5, gt=0.0, le=1e-2)
    batch_size: int = Field(default=2, ge=1, le=16)
    grad_accum_steps: int = Field(default=1, ge=1, le=16)
    max_samples: Optional[int] = Field(default=None, ge=1, le=200000)
    freeze_text_and_duration: bool = False
    shuffle_seed: int = 1337
    real_repeat: int = Field(default=3, ge=1, le=10)
    val_fraction: float = Field(default=0.10, ge=0.0, le=0.5)
    min_val_samples: int = Field(default=0, ge=0)
    max_val_samples: Optional[int] = Field(default=None, ge=1)
    include_tiers: Optional[list[str]] = None
    weight_decay: float = Field(default=0.0, ge=0.0, le=1.0)
    lr_scale: float = Field(default=1.0, gt=0.0, le=10.0)
    master_val_audio: bool = False
    checkpoint_name: str = "tupi_vits_api_v1.pt"
    best_checkpoint_name: Optional[str] = None
    use_fp16: bool = True
    min_samples: int = Field(default=1, ge=1)


class TrainTupiModelResponse(BaseModel):
    """Resultado do ciclo de treinamento VITS Tupi."""

    status: str
    samples_used: int
    epochs_completed: int
    initial_loss: Optional[float] = None
    final_loss: Optional[float] = None
    train_loss: Optional[float] = None
    val_loss: Optional[float] = None
    val_samples: int = 0
    tier_counts: dict[str, int] = Field(default_factory=dict)
    checkpoint_path: Optional[str] = None
    device: str
    elapsed_sec: float
    detail: str = ""
    promoted: Optional[bool] = None
    skipped_by_reason: dict[str, int] = Field(default_factory=dict)


class SampleAnnotation(BaseModel):
    """Anotação de qualidade e elegibilidade para amostra no Colab."""

    utterance_id: str
    quality_tier: Literal["platinum", "gold", "silver", "rejected"]
    phoneme_accuracy_pct: Optional[float] = None
    excluded_from_training: bool = False


class AnnotateSamplesRequest(BaseModel):
    """Lote de anotações de tier/acurácia para atualizar manifest.jsonl."""

    items: list[SampleAnnotation]


class TTSSpeakRequest(BaseModel):
    """Requisição direta de síntese TTS Tupi com compilação G2P integrada."""

    text_tupi: str
    variant: Literal["TUPI_CLASSICO", "TUPI_REVITALIZADO"] = "TUPI_CLASSICO"
    speaker_id: str = "spk_f_01"
    audio_format: Literal["flac", "wav"] = "flac"
    use_trained_checkpoint: bool = True
    engine: Optional[str] = None


class TTSSpeakResponse(BaseModel):
    """Resposta da síntese TTS Tupi com áudio lossless em base64 e metadados fonéticos."""

    text_tupi: str
    variant: str
    ipa_expected: str
    guarani_bridge: str
    speaker_id: str
    engine_used: str
    checkpoint_loaded: bool
    audio_format: str
    sample_rate: int
    duration_sec: float
    audio_b64: str

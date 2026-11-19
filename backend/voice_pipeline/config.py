"""Configuração central do pipeline de voz TupiLingo (Node 1 Control Plane + Node 2 RTX 5060 Data Plane)."""

from pathlib import Path
from typing import Literal, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class VoicePipelineConfig(BaseSettings):
    """Configurações tipadas e validáveis para execução REMOTE_GPU, NEURAL_LOCAL e TEST_MOCK."""

    model_config = SettingsConfigDict(extra="ignore", populate_by_name=True)

    execution_mode: Literal["REMOTE_GPU", "NEURAL_LOCAL", "TEST_MOCK", "LAB_SYNTH", "REAL"] = Field(
        default="REMOTE_GPU",
        validation_alias="VOICE_PIPELINE_MODE",
    )
    synthesis_engine: Literal["auto", "kokoro_ipa", "mms_grn_direct", "mms_grn_seedvc"] = Field(
        default="auto",
        validation_alias="VOICE_PIPELINE_ENGINE",
    )
    colab_bridge_url: str = Field(
        default="https://strengthening-alive-include-measuring.trycloudflare.com",
        validation_alias="TUPILINGO_COLAB_URL",
    )
    colab_auth_token: str = Field(
        default="2_kQ1c2zpoVp0TniiRqU4lwaMsfXdN_2",
        validation_alias="TUPILINGO_COLAB_TOKEN",
    )
    rtx_data_plane_url: str = Field(
        default="https://strengthening-alive-include-measuring.trycloudflare.com",
        validation_alias="VOICE_PIPELINE_REMOTE_URL",
    )
    node2_tailscale_ip: str = "100.79.69.39"
    node2_ssh_user: str = "Felipe"
    local_tunnel_port: int = 8000
    remote_tunnel_port: int = 8000

    audio_output_format: Literal["flac", "wav"] = "flac"
    target_sample_rate: int = 24000
    target_lufs: float = -18.0
    studio_pad_ms: int = 120
    sample_rate_raw: int = 24000
    sample_rate_opus: int = 48000
    opus_bitrate: str = "96k"

    gemini_api_key: Optional[str] = Field(default=None, validation_alias="GEMINI_API_KEY")
    reference_speakers_dir: Path = Path(__file__).resolve().parent / "reference_speakers"

    bunker_max_peak: float = 0.99
    bunker_max_dc_offset: float = 0.01
    bunker_min_rms: float = 0.008
    bunker_min_phonemes_per_sec: float = 3.0
    bunker_max_phonemes_per_sec: float = 24.0
    bunker_max_weighted_per: float = 0.30
    bunker_tupi_exclusive_weight: float = 3.0
    bunker_min_utmos: float = 3.10
    bunker_min_dnsmos: float = 3.00
    bunker_min_speaker_sim: float = 0.42
    bunker_vad_edge_ms: int = 100

    model_mms_guarani: str = "facebook/mms-tts-grn"
    model_kokoro_repo: str = "hexgrad/Kokoro-82M"
    model_xlsr_ipa: str = "facebook/wav2vec2-xlsr-53-espeak-cv-ft"
    model_ecapa_speaker: str = "speechbrain/spkrec-ecapa-voxceleb"
    model_dnsmos_repo: str = "anchor-flux/dnsmos-onnx"

    circuit_breaker_failure_threshold: float = 0.20
    circuit_breaker_min_batch_size: int = 5

    vram_total_mb: float = 15360.0
    vram_safety_floor_mb: float = 1500.0
    temp_throttle_celsius: float = 82.0

    cache_dir: Path = Path(__file__).resolve().parent / ".rtx_ram_cache"
    output_dir: Path = Path(__file__).resolve().parent / "output_shards"
    sqlite_wal_path: Path = Path(__file__).resolve().parent / "voice_checkpoint.db"
    vector_store_path: Path = Path(__file__).resolve().parent.parent / "vector_store.db"
    navarro_json_path: Path = (
        Path(__file__).resolve().parent.parent / "pedagogico" / "filologia" / "candidatos_navarro.json"
    )

    def remote_headers(self) -> dict[str, str]:
        """Return authentication headers for the remote Colab bridge."""
        return {"X-Colab-Token": self.colab_auth_token} if self.colab_auth_token else {}


settings = VoicePipelineConfig()

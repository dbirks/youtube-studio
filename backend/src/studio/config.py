"""Application settings, loaded from STUDIO_* environment variables."""

from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: Development database on the owner's machine; override with STUDIO_DATABASE_URL.
DEFAULT_DATABASE_URL = "postgresql+psycopg://studio:studio@127.0.0.1:55440/studio_capture"

#: Default upload cap: 5 MiB per chunk (contract default).
DEFAULT_MAX_CHUNK_BYTES = 5 * 1024 * 1024

#: A recording with no activity for this long is reported as interrupted (contract default 30 s).
DEFAULT_INTERRUPTED_AFTER_S = 30


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="STUDIO_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = DEFAULT_DATABASE_URL
    media_dir: Path = Path("out/media")
    #: Directory with the built frontend (STUDIO_FRONTEND_DIR). Unset or empty
    #: serves no pages; a set directory is served by the SPA catch-all route.
    frontend_dir: Path | None = None
    #: Alembic migrations directory used by GET /readyz to know the head
    #: revision (STUDIO_MIGRATIONS_DIR); defaults to ./migrations.
    migrations_dir: Path | None = None
    #: Comma-separated list of allowed Origin headers for mutating requests.
    allowed_origins: str = ""
    max_chunk_bytes: int = DEFAULT_MAX_CHUNK_BYTES
    interrupted_after_s: int = DEFAULT_INTERRUPTED_AFTER_S
    #: Comma-separated process roles (STUDIO_ROLES): api, worker, or all.
    roles: str = "api,worker"
    #: Base URL of the YouTube API used for publishing (STUDIO_YOUTUBE_BASE_URL).
    #: Empty (the default) keeps uploads switched off: approving the publish
    #: fields is refused with a plain sentence instead of contacting anyone.
    youtube_base_url: str = ""
    #: There is no login, so only this machine can connect unless STUDIO_HOST says otherwise.
    host: str = "127.0.0.1"
    port: int = 8000
    sse_heartbeat_s: float = 15.0

    # --- speech / inference (OpenAI-compatible endpoint; never hardcode URLs or keys) ---
    #: Base URL of the OpenAI-compatible inference endpoint (STUDIO_INFERENCE_BASE_URL).
    inference_base_url: str | None = None
    #: API key for that endpoint. Read from LLMC_API_KEY (or STUDIO_INFERENCE_API_KEY);
    #: kept as SecretStr so it never appears in reprs or logs.
    inference_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("LLMC_API_KEY", "STUDIO_INFERENCE_API_KEY"),
    )
    inference_timeout_s: float = 300.0
    inference_connect_timeout_s: float = 10.0
    inference_max_retries: int = 3
    #: Defaults for narration synthesis; exact voice choice pending auditions.
    tts_model: str = "kokoro-82m"
    tts_voice: str = "af_heart"
    tts_sample_rate: int = 24000
    #: Silence inserted between synthesized segments (seconds).
    tts_pause_s: float = 0.3
    #: ASR used for accurate voice-note text; word times come from the word model.
    asr_model: str = "qwen3-asr-1-7b"
    asr_word_model: str = "nemotron-3-5-asr-0-6b"

    @field_validator("frontend_dir", mode="before")
    @classmethod
    def _empty_frontend_dir_is_unset(cls, value: object) -> object:
        # STUDIO_FRONTEND_DIR="" means "no pages", not the current directory.
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def allowed_origin_set(self) -> frozenset[str]:
        return frozenset(
            origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()
        )

    @property
    def role_set(self) -> frozenset[str]:
        tokens = {role.strip().lower() for role in self.roles.split(",") if role.strip()}
        if "all" in tokens:
            return frozenset({"api", "worker"})
        return frozenset(tokens)


# Ensure core ORM tables register on Base.metadata whenever Settings is imported (e.g. Alembic).
import studio.core.models as _core_models  # noqa: E402, F401

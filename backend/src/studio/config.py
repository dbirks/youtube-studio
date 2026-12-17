"""Application settings, loaded from STUDIO_* environment variables."""

from pathlib import Path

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
    #: Comma-separated list of allowed Origin headers for mutating requests.
    allowed_origins: str = ""
    max_chunk_bytes: int = DEFAULT_MAX_CHUNK_BYTES
    interrupted_after_s: int = DEFAULT_INTERRUPTED_AFTER_S

    @property
    def allowed_origin_set(self) -> frozenset[str]:
        return frozenset(
            origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()
        )

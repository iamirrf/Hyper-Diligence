from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized env loading keeps deploy/runtime drift visible."""

    openai_api_key: str = ""
    database_url: str = "postgresql://hyper_diligence:hyper_diligence@localhost:5432/hyper_diligence"
    embedding_provider: str = "local"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_dimensions: int = 384
    chat_provider: str = "extractive"
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    aws_region: str = "us-east-1"
    s3_bucket: str = ""
    s3_enabled: bool = True
    # Raw-filing archive backend: "s3" | "azure_blob" | "none". Empty keeps the
    # legacy S3_ENABLED switch working so the EC2 deploy is unaffected.
    storage_provider: str = ""
    azure_storage_account: str = ""
    azure_storage_container: str = "raw-filings"
    edgar_user_agent: str = "Hyper-Diligence research amirhosseinaref@outlook.com"
    # Cloud egress IPs are shared, so the delay is configurable (SEC asks for <= 10 req/s).
    edgar_request_delay_seconds: float = 0.2
    corpus_manifest: str = "app/ingest/corpus_manifest.json"

    @property
    def resolved_storage_provider(self) -> str:
        if self.storage_provider.strip():
            return self.storage_provider.strip().lower()
        return "s3" if self.s3_enabled else "none"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


class MissingConfigurationError(RuntimeError):
    """Raised when a runtime-only secret is required for an action."""


@lru_cache
def get_settings() -> Settings:
    return Settings()


def require_openai_api_key() -> str:
    settings = get_settings()
    if not settings.openai_api_key.strip():
        raise MissingConfigurationError("OPENAI_API_KEY is required for this operation")
    return settings.openai_api_key

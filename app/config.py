"""Settings read from the environment (or .env): database, storage, embedding, model and retrieval choices."""

from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized env loading keeps deploy/runtime drift visible."""

    openai_api_key: str = ""
    database_url: str = "postgresql://hyper_diligence:hyper_diligence@localhost:5432/hyper_diligence"
    embedding_provider: str = "local"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_dimensions: int = 384
    # "extractive" (local, no LLM) | "openai" | "azure_openai". LLM failures fall back to extractive.
    chat_provider: str = "extractive"

    @field_validator("chat_provider")
    @classmethod
    def _validate_chat_provider(cls, value: str) -> str:
        resolved = value.strip().lower()
        allowed = ("extractive", "openai", "azure_openai")
        if resolved not in allowed:
            raise ValueError(
                f"Unknown chat_provider {value!r}. "
                f"Allowed values: {', '.join(allowed)}."
            )
        return resolved
    chat_model: str = "gpt-4o-mini"
    azure_openai_endpoint: str = ""
    azure_openai_deployment: str = "chat"
    azure_openai_api_version: str = "2024-10-21"
    max_output_tokens: int = 700
    # Default retrieval for the agent and /search. Evals (README) show re-ranking adds
    # ~360 ms on CPU without a significant MRR gain on this corpus, so it is opt-in.
    retrieval_mode: str = "hybrid"
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    aws_region: str = "us-east-1"
    s3_bucket: str = ""
    s3_enabled: bool = True
    # Raw-filing archive backend: "s3" | "azure_blob" | "none". Empty keeps the
    # legacy S3_ENABLED switch working so the EC2 deploy is unaffected.
    storage_provider: str = ""

    @field_validator("storage_provider")
    @classmethod
    def _validate_storage_provider(cls, value: str) -> str:
        # The empty string stays valid: it is the documented legacy
        # path that keeps the S3_ENABLED switch working.
        if not value.strip():
            return value
        resolved = value.strip().lower()
        allowed = ("s3", "azure_blob", "none")
        if resolved not in allowed:
            raise ValueError(
                f"Unknown storage_provider {value!r}. "
                f"Allowed values: {', '.join(allowed)}."
            )
        return resolved
    azure_storage_account: str = ""
    azure_storage_container: str = "raw-filings"
    edgar_user_agent: str = "Hyper-Diligence research amirhosseinaref@outlook.com"
    # Cloud egress IPs are shared, so the delay is configurable (SEC asks for <= 10 req/s).
    edgar_request_delay_seconds: float = 0.2
    corpus_manifest: str = "app/ingest/corpus_manifest.json"

    @property
    def resolved_storage_provider(self) -> str:
        if self.storage_provider.strip():
            resolved = self.storage_provider.strip().lower()
            allowed = ("s3", "azure_blob", "none")
            if resolved not in allowed:
                raise ValueError(
                    f"Unknown storage_provider {self.storage_provider!r}. "
                    f"Allowed values: {', '.join(allowed)}."
                )
            return resolved
        return "s3" if self.s3_enabled else "none"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


class MissingConfigurationError(RuntimeError):
    """Raised when a runtime-only secret is required for an action."""


@lru_cache
def get_settings() -> Settings:
    """The one shared Settings instance for the process.

    The cache matters: the environment is read once, so every caller
    sees the same values, and a change on disk only takes effect on a
    restart. Tests that need fresh values must clear this cache.
    """
    return Settings()


def require_openai_api_key() -> str:
    """The configured OpenAI key, or a clear refusal.

    Only the paths that truly call OpenAI should use this. The local
    extractive and embedding paths run fine with no key, and this
    turns a missing key into a named configuration error at the point
    of need instead of a failed API call further down.
    """
    settings = get_settings()
    if not settings.openai_api_key.strip():
        raise MissingConfigurationError("OPENAI_API_KEY is required for this operation")
    return settings.openai_api_key

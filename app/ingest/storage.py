"""Raw-filing archive behind one function, so the cloud backend is a config choice.

The key scheme ``raw/<TICKER>/<FORM>/<accession>.html`` is shared by every
backend; the ``filings.s3_key`` column stores it as a plain label.
"""

import logging
from functools import lru_cache
from typing import Any

from app.config import get_settings

logger = logging.getLogger(__name__)

SUPPORTED_PROVIDERS = ("s3", "azure_blob", "none")


def raw_filing_key(ticker: str, form: str, accession: str) -> str:
    return f"raw/{ticker.upper()}/{form}/{accession}.html"


def put_raw_filing(key: str, content: str) -> str | None:
    """Archive one filing and return its key, or None when archiving is off."""

    provider = get_settings().resolved_storage_provider
    if provider == "none":
        logger.info("raw_archive_disabled", extra={"key": key})
        return None
    if provider == "s3":
        from app.ingest.s3 import put_raw_filing as put_s3

        return put_s3(get_settings().s3_bucket, key, content)
    if provider == "azure_blob":
        return _put_azure_blob(key, content)
    raise ValueError(f"Unknown STORAGE_PROVIDER {provider!r}; expected one of {SUPPORTED_PROVIDERS}")


def check_storage() -> tuple[bool, str]:
    """Cheap reachability probe used by preflight."""

    settings = get_settings()
    provider = settings.resolved_storage_provider
    if provider == "none":
        return True, "disabled (STORAGE_PROVIDER=none)"
    if provider == "azure_blob":
        try:
            container = _azure_container_client()
            exists = container.exists()
            target = f"{settings.azure_storage_account}/{settings.azure_storage_container}"
            return (True, f"container reachable: {target}") if exists else (False, f"container missing: {target}")
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"
    if provider == "s3":
        return True, "s3 checked by the legacy s3 preflight"
    return False, f"unknown provider {provider!r}"


def _put_azure_blob(key: str, content: str) -> str:
    from azure.storage.blob import ContentSettings

    container = _azure_container_client()
    container.upload_blob(
        name=key,
        data=content.encode("utf-8"),
        overwrite=True,
        content_settings=ContentSettings(content_type="text/html; charset=utf-8"),
    )
    logger.info("raw_filing_archived", extra={"backend": "azure_blob", "key": key})
    return key


@lru_cache
def _azure_container_client() -> Any:
    """Managed identity in Azure, `az login` locally: no account keys anywhere."""

    from azure.identity import DefaultAzureCredential
    from azure.storage.blob import BlobServiceClient

    settings = get_settings()
    if not settings.azure_storage_account.strip():
        raise ValueError("AZURE_STORAGE_ACCOUNT is required when STORAGE_PROVIDER=azure_blob")
    service = BlobServiceClient(
        account_url=f"https://{settings.azure_storage_account}.blob.core.windows.net",
        credential=DefaultAzureCredential(),
    )
    return service.get_container_client(settings.azure_storage_container)

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings


@pytest.fixture(autouse=True)
def _fresh_settings(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EDGAR_REQUEST_DELAY_SECONDS", "0")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_storage_provider_falls_back_to_legacy_s3_switch() -> None:
    assert Settings(s3_enabled=True, storage_provider="").resolved_storage_provider == "s3"
    assert Settings(s3_enabled=False, storage_provider="").resolved_storage_provider == "none"
    assert Settings(s3_enabled=True, storage_provider="Azure_Blob").resolved_storage_provider == "azure_blob"


def test_put_raw_filing_none_skips_archive(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ingest.storage import put_raw_filing, raw_filing_key

    monkeypatch.setenv("STORAGE_PROVIDER", "none")
    get_settings.cache_clear()
    key = raw_filing_key("aapl", "10-K", "0000320193-26-000026")

    assert key == "raw/AAPL/10-K/0000320193-26-000026.html"
    assert put_raw_filing(key, "<html></html>") is None


def test_put_raw_filing_azure_uploads_under_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ingest import storage

    uploads: list[tuple[str, bytes]] = []

    class FakeContainer:
        def upload_blob(self, name: str, data: bytes, overwrite: bool, content_settings: object) -> None:
            assert overwrite
            uploads.append((name, data))

    monkeypatch.setenv("STORAGE_PROVIDER", "azure_blob")
    get_settings.cache_clear()
    monkeypatch.setattr(storage, "_azure_container_client", lambda: FakeContainer())

    assert storage.put_raw_filing("raw/MSFT/8-K/x.html", "hello") == "raw/MSFT/8-K/x.html"
    assert uploads == [("raw/MSFT/8-K/x.html", b"hello")]


def test_unknown_storage_provider_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ingest.storage import put_raw_filing

    monkeypatch.setenv("STORAGE_PROVIDER", "gcs")
    get_settings.cache_clear()
    with pytest.raises(ValueError, match="Unknown STORAGE_PROVIDER"):
        put_raw_filing("k", "v")


def test_edgar_get_backs_off_on_throttle_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ingest import edgar

    responses = iter([httpx.Response(429, headers={"Retry-After": "3"}), httpx.Response(503), httpx.Response(200, text="ok")])
    sleeps: list[float] = []
    monkeypatch.setattr(edgar.httpx, "get", lambda *args, **kwargs: next(responses))
    monkeypatch.setattr(edgar.time, "sleep", sleeps.append)

    response = edgar._get("https://data.sec.gov/x")

    assert response.status_code == 200
    # Spacing delays are 0 (env); Retry-After is honoured, then exponential backoff.
    assert [s for s in sleeps if s] == [3.0, 4.0]


def test_edgar_get_gives_up_and_returns_last_block(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ingest import edgar

    monkeypatch.setattr(edgar.httpx, "get", lambda *args, **kwargs: httpx.Response(403))
    monkeypatch.setattr(edgar.time, "sleep", lambda _: None)

    assert edgar._get("https://www.sec.gov/x", max_attempts=3).status_code == 403


def test_livez_does_not_touch_database() -> None:
    from app.main import app

    response = TestClient(app).get("/livez")

    assert response.status_code == 200
    assert response.json() == {"status": "alive"}


def test_corpus_manifest_is_pinned_and_complete() -> None:
    manifest = json.loads(Path("app/ingest/corpus_manifest.json").read_text(encoding="utf-8"))
    filings = manifest["filings"]
    required = {"ticker", "cik", "accession", "form", "filed", "primary_document", "source_url"}

    assert manifest["frozen_on"]
    assert {f["ticker"] for f in filings} == {"AAPL", "MSFT", "NVDA", "JPM", "TSLA"}
    assert len({f["accession"] for f in filings}) == len(filings)
    for filing in filings:
        assert required <= filing.keys()


def test_manifest_plan_respects_ticker_filter() -> None:
    from app.ingest.pipeline import _plan, load_manifest

    manifest = load_manifest(Path("app/ingest/corpus_manifest.json"))
    planned = _plan(["tsla"], manifest)

    assert planned and all(ticker == "TSLA" for ticker, _, _ in planned)
    assert len(_plan([], manifest)) == len(manifest)

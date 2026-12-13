"""SEC EDGAR client: declared User-Agent, backoff on 403/429/5xx honouring Retry-After, and filing lookup by accession."""

import json
import logging
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession_no_dashes}/{primary_doc}"
CACHE_DIR = Path("data")
TICKER_CACHE = CACHE_DIR / "company_tickers.json"
DOCUMENT_CACHE = CACHE_DIR / "edgar_cache"
INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession_no_dashes}/{accession}-index.htm"
MAX_ATTEMPTS = 5
RETRYABLE_STATUS = {403, 429, 500, 502, 503, 504}


@dataclass(frozen=True)
class TargetFiling:
    accession: str
    form: str
    filed: date
    primary_document: str
    source_url: str
    items: str | None = None


def ticker_to_cik(ticker: str) -> int:
    """A local ticker cache avoids repeatedly touching SEC's reference file."""

    records = _load_company_tickers()
    normalized = ticker.upper()
    for record in records:
        if str(record["ticker"]).upper() == normalized:
            return int(record["cik_str"])
    raise ValueError(f"Ticker not found in SEC company_tickers.json: {ticker}")


def list_target_filings(cik: int) -> list[TargetFiling]:
    response = _get_json(SUBMISSIONS_URL.format(cik=cik))
    recent = response.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    accessions = recent.get("accessionNumber", [])
    filing_dates = recent.get("filingDate", [])
    primary_docs = recent.get("primaryDocument", [])
    items = recent.get("items", [])

    filings: list[TargetFiling] = []
    for index, form in enumerate(forms):
        accession = str(accessions[index])
        primary_doc = str(primary_docs[index])
        accession_no_dashes = accession.replace("-", "")
        item_text = _safe_index(items, index)
        filings.append(
            TargetFiling(
                accession=accession,
                form=str(form),
                filed=date.fromisoformat(str(filing_dates[index])),
                primary_document=primary_doc,
                source_url=ARCHIVE_URL.format(
                    cik=cik,
                    accession_no_dashes=accession_no_dashes,
                    primary_doc=primary_doc,
                ),
                items=item_text,
            )
        )

    annuals = [filing for filing in filings if filing.form == "10-K"][:2]
    eight_ks = [filing for filing in filings if filing.form == "8-K"]
    earnings_8ks = [filing for filing in eight_ks if filing.items and "2.02" in filing.items]
    selected_8ks = earnings_8ks[:2] if len(earnings_8ks) >= 2 else eight_ks[:2]
    return annuals + selected_8ks


def fetch_primary_document(cik: int, accession: str, primary_doc: str) -> str:
    return _fetch_archive_file(cik, accession, primary_doc)


def fetch_press_release_exhibits(cik: int, accession: str) -> list[tuple[str, str]]:
    """EX-99.x documents of an 8-K, as (label, html).

    An earnings 8-K's primary document is a one-page cover; the numbers are
    in the press release furnished as Exhibit 99.1, so ingest that too.
    """

    from bs4 import BeautifulSoup

    index_html = _fetch_archive_file(cik, accession, f"{accession}-index.htm", url_template=INDEX_URL)
    soup = BeautifulSoup(index_html, "lxml")
    exhibits: list[tuple[str, str]] = []
    for row in soup.select("table.tableFile tr"):
        cells = row.find_all("td")
        if len(cells) < 4:
            continue
        doc_type = cells[3].get_text(strip=True).upper()
        link = cells[2].find("a")
        if not doc_type.startswith("EX-99") or link is None:
            continue
        name = link.get_text(strip=True).split(" ")[0]
        if not name.lower().endswith((".htm", ".html")):
            continue
        label = "Ex. " + doc_type.removeprefix("EX-")
        exhibits.append((label, _fetch_archive_file(cik, accession, name)))
    return exhibits


def _fetch_archive_file(cik: int, accession: str, name: str, url_template: str = ARCHIVE_URL) -> str:
    """Archive files never change once filed, so a disk cache is always safe."""

    accession_no_dashes = accession.replace("-", "")
    cached = DOCUMENT_CACHE / accession / name
    if cached.exists():
        return cached.read_text(encoding="utf-8")
    url = url_template.format(cik=cik, accession_no_dashes=accession_no_dashes, primary_doc=name, accession=accession)
    response = _get(url)
    if response.status_code != 200:
        raise RuntimeError(f"EDGAR returned {response.status_code} for {url}")
    try:
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_text(response.text, encoding="utf-8")
    except OSError:
        logger.warning("edgar_cache_unwritable", extra={"path": str(cached)})
    return response.text


def check_edgar_reachable() -> tuple[bool, str]:
    """Cloud egress IPs are sometimes blocked by SEC; find out before ingesting."""

    try:
        response = _get(SUBMISSIONS_URL.format(cik=320193), max_attempts=1)
    except httpx.HTTPError as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if response.status_code == 200:
        return True, "data.sec.gov reachable"
    return False, f"data.sec.gov returned {response.status_code}"


def _load_company_tickers() -> list[dict[str, Any]]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    if not TICKER_CACHE.exists():
        response = _get(COMPANY_TICKERS_URL)
        response.raise_for_status()
        TICKER_CACHE.write_text(response.text, encoding="utf-8")
    raw = json.loads(TICKER_CACHE.read_text(encoding="utf-8"))
    return list(raw.values())


def _get_json(url: str) -> dict[str, Any]:
    response = _get(url)
    response.raise_for_status()
    return response.json()


def _get(url: str, max_attempts: int = MAX_ATTEMPTS) -> httpx.Response:
    """Polite GET: fixed spacing, plus backoff because SEC throttles by IP for ~10 minutes."""

    settings = get_settings()
    response: httpx.Response | None = None
    for attempt in range(max_attempts):
        time.sleep(settings.edgar_request_delay_seconds)
        try:
            response = httpx.get(url, headers={"User-Agent": settings.edgar_user_agent}, timeout=30.0, follow_redirects=True)
        except httpx.HTTPError as exc:
            if attempt == max_attempts - 1:
                raise
            logger.warning("edgar_request_failed", extra={"url": url, "attempt": attempt, "error": str(exc)})
            time.sleep(_backoff_seconds(attempt, None))
            continue
        if response.status_code not in RETRYABLE_STATUS or attempt == max_attempts - 1:
            if response.status_code in (403, 429):
                logger.error("edgar_blocked", extra={"url": url, "status_code": response.status_code})
            return response
        wait = _backoff_seconds(attempt, response.headers.get("Retry-After"))
        logger.warning(
            "edgar_retrying",
            extra={"url": url, "status_code": response.status_code, "attempt": attempt, "sleep_seconds": wait},
        )
        time.sleep(wait)
    assert response is not None
    return response


def _backoff_seconds(attempt: int, retry_after: str | None) -> float:
    if retry_after:
        try:
            return min(float(retry_after), 600.0)
        except ValueError:
            pass
    return min(2.0 ** (attempt + 1), 60.0)


def _safe_index(items: list[Any], index: int) -> str | None:
    try:
        value = items[index]
    except (IndexError, TypeError):
        return None
    if value is None:
        return None
    return str(value)

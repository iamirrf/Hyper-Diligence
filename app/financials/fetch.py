"""Download SEC XBRL "company facts" (every tagged number a company has filed).

One JSON document per company. The same fact (say FY2024 revenue) appears once
per filing that reported it, so the raw data is deliberately redundant; the
Spark job reduces it to one current value per fact and keeps the original.
"""

import json
import logging
from pathlib import Path

from app.ingest.edgar import _get, ticker_to_cik

logger = logging.getLogger(__name__)

COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
RAW_DIR = Path("data/raw/companyfacts")


def fetch_company_facts(tickers: list[str], raw_dir: Path = RAW_DIR, refresh: bool = False) -> list[Path]:
    """Write <raw_dir>/<TICKER>.json (facts + SIC code) and return the paths.

    One file is written per ticker, in the order the tickers were
    given, and the returned paths follow that same order. A ticker
    whose file already exists is skipped and its existing path is
    returned, unless refresh is True, in which case it is downloaded
    and written again.

    Each file holds the ticker, its CIK number, the entity name and
    the full facts object from the company facts document, plus the
    SIC code and its description taken from the submissions document,
    which is the one that carries them.
    """

    raw_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for ticker in tickers:
        path = raw_dir / f"{ticker.upper()}.json"
        if path.exists() and not refresh:
            paths.append(path)
            continue
        cik = ticker_to_cik(ticker)
        facts = _json(COMPANY_FACTS_URL.format(cik=cik))
        submissions = _json(SUBMISSIONS_URL.format(cik=cik))
        payload = {
            "ticker": ticker.upper(),
            "cik": cik,
            "entityName": facts.get("entityName"),
            "sic": str(submissions.get("sic") or ""),
            "sicDescription": submissions.get("sicDescription"),
            "facts": facts.get("facts", {}),
        }
        path.write_text(json.dumps(payload), encoding="utf-8")
        logger.info("company_facts_fetched", extra={"ticker": ticker.upper(), "bytes": path.stat().st_size})
        paths.append(path)
    return paths


def _json(url: str) -> dict:
    """GET one SEC JSON document, raising on an HTTP error status."""
    response = _get(url)
    response.raise_for_status()
    return response.json()

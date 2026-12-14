import json
import os
import shutil
import subprocess
from pathlib import Path

import pandas as pd
import pytest

from app.financials.redflags import (
    _is_split_adjustment,
    annual_metrics,
    find_red_flags,
)


def _has_working_jvm() -> bool:
    if shutil.which("java") is None and not os.environ.get("JAVA_HOME"):
        return False
    try:
        return subprocess.run(["java", "-version"], capture_output=True, check=False).returncode == 0
    except OSError:
        return False


needs_java = pytest.mark.skipif(
    not _has_working_jvm(),
    reason="Spark needs a working JVM (install Java 17 or set JAVA_HOME)",
)


def _company(ticker: str, facts: dict) -> dict:
    return {"ticker": ticker, "cik": 1, "entityName": ticker, "sic": "3571", "facts": {"us-gaap": facts}}


def _obs(start: str | None, end: str, val: float, accn: str, filed: str, form: str = "10-K", fp: str = "FY") -> dict:
    obs = {"end": end, "val": val, "accn": accn, "fy": int(end[:4]), "fp": fp, "form": form, "filed": filed}
    if start:
        obs["start"] = start
    return obs


@needs_java
def test_spark_curate_latest_wins_keeps_original_and_ignores_proxies(tmp_path: Path) -> None:
    """Five raw observations in, three curated facts out."""

    from app.financials.spark_curate import curate, explode_facts, read_raw, spark_session

    raw = tmp_path / "raw"
    raw.mkdir()
    facts = {
        "Revenues": {
            "label": "Revenues",
            "units": {
                "USD": [
                    _obs("2024-01-01", "2024-12-31", 100.0, "a-1", "2025-02-01"),  # original
                    _obs("2024-01-01", "2024-12-31", 103.0, "a-2", "2026-02-01"),  # restated later: wins
                    _obs("2024-01-01", "2024-12-31", 999.0, "a-3", "2026-05-01", form="DEF 14A"),  # proxy: ignored
                    _obs("2025-01-01", "2025-12-31", 120.0, "a-2", "2026-02-01"),
                ]
            },
        },
        "Assets": {"label": "Assets", "units": {"USD": [_obs(None, "2025-12-31", 500.0, "a-2", "2026-02-01")]}},
    }
    (raw / "ACME.json").write_text(json.dumps(_company("ACME", facts)))

    spark = spark_session("test")
    try:
        exploded = explode_facts(read_raw(spark, raw))
        exploded_count = exploded.count()
        rows = {(r.concept, r.period_end): r for r in curate(exploded).collect()}
    finally:
        spark.stop()

    assert exploded_count == 4  # the proxy row is filtered before dedupe
    assert len(rows) == 3
    fy24 = rows[("Revenues", "2024-12-31")]
    assert (fy24.val, fy24.original_val, fy24.accn, fy24.times_reported, fy24.restated) == (103.0, 100.0, "a-2", 2, True)
    assert rows[("Assets", "2025-12-31")].period_start == ""  # instants get a non-null key
    assert rows[("Revenues", "2025-12-31")].restated is False


def _curated(rows: list[dict]) -> pd.DataFrame:
    base = {"taxonomy": "us-gaap", "cik": 1, "sic": "3571", "form": "10-K", "restated": False, "times_reported": 1}
    df = pd.DataFrame([{**base, **row} for row in rows])
    for column in ("period_start", "period_end", "filed", "original_filed"):
        df[column] = pd.to_datetime(df[column])
    return df


def _row(concept: str, year: int, val: float, *, instant: bool = False, original: float | None = None, unit: str = "USD") -> dict:
    return {
        "ticker": "ACME",
        "concept": concept,
        "unit": unit,
        "period_start": None if instant else f"{year}-01-01",
        "period_end": f"{year}-12-31",
        "val": val,
        "accn": f"acc-{year}",
        "filed": f"{year + 1}-02-01",
        "original_val": val if original is None else original,
        "original_filed": f"{year + 1}-02-01",
        "original_accn": f"acc-{year}",
        "restated": original is not None and original != val,
    }


def test_red_flags_find_restatement_breaks_and_weak_cash() -> None:
    curated = _curated(
        [
            _row("Revenues", 2024, 100.0),
            _row("Revenues", 2025, 90.0),  # -10% -> revenue_decline
            _row("NetIncomeLoss", 2025, 20.0, original=18.0),  # +11% restated -> high
            _row("NetCashProvidedByUsedInOperatingActivities", 2025, 10.0),  # 50% conversion -> medium
            _row("Assets", 2025, 1000.0, instant=True),
            _row("LiabilitiesAndStockholdersEquity", 2025, 900.0, instant=True),  # does not balance -> high
        ]
    )
    annual = annual_metrics(curated)
    checks = {(flag.check, flag.severity) for flag in find_red_flags(curated, annual)}

    assert ("restatement", "high") in checks
    assert ("balance_sheet", "high") in checks
    assert ("cash_conversion", "medium") in checks
    assert ("revenue_decline", "medium") in checks


def test_stock_split_is_not_a_restatement() -> None:
    nvda_style = pd.Series({"unit": "USD/shares", "val": 0.17, "original_val": 1.74})
    real_change = pd.Series({"unit": "USD/shares", "val": 0.41, "original_val": 0.34})

    assert _is_split_adjustment(nvda_style)
    assert not _is_split_adjustment(real_change)


def test_banks_skip_cash_conversion() -> None:
    curated = _curated(
        [
            _row("Revenues", 2025, 100.0),
            _row("NetIncomeLoss", 2025, 20.0),
            _row("NetCashProvidedByUsedInOperatingActivities", 2025, -50.0),
        ]
    ).assign(sic="6021")
    checks = {flag.check for flag in find_red_flags(curated, annual_metrics(curated))}

    assert "cash_conversion" not in checks

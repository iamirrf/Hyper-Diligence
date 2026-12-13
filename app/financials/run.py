"""End-to-end financials job: fetch XBRL -> Spark curate -> Pandas red flags -> Postgres.

The API never runs Spark; it reads the two small tables this job loads.
"""

import argparse
import logging
from pathlib import Path

import pandas as pd

from app.db import get_connection
from app.financials.fetch import RAW_DIR, fetch_company_facts
from app.financials.redflags import CURATED_DIR, annual_metrics, find_red_flags, flags_frame, load_curated

logger = logging.getLogger(__name__)
DEFAULT_TICKERS = ["AAPL", "MSFT", "NVDA", "JPM", "TSLA"]


def load_to_postgres(metrics: pd.DataFrame, flags: pd.DataFrame, stats: dict[str, int] | None = None) -> None:
    """Replace both tables in one transaction, so readers never see half a refresh."""

    metric_rows = [
        (r.ticker, int(r.fiscal_year), r.metric, float(r.val), r.unit, r.concept, r.period_end.date(), r.accn, r.filed.date())
        for r in metrics.itertuples()
    ]
    flag_rows = [tuple(r) for r in flags[[
        "ticker", "check", "severity", "fiscal_year", "title", "detail", "accn", "filed", "evidence_url"
    ]].itertuples(index=False)] if not flags.empty else []
    with get_connection() as conn, conn.transaction():
        conn.execute("DELETE FROM financial_metrics;")
        conn.execute("DELETE FROM red_flags;")
        with conn.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO financial_metrics
                   (ticker, fiscal_year, metric, value, unit, concept, period_end, accn, filed)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s);""",
                metric_rows,
            )
            cursor.executemany(
                """INSERT INTO red_flags
                   (ticker, check_name, severity, fiscal_year, title, detail, accn, filed, evidence_url)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s);""",
                flag_rows,
            )
            cursor.executemany(
                """INSERT INTO pipeline_stats (key, value) VALUES (%s, %s)
                   ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now();""",
                list((stats or {}).items()),
            )
    logger.info("financials_loaded", extra={"metrics": len(metric_rows), "flags": len(flag_rows)})


def run(tickers: list[str], skip_spark: bool = False, refresh: bool = False) -> dict[str, int]:
    fetch_company_facts(tickers, RAW_DIR, refresh=refresh)
    stats: dict[str, int] = {}
    if not skip_spark:
        from app.financials.spark_curate import run as spark_run

        stats.update(spark_run(RAW_DIR, CURATED_DIR))
    curated = load_curated(CURATED_DIR)
    metrics = annual_metrics(curated)
    flags = flags_frame(find_red_flags(curated, metrics))
    # Headline numbers for the UI, computed from the curated data itself so they
    # are right whether or not Spark ran in this invocation.
    stats.update({
        "curated_values": len(curated),
        "changed_values": int(curated["restated"].sum()),
        "metric_rows": len(metrics),
        "red_flags": len(flags),
    })
    load_to_postgres(metrics, flags, stats)
    return stats


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tickers", nargs="+", default=DEFAULT_TICKERS)
    parser.add_argument("--skip-spark", action="store_true", help="Reuse the curated Parquet already on disk")
    parser.add_argument("--refresh", action="store_true", help="Re-download company facts")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    stats = run(args.tickers, skip_spark=args.skip_spark, refresh=args.refresh)
    print(", ".join(f"{key}={value:,}" for key, value in stats.items()))


if __name__ == "__main__":
    main()

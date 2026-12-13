# Data

## Corpus

[`app/ingest/corpus_manifest.json`](../app/ingest/corpus_manifest.json) pins 19 filings by accession number: two 10-Ks and two earnings 8-Ks for each of AAPL, JPM, MSFT, NVDA and TSLA. JPMorgan has one 10-K, because its filing volume pushes the older one out of EDGAR's recent-filings window. Together they come to about 1,250 pages and 1,470 passages.

## XBRL curation (PySpark)

Companies tag every reported figure in XBRL. The same fact (company, concept, unit, period) is reported again in later filings, and sometimes with a different value.

[`app/financials/spark_curate.py`](../app/financials/spark_curate.py):

1. Explode the nested company-facts JSON into one row per reported value.
2. Keep periodic financial reports only (`10-K`, `10-Q`, their amendments, `10-KT`, `20-F`, `40-F`). Proxy statements are excluded because they re-tag numbers from other filings.
3. Partition by the fact key and rank twice: `newest_first` (filed desc, accession desc) and `oldest_first` (filed asc, accession asc). The accession number breaks ties between same-day filings.
4. Join row 1 of each: `val` is the value as reported today, `original_val` the value as first filed, plus `times_reported` and a `restated` flag.
5. Write Parquet partitioned by ticker.

It is the PySpark form of `ROW_NUMBER() OVER (PARTITION BY key ORDER BY filed DESC)`, and runs unchanged on a cluster.

| Stage | Rows |
|---|---:|
| Tagged XBRL values | 156,708 |
| Curated facts | 82,976 |
| Changed after first filing | 3,819 |
| Alerts | 11 |

## Red-flag rules (pandas)

[`app/financials/redflags.py`](../app/financials/redflags.py). Every threshold is a named constant.

| Check | Fires when | Severity |
|---|---|---|
| Restatement | A value changed by at least 0.5% since first filed, within the last five years; stock-split adjustments excluded | high at 5% or more, medium at 1% or more, else info |
| Balance sheet | Assets differ from liabilities + equity by more than 0.1% | high |
| Cash conversion | Operating cash flow below 80% of net income; skipped for banks and insurers (SIC 6000 to 6799) | medium |
| Net loss | Net income at or below zero | medium |
| Revenue | Fell 5% or more (medium) or grew 50% or more (info) year on year | medium / info |
| Leverage | Liabilities / assets rose 5 points or more year on year | medium |

Checks look back five fiscal years; early XBRL years are noisy. Each flag carries the accession number and a link to the filing on EDGAR.

**Example.** Tesla's Q1 2024 net income was first filed at $1,129M (10-Q, 2024-04-24) and appears as $1,390M in the 10-Q filed 2025-04-23 (accession 0001628280-25-018911), +23.1%. The cause is Tesla's adoption of ASU 2023-08 (crypto assets at fair value) as of January 1, 2024, with its 2024 quarters recast. An accounting change, not an error: the alert shows what changed and where, and the reader decides what it means.

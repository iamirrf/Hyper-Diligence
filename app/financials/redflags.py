"""Pandas analytics over the curated facts: annual metrics and diligence red flags.

Every flag carries the filing it came from (accession + EDGAR link), so a
reviewer can check the number at the source instead of trusting the tool.
Thresholds are explicit constants: they are judgment calls, written down.
"""

from dataclasses import asdict, dataclass
from pathlib import Path

import pandas as pd

CURATED_DIR = Path("data/curated/facts")

METRICS: dict[str, list[str]] = {
    # Preference order: the first concept a company actually reports wins.
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "RevenuesNetOfInterestExpense",
        "SalesRevenueNet",
    ],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities"],
    "eps_diluted": ["EarningsPerShareDiluted"],
    "assets": ["Assets"],
    "liabilities": ["Liabilities"],
    "liabilities_and_equity": ["LiabilitiesAndStockholdersEquity"],
    "equity": ["StockholdersEquity"],
}
INSTANT_METRICS = {"assets", "liabilities", "liabilities_and_equity", "equity"}
FLOW_METRICS = set(METRICS) - INSTANT_METRICS

RESTATEMENT_MATERIALITY = 0.005  # ignore restatements under 0.5%
RESTATEMENT_LOOKBACK_YEARS = 5
BALANCE_TOLERANCE = 0.001
CASH_CONVERSION_FLOOR = 0.8
REVENUE_DROP = -0.05
REVENUE_SURGE = 0.50
LEVERAGE_JUMP = 0.05
LOOKBACK_YEARS = 5  # diligence cares about the recent record; early XBRL years are noisy
SPLIT_RATIOS = (2, 3, 4, 5, 7, 8, 10, 15, 20)
FINANCIAL_SIC = range(6000, 6800)  # banks/insurers: negative operating cash flow is normal


@dataclass(frozen=True)
class RedFlag:
    ticker: str
    check: str
    severity: str  # high | medium | info
    fiscal_year: int
    title: str
    detail: str
    accn: str
    filed: str
    evidence_url: str


def load_curated(curated_dir: Path = CURATED_DIR) -> pd.DataFrame:
    df = pd.read_parquet(curated_dir)
    df["ticker"] = df["ticker"].astype(str)
    for column in ("period_end", "period_start", "filed", "original_filed"):
        df[column] = pd.to_datetime(df[column].replace("", None))
    return df


def annual_metrics(curated: pd.DataFrame) -> pd.DataFrame:
    """One row per (ticker, fiscal_year, metric), as currently reported.

    Fiscal year = calendar year of the period end, which matches how Apple
    (September) and NVIDIA (January) label their own years.
    """

    gaap = curated[curated["taxonomy"] == "us-gaap"].copy()
    gaap["days"] = (gaap["period_end"] - gaap["period_start"]).dt.days
    rows: list[pd.DataFrame] = []
    for metric, concepts in METRICS.items():
        subset = gaap[gaap["concept"].isin(concepts)]
        subset = subset[subset["unit"] == ("USD/shares" if metric == "eps_diluted" else "USD")]
        if metric in FLOW_METRICS:
            subset = subset[subset["days"].between(350, 380)]
        else:
            subset = subset[subset["period_start"].isna()]
        if subset.empty:
            continue
        subset = subset.assign(
            metric=metric,
            fiscal_year=subset["period_end"].dt.year,
            preference=subset["concept"].map({concept: rank for rank, concept in enumerate(concepts)}),
        )
        best = subset.sort_values(["preference", "filed"], ascending=[True, False])
        rows.append(best.drop_duplicates(["ticker", "fiscal_year", "metric"]))
    if not rows:
        return pd.DataFrame()
    annual = pd.concat(rows, ignore_index=True)
    fiscal_year_ends = annual[annual["metric"].isin(FLOW_METRICS)][["ticker", "period_end"]].drop_duplicates()
    instants = annual[annual["metric"].isin(INSTANT_METRICS)].merge(fiscal_year_ends, on=["ticker", "period_end"])
    flows = annual[annual["metric"].isin(FLOW_METRICS)]
    keep = ["ticker", "cik", "sic", "fiscal_year", "metric", "val", "unit", "concept", "period_end", "accn", "filed"]
    return pd.concat([flows, instants], ignore_index=True)[keep].sort_values(["ticker", "metric", "fiscal_year"])


def find_red_flags(curated: pd.DataFrame, annual: pd.DataFrame) -> list[RedFlag]:
    flags: list[RedFlag] = []
    annual = annual[annual["fiscal_year"] >= annual.groupby("ticker")["fiscal_year"].transform("max") - LOOKBACK_YEARS]
    flags += _restatements(curated, annual)
    wide = annual.pivot_table(index=["ticker", "fiscal_year"], columns="metric", values="val", aggfunc="first")
    meta = annual.sort_values("filed").groupby(["ticker", "fiscal_year"]).last()
    sic = annual.groupby("ticker")["sic"].first()
    for (ticker, year), row in wide.iterrows():
        source = meta.loc[(ticker, year)]
        prior = wide.loc[(ticker, year - 1)] if (ticker, year - 1) in wide.index else None
        flags += _balance_sheet(ticker, year, row, source)
        if not _is_financial(sic.get(ticker)):
            flags += _cash_conversion(ticker, year, row, source)
        if prior is not None:
            flags += _revenue_trend(ticker, year, row, prior, source)
            flags += _leverage(ticker, year, row, prior, source)
    order = {"high": 0, "medium": 1, "info": 2}
    return sorted(flags, key=lambda flag: (order[flag.severity], flag.ticker, -flag.fiscal_year, flag.check))


def _restatements(curated: pd.DataFrame, annual: pd.DataFrame) -> list[RedFlag]:
    """Headline numbers (annual or quarterly) whose current value differs from the first-reported one."""

    concept_metric = {concept: metric for metric, concepts in METRICS.items() for concept in concepts}
    restated = curated[curated["restated"] & curated["concept"].isin(concept_metric) & (curated["taxonomy"] == "us-gaap")]
    restated = restated[restated["unit"].isin(["USD", "USD/shares"])].copy()
    restated["metric"] = restated["concept"].map(concept_metric)
    restated["days"] = (restated["period_end"] - restated["period_start"]).dt.days
    is_instant = restated["period_start"].isna()
    is_annual = restated["days"].between(350, 380)
    is_quarter = restated["days"].between(80, 100)
    restated = restated[is_instant | is_annual | is_quarter]
    latest_year = int(annual["fiscal_year"].max())
    restated = restated[restated["period_end"].dt.year >= latest_year - RESTATEMENT_LOOKBACK_YEARS]
    if restated.empty:
        return []
    restated = restated[~restated.apply(_is_split_adjustment, axis=1)]
    change = (restated["val"] - restated["original_val"]) / restated["original_val"].abs()
    restated = restated.assign(change=change)[change.abs() >= RESTATEMENT_MATERIALITY]
    # Several concepts can map to one metric (e.g. two revenue tags); keep the largest change per period.
    restated = (
        restated.assign(size=restated["change"].abs())
        .sort_values("size", ascending=False)
        .drop_duplicates(["ticker", "metric", "period_start", "period_end"])
    )

    flags: list[RedFlag] = []
    for row in restated.itertuples():
        size = abs(row.change)
        severity = "high" if size >= 0.05 else "medium" if size >= 0.01 else "info"
        label = row.metric.replace("_", " ")
        period = f"FY{row.period_end.year}" if pd.isna(row.days) or row.days > 300 else f"Quarter ended {row.period_end:%Y-%m-%d}"
        flags.append(
            RedFlag(
                ticker=row.ticker,
                check="restatement",
                severity=severity,
                fiscal_year=int(row.period_end.year),
                title=f"{period}: {label} restated {row.change:+.1%}",
                detail=(
                    f"{_money(row.original_val, row.unit)} as first filed {row.original_filed:%Y-%m-%d} "
                    f"→ {_money(row.val, row.unit)} in the {row.form} filed {row.filed:%Y-%m-%d}."
                ),
                accn=row.accn,
                filed=f"{row.filed:%Y-%m-%d}",
                evidence_url=_edgar_url(row.cik, row.accn),
            )
        )
    return flags


def _is_split_adjustment(row: pd.Series) -> bool:
    """Per-share figures shrink by the split ratio after a forward split; that is not a restatement."""

    if row["unit"] != "USD/shares" or not row["val"]:
        return False
    # Allow for cent rounding: $1.74 / 10 is reported as $0.17.
    return any(abs(row["original_val"] / split - row["val"]) <= 0.006 + 0.01 * abs(row["val"]) for split in SPLIT_RATIOS)


def _balance_sheet(ticker: str, year: int, row: pd.Series, source: pd.Series) -> list[RedFlag]:
    assets, total = row.get("assets"), row.get("liabilities_and_equity")
    if pd.isna(assets) or pd.isna(total) or not assets:
        return []
    gap = (assets - total) / assets
    if abs(gap) <= BALANCE_TOLERANCE:
        return []
    return [_flag(ticker, "balance_sheet", "high", year, "Balance sheet does not balance",
                  f"Assets {_money(assets)} vs. liabilities + equity {_money(total)} ({gap:+.2%}).", source)]


def _cash_conversion(ticker: str, year: int, row: pd.Series, source: pd.Series) -> list[RedFlag]:
    income, cash = row.get("net_income"), row.get("operating_cash_flow")
    if pd.isna(income) or pd.isna(cash):
        return []
    if income <= 0:
        return [_flag(ticker, "net_loss", "medium", year, f"Net loss in FY{year}",
                      f"Net income {_money(income)}; operating cash flow {_money(cash)}.", source)]
    ratio = cash / income
    if ratio >= CASH_CONVERSION_FLOOR:
        return []
    return [_flag(ticker, "cash_conversion", "medium", year, f"Weak cash conversion in FY{year}",
                  f"Operating cash flow {_money(cash)} is {ratio:.0%} of net income {_money(income)}.", source)]


def _revenue_trend(ticker: str, year: int, row: pd.Series, prior: pd.Series, source: pd.Series) -> list[RedFlag]:
    now, before = row.get("revenue"), prior.get("revenue")
    if pd.isna(now) or pd.isna(before) or not before:
        return []
    growth = now / before - 1
    if growth <= REVENUE_DROP:
        return [_flag(ticker, "revenue_decline", "medium", year, f"Revenue fell {growth:.1%} in FY{year}",
                      f"{_money(before)} → {_money(now)}.", source)]
    if growth >= REVENUE_SURGE:
        return [_flag(ticker, "revenue_surge", "info", year, f"Revenue grew {growth:.0%} in FY{year}",
                      f"{_money(before)} → {_money(now)}.",
                      source)]
    return []


def _leverage(ticker: str, year: int, row: pd.Series, prior: pd.Series, source: pd.Series) -> list[RedFlag]:
    try:
        now = row["liabilities"] / row["assets"]
        before = prior["liabilities"] / prior["assets"]
    except (KeyError, ZeroDivisionError):
        return []
    if pd.isna(now) or pd.isna(before) or now - before < LEVERAGE_JUMP:
        return []
    return [_flag(ticker, "leverage", "medium", year, f"Leverage rose {now - before:+.1%} pts in FY{year}",
                  f"Liabilities / assets {before:.1%} → {now:.1%}.", source)]


def _flag(ticker: str, check: str, severity: str, year: int, title: str, detail: str, source: pd.Series) -> RedFlag:
    return RedFlag(
        ticker=ticker, check=check, severity=severity, fiscal_year=int(year), title=title, detail=detail,
        accn=str(source["accn"]), filed=f"{source['filed']:%Y-%m-%d}", evidence_url=_edgar_url(source["cik"], source["accn"]),
    )


def _is_financial(sic: object) -> bool:
    try:
        return int(str(sic)) in FINANCIAL_SIC
    except ValueError:
        return False


def _edgar_url(cik: object, accn: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accn.replace('-', '')}/"


def _money(value: float, unit: str = "USD") -> str:
    if unit == "USD/shares":
        return f"${value:,.2f}/share"
    sign = "-" if value < 0 else ""
    value = abs(value)
    for size, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if value >= size:
            return f"{sign}${value / size:,.2f}{suffix}"
    return f"{sign}${value:,.0f}"


def flags_frame(flags: list[RedFlag]) -> pd.DataFrame:
    return pd.DataFrame([asdict(flag) for flag in flags])

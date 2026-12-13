"""PySpark: raw XBRL company facts -> one curated row per fact, latest filing wins.

Why Spark for this: the raw data is nested JSON with company-specific keys
(thousands of concept names), and each value is repeated in every filing that
re-reported it. Exploding typed maps and deduplicating with a window function
is the standard pattern, and the same code runs unchanged on a Databricks
cluster; here it runs in local mode.

Output: Parquet partitioned by ticker, with both views of every number:
  val / filed / accn                        -> as currently reported
  original_val / original_filed / ...       -> as first reported
A difference between the two is a restatement, which the red-flag layer reads.
"""

import argparse
import logging
import os
from pathlib import Path

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F
from pyspark.sql.types import (
    ArrayType,
    DoubleType,
    LongType,
    MapType,
    StringType,
    StructField,
    StructType,
)

logger = logging.getLogger(__name__)

RAW_DIR = Path("data/raw/companyfacts")
CURATED_DIR = Path("data/curated/facts")

# The natural key of a fact. Instants (balance-sheet items) have no start date;
# coalesce it to "" so the key never contains NULL (NULLs never match in joins).
# Source of truth: only periodic financial reports. Proxy statements (DEF 14A)
# re-tag net income in pay-versus-performance tables on a different basis, and
# a "latest filing wins" rule would otherwise let them overwrite the 10-K.
FINANCIAL_FORMS = ["10-K", "10-K/A", "10-Q", "10-Q/A", "10-KT", "20-F", "40-F"]

FACT_KEY = ["ticker", "taxonomy", "concept", "unit", "period_start", "period_end"]

_FACT = StructType(
    [
        StructField("start", StringType()),
        StructField("end", StringType()),
        StructField("val", DoubleType()),
        StructField("accn", StringType()),
        StructField("fy", LongType()),
        StructField("fp", StringType()),
        StructField("form", StringType()),
        StructField("filed", StringType()),
    ]
)
_CONCEPT = StructType(
    [
        StructField("label", StringType()),
        StructField("units", MapType(StringType(), ArrayType(_FACT))),
    ]
)
RAW_SCHEMA = StructType(
    [
        StructField("ticker", StringType()),
        StructField("cik", LongType()),
        StructField("entityName", StringType()),
        StructField("sic", StringType()),
        StructField("facts", MapType(StringType(), MapType(StringType(), _CONCEPT))),
    ]
)


def spark_session(app_name: str = "hyper-diligence-curate") -> SparkSession:
    """Local mode sized for a 2 GiB container; a cluster would ignore these."""

    return (
        SparkSession.builder.appName(app_name)
        .master(os.environ.get("SPARK_MASTER", "local[*]"))
        .config("spark.driver.memory", os.environ.get("SPARK_DRIVER_MEMORY", "1g"))
        .config("spark.sql.shuffle.partitions", "8")
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.ui.enabled", "false")
        .getOrCreate()
    )


def read_raw(spark: SparkSession, raw_dir: Path) -> DataFrame:
    """One row per company document, with a typed schema instead of inference.

    Inference would turn every concept name into a struct field (thousands of
    columns); declaring the dynamic levels as MapType keeps it a fixed schema.
    """

    return spark.read.schema(RAW_SCHEMA).option("multiLine", True).json(str(raw_dir / "*.json"))


def explode_facts(raw: DataFrame) -> DataFrame:
    """Nested maps -> one row per (company, concept, unit, filing, period)."""

    return (
        raw.select("ticker", "cik", "entityName", "sic", F.explode("facts").alias("taxonomy", "concepts"))
        .select("*", F.explode("concepts").alias("concept", "detail"))
        .select("*", F.explode("detail.units").alias("unit", "observations"))
        .select("*", F.explode("observations").alias("fact"))
        .select(
            "ticker",
            "cik",
            F.col("entityName").alias("entity_name"),
            "sic",
            "taxonomy",
            "concept",
            F.col("detail.label").alias("label"),
            "unit",
            F.coalesce(F.col("fact.start"), F.lit("")).alias("period_start"),
            F.col("fact.end").alias("period_end"),
            F.col("fact.val").alias("val"),
            F.col("fact.accn").alias("accn"),
            F.col("fact.fy").alias("fy"),
            F.col("fact.fp").alias("fp"),
            F.col("fact.form").alias("form"),
            F.to_date(F.col("fact.filed")).alias("filed"),
        )
        .where(F.col("val").isNotNull() & F.col("period_end").isNotNull())
        .where(F.col("form").isin(FINANCIAL_FORMS))
    )


def curate(facts: DataFrame) -> DataFrame:
    """Latest version wins, with the first-reported value carried alongside.

    Ties on the filing date (a 10-K and its exhibits share a date) break on the
    accession number so the result is deterministic.
    """

    newest_first = Window.partitionBy(*FACT_KEY).orderBy(F.col("filed").desc(), F.col("accn").desc())
    oldest_first = Window.partitionBy(*FACT_KEY).orderBy(F.col("filed").asc(), F.col("accn").asc())
    whole_key = Window.partitionBy(*FACT_KEY)

    ranked = (
        facts.withColumn("rank_latest", F.row_number().over(newest_first))
        .withColumn("rank_original", F.row_number().over(oldest_first))
        .withColumn("times_reported", F.count(F.lit(1)).over(whole_key))
    )
    latest = ranked.where(F.col("rank_latest") == 1).drop("rank_latest", "rank_original")
    original = ranked.where(F.col("rank_original") == 1).select(
        *FACT_KEY,
        F.col("val").alias("original_val"),
        F.col("filed").alias("original_filed"),
        F.col("accn").alias("original_accn"),
    )
    return latest.join(original, on=FACT_KEY, how="inner").withColumn(
        "restated",
        F.abs(F.col("val") - F.col("original_val"))
        > F.lit(1e-9) * F.greatest(F.abs("original_val"), F.lit(1.0)),
    )


def run(raw_dir: Path = RAW_DIR, out_dir: Path = CURATED_DIR) -> dict[str, int]:
    spark = spark_session()
    try:
        facts = explode_facts(read_raw(spark, raw_dir)).cache()
        curated = curate(facts)
        curated.write.mode("overwrite").partitionBy("ticker").parquet(str(out_dir))
        stats = {
            "raw_fact_rows": facts.count(),
            "curated_rows": spark.read.parquet(str(out_dir)).count(),
            "restated_rows": spark.read.parquet(str(out_dir)).where("restated").count(),
        }
        logger.info("facts_curated", extra=stats)
        return stats
    finally:
        spark.stop()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw", type=Path, default=RAW_DIR)
    parser.add_argument("--out", type=Path, default=CURATED_DIR)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    stats = run(args.raw, args.out)
    print(
        f"{stats['raw_fact_rows']:,} raw fact rows -> {stats['curated_rows']:,} curated rows "
        f"({stats['restated_rows']:,} restated) in {args.out}"
    )


if __name__ == "__main__":
    main()

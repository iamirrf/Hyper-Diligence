"""Postgres access: a pooled connection with pgvector registered, and the schema (`python -m app.db --init`)."""

import argparse
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import get_settings

logger = logging.getLogger(__name__)

_pool: ConnectionPool[Any] | None = None


def _configure_connection(conn: psycopg.Connection[Any]) -> None:
    """Register pgvector on every pooled connection, so vector columns
    come back as arrays instead of raw text on any connection the pool
    hands out."""
    register_vector(conn)


def get_pool() -> ConnectionPool[Any]:
    """Laziness keeps imports cheap for CLIs, tests, and cold app startup."""

    global _pool
    if _pool is None:
        settings = get_settings()
        # Managed Postgres (Azure) drops idle TCP connections; recycle and probe
        # pooled connections instead of handing a dead one to a request.
        _pool = ConnectionPool(
            conninfo=settings.database_url,
            min_size=1,
            max_size=5,
            max_idle=120,
            max_lifetime=1800,
            check=ConnectionPool.check_connection,
            kwargs={
                "row_factory": dict_row,
                "keepalives": 1,
                "keepalives_idle": 60,
                "keepalives_interval": 10,
                "keepalives_count": 3,
                "connect_timeout": 10,
            },
            configure=_configure_connection,
            open=True,
        )
    return _pool


@contextmanager
def get_connection() -> Iterator[psycopg.Connection[Any]]:
    """Borrow one pooled connection for the block and return it after.

    This is the one door application code should use: the pool owns
    sizing, recycling, and the pgvector registration above, so callers
    never open raw connections of their own."""
    with get_pool().connection() as conn:
        yield conn


def init_schema() -> None:
    """Schema creation is idempotent so deploys and local setup can share it."""

    settings = get_settings()
    embedding_dimensions = int(settings.embedding_dimensions)
    if embedding_dimensions <= 0:
        raise ValueError("EMBEDDING_DIMENSIONS must be positive")
    logger.info("initializing_schema", extra={"database_url": _redact_url(settings.database_url)})
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector;")
        register_vector(conn)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS filings (
                id SERIAL PRIMARY KEY,
                ticker TEXT NOT NULL,
                form TEXT NOT NULL,
                filed DATE NOT NULL,
                accession TEXT UNIQUE NOT NULL,
                source_url TEXT NOT NULL,
                s3_key TEXT
            );
            """
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS chunks (
                id SERIAL PRIMARY KEY,
                filing_id INT REFERENCES filings(id) ON DELETE CASCADE,
                section TEXT,
                chunk_index INT NOT NULL,
                content TEXT NOT NULL,
                token_count INT NOT NULL,
                embedding vector({embedding_dimensions}),
                content_hash TEXT
            );
            """
        )
        conn.execute("ALTER TABLE chunks ADD COLUMN IF NOT EXISTS content_hash TEXT;")
        conn.execute("CREATE INDEX IF NOT EXISTS chunks_filing_id_idx ON chunks (filing_id);")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS financial_metrics (
                ticker TEXT NOT NULL,
                fiscal_year INT NOT NULL,
                metric TEXT NOT NULL,
                value DOUBLE PRECISION NOT NULL,
                unit TEXT NOT NULL,
                concept TEXT NOT NULL,
                period_end DATE NOT NULL,
                accn TEXT NOT NULL,
                filed DATE NOT NULL,
                PRIMARY KEY (ticker, fiscal_year, metric)
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS red_flags (
                id SERIAL PRIMARY KEY,
                ticker TEXT NOT NULL,
                check_name TEXT NOT NULL,
                severity TEXT NOT NULL,
                fiscal_year INT NOT NULL,
                title TEXT NOT NULL,
                detail TEXT NOT NULL,
                accn TEXT NOT NULL,
                filed DATE NOT NULL,
                evidence_url TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pipeline_stats (
                key TEXT PRIMARY KEY,
                value BIGINT NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            );
            """
        )
        conn.commit()
    logger.info("schema_ready")


def reset_schema() -> None:
    """A reset path keeps vector dimension changes explicit and reversible."""

    settings = get_settings()
    logger.warning("resetting_schema", extra={"database_url": _redact_url(settings.database_url)})
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("DROP TABLE IF EXISTS pipeline_stats;")
        conn.execute("DROP TABLE IF EXISTS red_flags;")
        conn.execute("DROP TABLE IF EXISTS financial_metrics;")
        conn.execute("DROP TABLE IF EXISTS chunks;")
        conn.execute("DROP TABLE IF EXISTS filings;")
        conn.commit()
    init_schema()


def count_chunks() -> int:
    """Total embedded chunks in the corpus, the pipeline progress count."""
    with get_connection() as conn:
        row = conn.execute("SELECT COUNT(*) AS count FROM chunks;").fetchone()
    return int(row["count"] if row else 0)


def _redact_url(url: str) -> str:
    """Strip the credentials out of a database URL before it is logged.

    Keeps the scheme, host, and database visible, which is what a log
    reader needs, and replaces everything before the host with stars."""
    if "@" not in url:
        return url
    prefix, suffix = url.rsplit("@", 1)
    scheme = prefix.split("://", 1)[0] if "://" in prefix else "postgresql"
    return f"{scheme}://***@{suffix}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--init", action="store_true", help="Initialize database schema")
    parser.add_argument("--reset", action="store_true", help="Drop and recreate application tables")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    if args.reset:
        reset_schema()
        return
    if args.init:
        init_schema()
        return
    parser.print_help()


if __name__ == "__main__":
    main()

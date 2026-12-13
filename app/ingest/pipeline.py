"""Ingest the pinned corpus: fetch each filing, store the raw HTML, chunk, embed and load into Postgres. Skips filings already loaded."""

import argparse
import json
import logging
from datetime import date
from pathlib import Path

from psycopg import Connection

from app.db import get_connection
from app.ingest.chunk import TextChunk, chunk_filing
from app.ingest.edgar import (
    TargetFiling,
    fetch_press_release_exhibits,
    fetch_primary_document,
    list_target_filings,
    ticker_to_cik,
)
from app.ingest.embed import embed_texts
from app.ingest.storage import put_raw_filing, raw_filing_key

logger = logging.getLogger(__name__)


def run_pipeline(tickers: list[str], manifest: list[dict[str, str]] | None = None) -> dict[str, int]:
    """Ingest the latest filings per ticker, or exactly the filings a manifest pins.

    Pinning matters because "latest" drifts as companies file, which would
    silently change the corpus under the eval set between environments.
    """

    totals = {"filings": 0, "chunks": 0, "skipped": 0, "duplicate_chunks": 0}
    # Newest filings first, so when two years repeat the same boilerplate the newest copy is kept.
    planned = sorted(_plan(tickers, manifest), key=lambda item: item[2].filed, reverse=True)
    for ticker, cik, filing in planned:
        with get_connection() as conn:
            if _accession_exists(conn, filing.accession):
                totals["skipped"] += 1
                logger.info("filing_skipped_existing", extra={"ticker": ticker, "accession": filing.accession})
                continue

        html = fetch_primary_document(cik, filing.accession, filing.primary_document)
        archived_key = put_raw_filing(raw_filing_key(ticker, filing.form, filing.accession), html)
        exhibits = fetch_press_release_exhibits(cik, filing.accession) if filing.form == "8-K" else []
        for label, exhibit_html in exhibits:
            exhibit_key = raw_filing_key(ticker, filing.form, f"{filing.accession}-{label.replace(' ', '').replace('.', '')}")
            put_raw_filing(exhibit_key, exhibit_html)
        all_chunks = chunk_filing(filing.form, html, exhibits)
        with get_connection() as conn:
            seen = _existing_hashes(conn, ticker.upper())
        chunks = [chunk for chunk in all_chunks if chunk.content_hash not in seen]
        totals["duplicate_chunks"] += len(all_chunks) - len(chunks)
        vectors = embed_texts([chunk.content for chunk in chunks])
        with get_connection() as conn:
            _insert_filing(conn, ticker.upper(), filing, archived_key, chunks, vectors)
        totals["filings"] += 1
        totals["chunks"] += len(chunks)
        logger.info(
            "filing_ingested",
            extra={
                "ticker": ticker.upper(),
                "form": filing.form,
                "date": filing.filed.isoformat(),
                "chunks": len(chunks),
            },
        )
    return totals


def _plan(tickers: list[str], manifest: list[dict[str, str]] | None) -> list[tuple[str, int, TargetFiling]]:
    if manifest is not None:
        wanted = {ticker.upper() for ticker in tickers}
        return [
            (entry["ticker"], int(entry["cik"]), manifest_entry_to_filing(entry))
            for entry in manifest
            if not wanted or entry["ticker"].upper() in wanted
        ]
    planned: list[tuple[str, int, TargetFiling]] = []
    for ticker in tickers:
        cik = ticker_to_cik(ticker)
        planned.extend((ticker.upper(), cik, filing) for filing in list_target_filings(cik))
    return planned


def manifest_entry_to_filing(entry: dict[str, str]) -> TargetFiling:
    return TargetFiling(
        accession=entry["accession"],
        form=entry["form"],
        filed=date.fromisoformat(entry["filed"]),
        primary_document=entry["primary_document"],
        source_url=entry["source_url"],
        items=entry.get("items"),
    )


def load_manifest(path: Path) -> list[dict[str, str]]:
    return list(json.loads(path.read_text(encoding="utf-8"))["filings"])


def write_manifest(tickers: list[str], path: Path) -> list[dict[str, str]]:
    """Freeze today's "latest filings" selection so every environment ingests the same corpus."""

    entries: list[dict[str, str]] = []
    for ticker in tickers:
        cik = ticker_to_cik(ticker)
        for filing in list_target_filings(cik):
            entries.append(
                {
                    "ticker": ticker.upper(),
                    "cik": str(cik),
                    "accession": filing.accession,
                    "form": filing.form,
                    "filed": filing.filed.isoformat(),
                    "primary_document": filing.primary_document,
                    "source_url": filing.source_url,
                    "items": filing.items or "",
                }
            )
    payload = {"frozen_on": date.today().isoformat(), "filings": entries}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return entries


def _existing_hashes(conn: Connection, ticker: str) -> set[str]:
    rows = conn.execute(
        """
        SELECT chunks.content_hash FROM chunks
        JOIN filings ON filings.id = chunks.filing_id
        WHERE filings.ticker = %s AND chunks.content_hash IS NOT NULL;
        """,
        (ticker,),
    ).fetchall()
    return {row["content_hash"] if isinstance(row, dict) else row[0] for row in rows}


def _accession_exists(conn: Connection, accession: str) -> bool:
    row = conn.execute("SELECT 1 FROM filings WHERE accession = %s;", (accession,)).fetchone()
    return row is not None


def _insert_filing(
    conn: Connection,
    ticker: str,
    filing: TargetFiling,
    s3_key: str | None,
    chunks: list[TextChunk],
    vectors: list[list[float]],
) -> None:
    if len(chunks) != len(vectors):
        raise ValueError(f"Chunk/vector count mismatch: {len(chunks)} chunks, {len(vectors)} vectors")

    with conn.transaction():
        row = conn.execute(
            """
            INSERT INTO filings (ticker, form, filed, accession, source_url, s3_key)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id;
            """,
            (ticker, filing.form, filing.filed, filing.accession, filing.source_url, s3_key),
        ).fetchone()
        filing_id = row["id"] if isinstance(row, dict) else row[0]
        with conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO chunks (filing_id, section, chunk_index, content, token_count, embedding, content_hash)
                VALUES (%s, %s, %s, %s, %s, %s, %s);
                """,
                [
                    (filing_id, chunk.section, chunk.chunk_index, chunk.content, chunk.token_count, vector, chunk.content_hash)
                    for chunk, vector in zip(chunks, vectors, strict=True)
                ],
            )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tickers", nargs="*", default=[], help="Limit to these tickers (required without --manifest)")
    parser.add_argument("--manifest", type=Path, help="Ingest exactly the filings pinned in this manifest")
    parser.add_argument("--write-manifest", type=Path, help="Record the latest filings for --tickers and exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    if args.write_manifest:
        if not args.tickers:
            parser.error("--write-manifest needs --tickers")
        entries = write_manifest(args.tickers, args.write_manifest)
        print(f"Pinned {len(entries)} filings to {args.write_manifest}.")
        return
    if not args.manifest and not args.tickers:
        parser.error("pass --tickers or --manifest")
    manifest = load_manifest(args.manifest) if args.manifest else None
    totals = run_pipeline(args.tickers, manifest)
    print(
        f"Ingested {totals['filings']} filings, {totals['chunks']} chunks; "
        f"skipped {totals['skipped']} existing filings and {totals['duplicate_chunks']} duplicate chunks."
    )


if __name__ == "__main__":
    main()

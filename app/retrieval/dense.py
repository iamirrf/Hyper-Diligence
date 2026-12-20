"""Dense search: cosine distance over pgvector embeddings."""

from typing import Any

from app.db import get_connection
from app.ingest.embed import embed_texts
from app.retrieval.types import SearchResult


def dense_search(query: str, k: int = 20, ticker: str | None = None, form: str | None = None) -> list[SearchResult]:
    """Search chunks by cosine distance to the query embedding.

    Returns an empty list without embedding the query when no chunk
    with an embedding matches the optional ticker and form filters.
    Otherwise the closest chunks come first, because the pgvector
    cosine distance operator orders the smallest distance first, and
    at most k results are returned.
    """
    where, params = _filters(ticker, form)
    if _matching_chunk_count(where, params) == 0:
        return []
    vector = embed_texts([query])[0]
    sql = f"""
        SELECT
            chunks.id AS chunk_id,
            chunks.content,
            chunks.section,
            filings.ticker,
            filings.form,
            filings.filed,
            chunks.embedding <=> %s::vector AS score
        FROM chunks
        JOIN filings ON filings.id = chunks.filing_id
        WHERE chunks.embedding IS NOT NULL{where}
        ORDER BY score ASC
        LIMIT %s;
    """
    with get_connection() as conn:
        rows = conn.execute(sql, [vector, *params, k]).fetchall()
    return [_row_to_result(row) for row in rows]


def _matching_chunk_count(where: str, params: list[Any]) -> int:
    """Count chunks with an embedding that match the filter clause.

    The where fragment and params come from _filters. Returns 0 when
    the count query yields no row.
    """
    sql = f"""
        SELECT COUNT(*) AS count
        FROM chunks
        JOIN filings ON filings.id = chunks.filing_id
        WHERE chunks.embedding IS NOT NULL{where};
    """
    with get_connection() as conn:
        row = conn.execute(sql, params).fetchone()
    return int(row["count"] if row else 0)


def _filters(ticker: str | None, form: str | None) -> tuple[str, list[Any]]:
    """Build the optional ticker and form filter for the dense queries.

    Each value that is set becomes one equality clause, with the
    value uppercased before it is added to the params. Returns an empty fragment
    and no params when neither filter is set, otherwise a fragment
    starting with AND plus the params in clause order.
    """
    clauses: list[str] = []
    params: list[Any] = []
    if ticker:
        clauses.append("filings.ticker = %s")
        params.append(ticker.upper())
    if form:
        clauses.append("filings.form = %s")
        params.append(form.upper())
    if not clauses:
        return "", params
    return " AND " + " AND ".join(clauses), params


def _row_to_result(row: dict[str, Any]) -> SearchResult:
    """Convert one dense query row into a SearchResult.

    The chunk id and score are coerced to int and float, the content,
    ticker, and form to str, and the section and filed values pass
    through as the query returned them.
    """
    return SearchResult(
        chunk_id=int(row["chunk_id"]),
        content=str(row["content"]),
        section=row["section"],
        ticker=str(row["ticker"]),
        form=str(row["form"]),
        filed=row["filed"],
        score=float(row["score"]),
    )

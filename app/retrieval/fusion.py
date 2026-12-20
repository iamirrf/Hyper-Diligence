"""Reciprocal rank fusion: combine ranked lists by rank, not by score."""

from dataclasses import replace

from app.retrieval.types import SearchResult


def rrf(result_lists: list[list[SearchResult]], k: int = 60) -> list[SearchResult]:
    """Fuse ranked lists into one ranking by reciprocal rank.

    Each list contributes 1 / (k + rank) per result, with ranks starting
    at 1, so a result ranked near the top of any list scores well without
    the raw scores of different retrievers ever being compared. The
    constant k softens the gap between adjacent ranks. A chunk that
    appears in several lists keeps the first copy seen, with its score
    replaced by the fused total, and ties break by that first seen order
    so the output is stable.
    """
    scores: dict[int, float] = {}
    first_seen: dict[int, SearchResult] = {}
    order: dict[int, int] = {}
    next_order = 0

    for results in result_lists:
        for rank, result in enumerate(results, start=1):
            if result.chunk_id not in first_seen:
                first_seen[result.chunk_id] = result
                order[result.chunk_id] = next_order
                next_order += 1
            scores[result.chunk_id] = scores.get(result.chunk_id, 0.0) + 1.0 / (k + rank)

    ranked_ids = sorted(scores, key=lambda chunk_id: (-scores[chunk_id], order[chunk_id]))
    return [replace(first_seen[chunk_id], score=scores[chunk_id]) for chunk_id in ranked_ids]

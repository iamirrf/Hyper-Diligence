"""Optional cross-encoder re-ranking of fused candidates (off by default; see docs/EVALUATION.md)."""

from dataclasses import replace
from functools import lru_cache
import logging
from threading import Lock

from sentence_transformers import CrossEncoder

from app.retrieval.types import SearchResult

logger = logging.getLogger(__name__)
_MODEL_LOCK = Lock()


def rerank(query: str, candidates: list[SearchResult], top_n: int = 5) -> list[SearchResult]:
    """Re-rank fused candidates with the cross-encoder, best first.

    Returns at most top_n candidates, each keeping its fields with the
    score replaced by the model score. An empty candidate list returns
    empty without loading the model. Any model failure, including a
    score list whose length does not match the candidates, falls back
    to the first top_n candidates in their incoming hybrid order
    instead of raising, so a broken re-ranker never breaks retrieval.
    """
    if not candidates:
        return []
    with _MODEL_LOCK:
        try:
            scores = _model().predict(
                [(query, candidate.content) for candidate in candidates],
                show_progress_bar=False,
            )
        except Exception as exc:
            logger.warning("rerank_failed_returning_hybrid", extra={"error": str(exc), "error_type": type(exc).__name__})
            return candidates[:top_n]
    # Pairing scores with candidates stays guarded: a model that returns
    # the wrong number of scores raises on the strict zip, and that
    # failure should take the same hybrid fallback as a predict failure
    # instead of escaping to the caller.
    try:
        scored = [replace(candidate, score=float(score)) for candidate, score in zip(candidates, scores, strict=True)]
    except Exception as exc:
        logger.warning("rerank_failed_returning_hybrid", extra={"error": str(exc), "error_type": type(exc).__name__})
        return candidates[:top_n]
    return sorted(scored, key=lambda result: result.score, reverse=True)[:top_n]


@lru_cache
def _model() -> CrossEncoder:
    """Load the cross-encoder once per process and cache it.

    Loading is lazy: the model is only built on the first rerank call
    that has candidates, and every later call reuses the same instance.
    """
    return CrossEncoder("cross-encoder/ms-marco-MiniLM-L-6-v2")

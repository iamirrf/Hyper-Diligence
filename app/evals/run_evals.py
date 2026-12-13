"""Retrieval evals: recall, MRR, latency, and a paired bootstrap for the re-ranker.

Gold labels are verbatim quotes, not database row ids. Row ids change on every
re-ingest (local, EC2, Azure), so a quote-keyed label is the only kind that
survives moving the corpus. Every chunk of the labelled ticker/form that
contains the quote counts as relevant; overlapping chunks make that common.
"""

import argparse
import json
import math
import random
import re
import statistics
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

GOLDSET_PATH = Path("app/evals/goldset.jsonl")
README_PATH = Path("README.md")
LAST_RESULTS_PATH = Path("data/evals_last.json")
PACKAGED_RESULTS_PATH = Path(__file__).with_name("results.json")
MODES = ["dense", "bm25", "hybrid", "hybrid_rerank"]
BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_SEED = 7
_WS = re.compile(r"\s+")

GoldIds = set[int] | int


@dataclass(frozen=True)
class Metrics:
    recall_at_5: float
    recall_at_10: float
    mrr: float


@dataclass(frozen=True)
class Latency:
    p50_ms: float
    p95_ms: float


def _as_set(gold: GoldIds) -> set[int]:
    return {gold} if isinstance(gold, int) else gold


def recall_at_k(ranked_ids: list[int], gold_id: GoldIds, k: int) -> float:
    gold = _as_set(gold_id)
    return 1.0 if any(chunk_id in gold for chunk_id in ranked_ids[:k]) else 0.0


def reciprocal_rank(ranked_ids: list[int], gold_id: GoldIds) -> float:
    gold = _as_set(gold_id)
    for rank, chunk_id in enumerate(ranked_ids, start=1):
        if chunk_id in gold:
            return 1.0 / rank
    return 0.0


def compute_metrics(gold_ids: list[GoldIds], ranked_results: list[list[int]]) -> Metrics:
    if len(gold_ids) != len(ranked_results):
        raise ValueError("gold_ids and ranked_results must have the same length")
    if not gold_ids:
        return Metrics(recall_at_5=0.0, recall_at_10=0.0, mrr=0.0)
    total = len(gold_ids)
    pairs = list(zip(gold_ids, ranked_results, strict=True))
    return Metrics(
        recall_at_5=sum(recall_at_k(ids, gold, 5) for gold, ids in pairs) / total,
        recall_at_10=sum(recall_at_k(ids, gold, 10) for gold, ids in pairs) / total,
        mrr=sum(reciprocal_rank(ids, gold) for gold, ids in pairs) / total,
    )


def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile: no interpolation, so small samples are not over-smoothed."""

    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(pct / 100 * len(ordered)) - 1))
    return ordered[index]


def paired_bootstrap(
    baseline: list[float],
    treatment: list[float],
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> dict[str, float]:
    """95% CI for mean(treatment - baseline), resampling questions with replacement.

    Paired because both systems answer the same questions; that removes
    question difficulty from the variance.
    """

    if len(baseline) != len(treatment) or not baseline:
        raise ValueError("paired_bootstrap needs two equal, non-empty lists")
    diffs = [t - b for b, t in zip(baseline, treatment, strict=True)]
    rng = random.Random(seed)
    n = len(diffs)
    means = sorted(sum(diffs[rng.randrange(n)] for _ in range(n)) / n for _ in range(resamples))
    return {
        "delta": sum(diffs) / n,
        "ci_low": means[int(0.025 * resamples)],
        "ci_high": means[int(0.975 * resamples) - 1],
        "wins": sum(1 for d in diffs if d > 0),
        "ties": sum(1 for d in diffs if d == 0),
        "losses": sum(1 for d in diffs if d < 0),
    }


def normalize(text: str) -> str:
    return _WS.sub(" ", text).strip().lower()


def resolve_gold_ids(goldset: list[dict[str, Any]]) -> list[set[int]]:
    """Map each quote to the chunk ids that contain it; fail loudly on a broken label."""

    from app.db import get_connection

    resolved: list[set[int]] = []
    broken: list[str] = []
    with get_connection() as conn:
        for item in goldset:
            rows = conn.execute(
                """
                SELECT chunks.id, chunks.content
                FROM chunks JOIN filings ON filings.id = chunks.filing_id
                WHERE filings.ticker = %s AND filings.form = %s;
                """,
                (item["ticker"], item["form"]),
            ).fetchall()
            quote = normalize(str(item["gold_quote"]))
            ids = {int(row["id"]) for row in rows if quote in normalize(str(row["content"]))}
            if not ids:
                broken.append(str(item["question"]))
            resolved.append(ids)
    if broken:
        raise SystemExit("Gold quotes not found in the corpus (wrong corpus or edited label):\n- " + "\n- ".join(broken))
    return resolved


def run_evals(write_readme: bool = True) -> dict[str, Any]:
    from app.retrieval.service import search

    goldset = load_goldset()
    if not goldset:
        raise SystemExit("app/evals/goldset.jsonl is empty.")
    gold_ids = resolve_gold_ids(goldset)

    # Warm-up so model loading and the BM25 build are not billed to the first query.
    for mode in MODES:
        search(str(goldset[0]["question"]), mode=mode, k=10)

    results: dict[str, Metrics] = {}
    latency: dict[str, Latency] = {}
    per_query_rr: dict[str, list[float]] = {}
    per_query_r5: dict[str, list[float]] = {}
    per_query_rank: dict[str, list[int | None]] = {}
    for mode in MODES:
        ranked_results: list[list[int]] = []
        timings: list[float] = []
        for item in goldset:
            started = time.perf_counter()
            found = search(str(item["question"]), mode=mode, k=10)
            timings.append((time.perf_counter() - started) * 1000)
            ranked_results.append([result.chunk_id for result in found])
        results[mode] = compute_metrics(list(gold_ids), ranked_results)
        latency[mode] = Latency(p50_ms=statistics.median(timings), p95_ms=percentile(timings, 95))
        per_query_rr[mode] = [reciprocal_rank(ids, gold) for gold, ids in zip(gold_ids, ranked_results, strict=True)]
        per_query_r5[mode] = [recall_at_k(ids, gold, 5) for gold, ids in zip(gold_ids, ranked_results, strict=True)]
        per_query_rank[mode] = [int(round(1 / rr)) if rr else None for rr in per_query_rr[mode]]

    comparison = {
        "baseline": "hybrid",
        "treatment": "hybrid_rerank",
        "mrr": paired_bootstrap(per_query_rr["hybrid"], per_query_rr["hybrid_rerank"]),
        "recall_at_5": paired_bootstrap(per_query_r5["hybrid"], per_query_r5["hybrid_rerank"]),
        "added_p50_ms": latency["hybrid_rerank"].p50_ms - latency["hybrid"].p50_ms,
    }
    table = format_markdown_table(results, latency, len(goldset), comparison)
    if write_readme:
        rewrite_readme(table)
    payload = {
        "table_markdown": table,
        "n_questions": len(goldset),
        "modes": {mode: {**asdict(results[mode]), **asdict(latency[mode])} for mode in MODES},
        "comparison": comparison,
        "per_query": [
            {
                "question": item["question"],
                "ticker": item["ticker"],
                "form": item["form"],
                "gold_chunks": len(gold),
                "first_relevant_rank": {mode: per_query_rank[mode][index] for mode in MODES},
            }
            for index, (item, gold) in enumerate(zip(goldset, gold_ids, strict=True))
        ],
    }
    LAST_RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    LAST_RESULTS_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    if write_readme:
        PACKAGED_RESULTS_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(table)
    return payload


def load_goldset() -> list[dict[str, Any]]:
    if not GOLDSET_PATH.exists():
        return []
    items: list[dict[str, Any]] = []
    for line in GOLDSET_PATH.read_text(encoding="utf-8").splitlines():
        if line.strip():
            items.append(json.loads(line))
    return items


def load_last_results() -> dict[str, Any]:
    if not LAST_RESULTS_PATH.exists():
        if PACKAGED_RESULTS_PATH.exists():
            return json.loads(PACKAGED_RESULTS_PATH.read_text(encoding="utf-8"))
        return {"table_markdown": "", "modes": {}}
    return json.loads(LAST_RESULTS_PATH.read_text(encoding="utf-8"))


def format_markdown_table(
    results: dict[str, Metrics],
    latency: dict[str, Latency] | None = None,
    n_questions: int | None = None,
    comparison: dict[str, Any] | None = None,
) -> str:
    lines = [
        "| Mode | Recall@5 | Recall@10 | MRR | p50 ms | p95 ms |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for mode in MODES:
        metrics = results[mode]
        lat = latency[mode] if latency else None
        p50 = f"{lat.p50_ms:.0f}" if lat else "-"
        p95 = f"{lat.p95_ms:.0f}" if lat else "-"
        lines.append(f"| {mode} | {metrics.recall_at_5:.3f} | {metrics.recall_at_10:.3f} | {metrics.mrr:.3f} | {p50} | {p95} |")
    if n_questions is not None and comparison is not None:
        mrr = comparison["mrr"]
        r5 = comparison["recall_at_5"]
        lines += [
            "",
            f"n = {n_questions} labelled questions (each keyed to a verbatim quote). Re-ranking vs. hybrid (paired bootstrap, "
            f"{BOOTSTRAP_RESAMPLES:,} resamples, 95% CI): MRR {mrr['delta']:+.3f} "
            f"[{mrr['ci_low']:+.3f}, {mrr['ci_high']:+.3f}], "
            f"first-hit rank better/same/worse on {mrr['wins']}/{mrr['ties']}/{mrr['losses']} questions; "
            f"Recall@5 {r5['delta']:+.3f} [{r5['ci_low']:+.3f}, {r5['ci_high']:+.3f}]; "
            f"cost +{comparison['added_p50_ms']:.0f} ms median latency on CPU.",
        ]
    return "\n".join(lines)


def rewrite_readme(table: str) -> None:
    if not README_PATH.exists():
        return
    readme = README_PATH.read_text(encoding="utf-8")
    start = "<!-- EVALS_START -->"
    end = "<!-- EVALS_END -->"
    before, marker, rest = readme.partition(start)
    if not marker:
        return
    _, marker_end, after = rest.partition(end)
    if not marker_end:
        return
    README_PATH.write_text(f"{before}{start}\n{table}\n{end}{after}", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--no-write",
        action="store_true",
        help="Print results only; leave README.md and the packaged results.json untouched (use in cloud jobs).",
    )
    args = parser.parse_args()
    run_evals(write_readme=not args.no_write)


if __name__ == "__main__":
    main()

from app.evals.run_evals import compute_metrics, recall_at_k, reciprocal_rank


def test_recall_and_reciprocal_rank() -> None:
    ranked = [7, 3, 9, 10]

    assert recall_at_k(ranked, gold_id=3, k=1) == 0.0
    assert recall_at_k(ranked, gold_id=3, k=2) == 1.0
    assert reciprocal_rank(ranked, gold_id=3) == 0.5
    assert reciprocal_rank(ranked, gold_id=99) == 0.0


def test_compute_metrics() -> None:
    metrics = compute_metrics(
        gold_ids=[3, 8, 9],
        ranked_results=[
            [1, 2, 3],
            [8, 2, 1],
            [1, 2, 3, 4, 5, 6, 7, 8, 9],
        ],
    )

    assert metrics.recall_at_5 == 2 / 3
    assert metrics.recall_at_10 == 1.0
    assert metrics.mrr == ((1 / 3) + 1 + (1 / 9)) / 3


def test_multiple_gold_chunks_count_first_hit() -> None:
    from app.evals.run_evals import recall_at_k, reciprocal_rank

    ranked = [5, 9, 4, 2]
    assert recall_at_k(ranked, gold_id={4, 2}, k=2) == 0.0
    assert recall_at_k(ranked, gold_id={4, 2}, k=3) == 1.0
    assert reciprocal_rank(ranked, gold_id={2, 4}) == 1 / 3


def test_paired_bootstrap_is_deterministic_and_brackets_delta() -> None:
    from app.evals.run_evals import paired_bootstrap

    baseline = [0.5, 1.0, 0.0, 0.25, 1.0, 0.5]
    treatment = [1.0, 1.0, 0.5, 0.25, 1.0, 1.0]
    first = paired_bootstrap(baseline, treatment, resamples=2000, seed=1)
    second = paired_bootstrap(baseline, treatment, resamples=2000, seed=1)

    assert first == second
    assert first["ci_low"] <= first["delta"] <= first["ci_high"]
    assert (first["wins"], first["ties"], first["losses"]) == (3, 3, 0)


def test_percentile_nearest_rank() -> None:
    from app.evals.run_evals import percentile

    values = [float(v) for v in range(1, 21)]
    assert percentile(values, 50) == 10.0
    assert percentile(values, 95) == 19.0
    assert percentile([], 95) == 0.0


def test_goldset_rows_are_quote_keyed() -> None:
    from app.evals.run_evals import load_goldset

    rows = load_goldset()
    assert len(rows) >= 30
    for row in rows:
        assert row["gold_quote"].strip() and row["question"].strip()
        assert row["ticker"] in {"AAPL", "MSFT", "NVDA", "JPM", "TSLA"}

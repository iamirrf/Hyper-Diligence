# Evaluation

## What is measured

Retrieval: does the passage that answers the question come back, and how high?

- **Test set.** [`app/evals/goldset.jsonl`](../app/evals/goldset.jsonl): 35 questions, 30 from 10-Ks and 5 from 8-K Exhibit 99.1 earnings releases.
- **Labels are quotes, not chunk ids.** Each question carries a verbatim quote from the filing. At run time the quote is located in the current chunks, so labels survive re-chunking. If a quote cannot be found, the run fails instead of silently scoring zero.
- **Provenance.** Each question records who wrote it. Most were drafted with an AI assistant and then keyed to quotes that the code verifies; the next set should be written by analysts.

## Metrics

| Metric | Meaning |
|---|---|
| Recall@k | Share of questions whose answering passage is in the top k. |
| MRR | Mean of 1 / rank of the first answering passage (0 if absent). Rewards putting it first. |
| p50 / p95 ms | Wall-clock per `search()` call after warm-up, on CPU. |

**Paired bootstrap.** To compare two modes, both run on the same questions. The questions are resampled with replacement 10,000 times, and the 2.5th and 97.5th percentiles of the per-question difference give a 95% interval. Pairing removes question difficulty from the comparison.

## Results

The current table lives in the [README](../README.md#retrieval-evals) and is rewritten by `python -m app.evals.run_evals`.

| On the same 30 10-K questions | Hybrid MRR | Re-ranker gain |
|---|---:|---:|
| Before data fixes | 0.555 | +0.128 |
| After data fixes | 0.610 | +0.005 |

On all 35 questions, the re-ranker's MRR gain is +0.023, 95% CI [-0.101, +0.146], at +360 ms per query. **Decision: hybrid is the default.**

## What changed the result

The data fixes, not the model:

1. **Section labels.** Cross-references in sentences ("see Item 1A. Risk Factors") and table-of-contents rows were read as headings, so NVIDIA's MD&A was labelled as risk factors. A heading is now a block that starts with "Item N.", and table rows are skipped.
2. **Missing text.** Earnings figures live in 8-K Exhibit 99.1, which was not fetched. It is now.
3. **Split words.** Styled fragments of one word (common in inline XBRL) were joined with spaces. Cell text is now extracted without inserting them.
4. **Duplicates.** The same paragraph repeated across fiscal years was deduplicated.

Dense-only retrieval got worse after the cleanup (0.431 to 0.317 on the same 30): BM25 carries most of the hybrid result on filings, where exact terms matter.

## Limits

- 35 questions can detect a large difference, not a small one; that is why intervals are reported.
- Retrieval is measured; the faithfulness of generated answers is not yet scored automatically.
- Latency is on CPU. A GPU would change the re-ranker's cost, not its accuracy gain.

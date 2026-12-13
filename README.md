# Hyper-Diligence

Ask questions across SEC filings and get answers that cite the filing, section and date.

**Live:** [https://ca-hyperdiligence-api.wonderfulbeach-ac84af10.northcentralus.azurecontainerapps.io](https://ca-hyperdiligence-api.wonderfulbeach-ac84af10.northcentralus.azurecontainerapps.io)

| Doc | What's in it |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | Module map and the design decisions behind it |
| [Evaluation](docs/EVALUATION.md) | Test set, metrics, paired bootstrap, and what changed the result |
| [Data](docs/DATA.md) | Pinned corpus, PySpark curation, red-flag rules and thresholds |
| [Operations](docs/OPERATIONS.md) | Azure resources, deploy, runbook, and the move from AWS |

Two pipelines feed one Postgres database:

- **Text.** 10-Ks and 8-K earnings releases (Exhibit 99.x) from EDGAR, pinned by accession. Parsed into real Item sections, chunked, embedded (MiniLM, 384-d) into pgvector, and searched with hybrid retrieval (BM25 + dense, reciprocal rank fusion). Azure OpenAI answers with tool calls and inline citations.
- **Numbers.** XBRL company facts → **PySpark** (explode, window dedupe keeping both the first-reported and the latest value) → Parquet → **pandas** red-flag checks: restatements, balance-sheet integrity, cash conversion, revenue swings, leverage. Each flag links to its EDGAR filing.

```mermaid
flowchart LR
    EDGAR[SEC EDGAR] --> Text[Filings: 10-K, 8-K Ex. 99]
    EDGAR --> Facts[XBRL company facts]
    Text --> Parse[Item sections · dedupe · chunks]
    Parse --> PG[(Postgres + pgvector)]
    Facts --> Spark[PySpark curate] --> Parquet --> Checks[pandas checks] --> PG
    PG --> Search[Hybrid retrieval] --> Agent[Tool-calling agent] --> API[FastAPI + UI]
    Text --> Blob[Blob: raw filings]
```

## Retrieval evals

<!-- EVALS_START -->
| Mode | Recall@5 | Recall@10 | MRR | p50 ms | p95 ms |
|---|---:|---:|---:|---:|---:|
| dense | 0.543 | 0.714 | 0.377 | 15 | 54 |
| bm25 | 0.771 | 0.857 | 0.593 | 2 | 4 |
| hybrid | 0.800 | 0.914 | 0.647 | 18 | 53 |
| hybrid_rerank | 0.771 | 0.857 | 0.670 | 378 | 421 |

n = 35 labelled questions (each keyed to a verbatim quote). Re-ranking vs. hybrid (paired bootstrap, 10,000 resamples, 95% CI): MRR +0.023 [-0.101, +0.146], first-hit rank better/same/worse on 9/18/8 questions; Recall@5 -0.029 [-0.171, +0.114]; cost +360 ms median latency on CPU.
<!-- EVALS_END -->

- **Corpus.** 19 filings pinned in [`app/ingest/corpus_manifest.json`](app/ingest/corpus_manifest.json): two 10-Ks and two earnings 8-Ks per ticker (JPMorgan has one 10-K; its filing volume pushes the older one out of EDGAR's "recent" window).
- **Labels.** [`app/evals/goldset.jsonl`](app/evals/goldset.jsonl): 35 questions (30 from 10-Ks, 5 from 8-K Exhibit 99.1), each keyed to a verbatim quote, so labels survive re-ingestion. The `provenance` field records who wrote each question.
- **Finding.** On the same 30 10-K questions, cleaning the data (real section labels, split-word repair, exhibit text, cross-year dedupe) moved hybrid MRR from 0.555 to 0.610, and the cross-encoder's gain shrank from +0.128 to +0.005: it had mostly been compensating for messy chunks. On the full 35 it adds +0.023 with a CI that spans zero, at +360 ms per query, so hybrid is the default and re-ranking is opt-in (`RETRIEVAL_MODE`). Dense-only retrieval got worse after the cleanup (0.431 to 0.317 on the same 30); BM25 carries most of the hybrid result on filings.
- **Latency** is wall-clock per `search()` on a laptop CPU after warm-up.

Reproduce: `python -m app.evals.run_evals` (`--no-write` to only print).

## Financial red flags

`python -m app.financials.run` fetches XBRL company facts, curates them with PySpark, and loads metrics and flags into Postgres. Current output on the five tickers: 156,708 raw facts → 82,976 curated values (3,819 restated at least once) → 11 flags. Example: Tesla's Q1 2024 net income was first filed as $1.13B and restated to $1.39B (+23.1%) a year later.

Rules worth knowing: proxy statements are excluded (they re-tag numbers), stock-split adjustments are not restatements, cash-conversion checks skip banks (SIC 6000–6799), and checks look back five fiscal years.

## Run locally

1. `cp .env.example .env`; keep `EMBEDDING_PROVIDER=local`, `CHAT_PROVIDER=extractive`, `STORAGE_PROVIDER=none` for the free path.
2. `docker compose up -d db`, then `python -m app.db --init`.
3. `python -m app.ingest.pipeline --manifest app/ingest/corpus_manifest.json`
4. `python -m app.financials.run` (needs Java 17 for Spark).
5. `uvicorn app.main:app --reload` → http://localhost:8000 (API docs at `/docs`).

Tests: `pytest -q` (the Spark test skips without Java).

## Azure

Terraform in [`infra/`](infra/); one command: `scripts/azure_deploy.sh`.

- **Compute:** Container Apps (API, plus `ingest` and `evals` jobs); image built in ACR with `az acr build`.
- **Data:** PostgreSQL Flexible Server B1ms + pgvector; raw filings in Blob Storage.
- **AI:** Azure OpenAI `gpt-4.1-mini`, Standard (regional) deployment, local auth disabled.
- **Security:** one user-assigned managed identity for registry pull, Blob, Key Vault and OpenAI. No keys or passwords in the app; the database URL lives in Key Vault.
- **Cost:** budget alerts at 30/60/80% of $200; teardown with `scripts/azure_teardown.sh` before 2027-03-01.

Not done: private networking, sign-in, CI/CD to Azure (deploys run from the script), Content Safety.

The earlier AWS target (EC2 + S3) remains as a manual workflow in `.github/workflows/deploy.yml`; [Operations](docs/OPERATIONS.md#from-aws-to-azure) covers the move and what broke on the way.

## UI

Static HTML, CSS and JavaScript in [`app/ui/`](app/ui/), served by FastAPI; no build step. Glass (backdrop blur) is used only on floating chrome: the top bar, the question bar and the source drawer. Content sits on quiet surfaces with hairline edges, one blue accent marks what is interactive or cited, and severity colours appear only where severity is shown. It honours reduced motion and reduced transparency.

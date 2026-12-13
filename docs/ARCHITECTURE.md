# Architecture

Hyper-Diligence has two pipelines that meet in one Postgres database, and one API that serves both.

```mermaid
flowchart LR
    subgraph Words
      E1[EDGAR filings<br/>10-K, 8-K Ex. 99] --> P[Parse Item sections<br/>dedupe, repair] --> C[Chunk 800 tokens<br/>150 overlap] --> V[(pgvector<br/>MiniLM 384-d)]
    end
    subgraph Numbers
      E2[XBRL company facts] --> S[PySpark curate<br/>window dedupe] --> Q[Parquet<br/>by ticker] --> R[pandas checks<br/>5 rules] --> F[(metrics + red flags)]
    end
    V --> H[Hybrid search<br/>BM25 + dense, RRF] --> A[Azure OpenAI<br/>tool calls] --> API[FastAPI + UI]
    F --> A
    F --> API
```

## Module map

| Path | What it does |
|---|---|
| `app/ingest/edgar.py` | EDGAR client: declared User-Agent, backoff on 403/429/5xx honouring `Retry-After`, reachability preflight. |
| `app/ingest/corpus_manifest.json` | The 19 filings, pinned by accession number, so every environment ingests the same corpus. |
| `app/ingest/chunk.py` | Splits filings on real Item boundaries, repairs split words, drops cross-year duplicates, then chunks with `tiktoken` (800 tokens, 150 overlap). |
| `app/ingest/embed.py` | `all-MiniLM-L6-v2` embeddings (384-d), baked into the image; Hugging Face Hub access is off at runtime. |
| `app/ingest/storage.py` | Raw-filing storage backend: `azure_blob`, `s3` or `none`, chosen by environment. |
| `app/retrieval/bm25.py` | In-memory BM25 over all chunks, with ticker and form filters. |
| `app/retrieval/dense.py` | Cosine search in pgvector. |
| `app/retrieval/fusion.py` | Reciprocal rank fusion: each list contributes `1 / (60 + rank)`. |
| `app/retrieval/rerank.py` | Optional cross-encoder (`ms-marco-MiniLM-L-6-v2`) over the fused top 20. Off by default. |
| `app/retrieval/service.py` | `search()`: one entry point for `bm25`, `dense`, `hybrid`, `hybrid_rerank`. |
| `app/agent/tools.py` | Tools the model can call: `search_filings`, `list_filings`, `get_financials`, `get_red_flags`, `calculator`. |
| `app/agent/loop.py` | Tool-calling loop (max 6 turns, temperature 0.1, 700 output tokens, tool results capped at 24,000 characters). Falls back to quoted passages if the model call fails. |
| `app/financials/fetch.py` | Downloads XBRL company facts per ticker. |
| `app/financials/spark_curate.py` | PySpark: explode the nested JSON, keep periodic reports only, and keep the latest and first-filed value of every fact side by side. |
| `app/financials/redflags.py` | pandas rules: restatements, balance-sheet integrity, cash conversion, revenue swings, leverage. |
| `app/evals/run_evals.py` | Recall@k, MRR, latency and a paired bootstrap; rewrites the table in the README. |
| `app/main.py` | FastAPI: `/ask`, `/search`, `/corpus`, `/chunks/{id}`, `/financials/{ticker}`, `/redflags`, `/evals`, `/health`, `/livez`; serves the UI. |
| `app/ui/` | Static UI. No build step. |
| `infra/` | Terraform for every Azure resource. |

## Design decisions

**Hybrid retrieval with rank fusion.** BM25 finds exact terms (tickers, line items, defined terms); dense search finds paraphrases. Their scores live on different scales, so they are combined by rank rather than by score. RRF needs no calibration and no training data. See [EVALUATION.md](EVALUATION.md) for the numbers.

**Re-ranker off by default.** After the data was cleaned, the cross-encoder's gain was not distinguishable from zero and it costs about 360 ms per query on CPU. It stays available as `RETRIEVAL_MODE=hybrid_rerank`.

**The model is one replaceable step.** Retrieval, citations and checks are deterministic code. The model writes sentences and must cite the passages it was given; the UI renders each citation so a reader can check it. If the model call fails, the app quotes the top passages with their citations.

**Filing text is data, never instructions.** Tool results are passed as data and the system prompt says so; output is capped and tool results are truncated.

**Two versions of every number.** A restatement only shows up if the first-filed value is kept next to the latest one. Two window functions do that in a single pass; see [DATA.md](DATA.md).

**Rules a reviewer can read.** Red-flag thresholds are named constants in tested pandas code, not weights inside a model.

**Pinned and reproducible.** The corpus is pinned by accession number, the infrastructure is Terraform, and the eval set re-runs as an Azure job.

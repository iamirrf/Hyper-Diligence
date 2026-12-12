# Hyper-Diligence

## What & Why

Hyper-Diligence is a retrieval-augmented due-diligence analyst over SEC filings. It ingests recent 10-Ks and 8-K earnings releases from EDGAR, stores raw filings in S3, chunks and embeds passages into pgvector, retrieves with local sentence-transformers embeddings plus BM25, reranks with a CPU cross-encoder, and answers with inline filing citations. The default path is free to run locally; OpenAI can be re-enabled later as an optional provider.

## Architecture

```mermaid
flowchart LR
    EDGAR[SEC EDGAR] --> Ingest[Ingest Pipeline]
    Ingest --> S3[S3 Raw Filings]
    Ingest --> PG[(PostgreSQL + pgvector)]
    PG --> Retrieval[Hybrid Retrieval]
    Retrieval --> Rerank[Cross-Encoder Rerank]
    Rerank --> Agent[Tool-Calling Agent]
    Agent --> API[FastAPI]
```

## Retrieval Evals

<!-- EVALS_START -->
| Mode | Recall@5 | Recall@10 | MRR | p50 ms | p95 ms |
|---|---:|---:|---:|---:|---:|
| dense | 0.600 | 0.633 | 0.431 | 29 | 79 |
| bm25 | 0.767 | 0.800 | 0.582 | 2 | 4 |
| hybrid | 0.767 | 0.833 | 0.555 | 17 | 22 |
| hybrid_rerank | 0.767 | 0.800 | 0.683 | 346 | 388 |

n = 30 hand-labelled questions. Re-ranking vs. hybrid (paired bootstrap, 10,000 resamples, 95% CI): MRR +0.128 [-0.017, +0.277], first-hit rank better/same/worse on 10/13/7 questions; Recall@5 +0.000 [-0.133, +0.133]; cost +328 ms median latency on CPU.
<!-- EVALS_END -->

How to read this:

- **Corpus.** 19 filings pinned in [`app/ingest/corpus_manifest.json`](app/ingest/corpus_manifest.json) (two 10-Ks and two earnings 8-Ks per ticker; JPMorgan has one 10-K because its filing volume pushes the older one out of EDGAR's "recent" window). Pinning keeps the corpus identical across local, EC2 and Azure runs.
- **Labels.** [`app/evals/goldset.jsonl`](app/evals/goldset.jsonl) has 30 questions, six per company, each keyed to a verbatim quote from a 10-K. Any chunk containing the quote counts as relevant, so labels survive re-ingestion. The `provenance` field records how each question was made.
- **Latency** is wall-clock per `search()` call on a laptop CPU after warm-up, including the query embedding and database round-trip.
- **What it shows.** The cross-encoder mostly reorders: it lifts MRR but not Recall@5, and on 30 questions the MRR gain's confidence interval still includes zero. Dense retrieval alone is the weakest mode on these filings; BM25 carries much of the hybrid result.
- **Known gap.** 8-K primary documents are cover pages; the earnings numbers live in Exhibit 99.1, which the pipeline does not fetch yet, so the eval set covers 10-Ks only.

Reproduce: `python -m app.evals.run_evals` (rewrites this table and `app/evals/results.json`; add `--no-write` to only print).

## Example Q&A

Q: What risks does Apple flag around supply chain concentration?

A: Such events can make it difficult or impossible for Apple to manufacture and deliver products, create supply and manufacturing delays and inefficiencies, slow services, increase costs, and negatively affect demand [AAPL 10-K 2025-10-31 §Item 1A.]. Apple also notes potential impacts on supply chain, rare earths and other raw materials, components, pricing, and gross margin [AAPL 10-K 2025-10-31 §Item 7.].

Q: What credit risks does JPMorganChase list?

A: JPMorganChase cites adverse changes in the financial condition of clients, customers, counterparties, central counterparties and other market participants, potential losses from collateral value declines, and concentrations of credit risk [JPM 10-K 2026-02-13 §Item 1A.].

## Quickstart

1. Copy `.env.example` to `.env` and fill in `S3_BUCKET` plus AWS credentials. Leave `EMBEDDING_PROVIDER=local` and `CHAT_PROVIDER=extractive` for the free local path.
2. Start Postgres: `docker compose up -d db`.
3. Initialize the schema: `python -m app.db --init`. Use `python -m app.db --reset` after changing embedding dimensions.
4. Check credentials: `python -m app.preflight`.
5. Start the API: `uvicorn app.main:app --reload`.
6. Open the workbench at `http://localhost:8000/`. API docs remain available at `/docs`.
7. Ingest the pinned corpus: `python -m app.ingest.pipeline --manifest app/ingest/corpus_manifest.json` (or `--tickers AAPL MSFT NVDA JPM TSLA` for whatever is latest today; `--write-manifest PATH` re-pins). Set `STORAGE_PROVIDER=none` to skip the raw-filing archive locally.
8. Search: `curl "http://localhost:8000/search?q=Apple%20services%20segment%20growth"`.
9. Ask: `curl -X POST http://localhost:8000/ask -H "Content-Type: application/json" -d '{"question":"What risks does Apple flag around supply chain concentration?"}'`.

## Azure Deployment (minimum version)

Runs on Azure Container Apps (1 vCPU / 2 GiB, one replica) with PostgreSQL Flexible Server B1ms + pgvector, raw filings in Blob Storage, the image in Azure Container Registry, and the database URL in Key Vault. Everything authenticates with a user-assigned managed identity: no account keys or registry passwords. Terraform lives in [`infra/`](infra/).

1. `az login` (startup-credit subscription), then `cp infra/prod.tfvars.example infra/prod.tfvars` and fill it in.
2. `scripts/azure_deploy.sh`: builds the image in ACR, applies Terraform in stages, ingests the pinned corpus from EDGAR, and waits for `/health`.
3. Parity check: start the `evals` job; its log prints the same table as above, computed in Azure.
4. Teardown before the credit expires: `scripts/azure_teardown.sh`.

Not yet on Azure: Azure OpenAI answer generation, Content Safety, sign-in, and GitHub Actions deploys. Answers are extractive (quoted passages with citations), as in the local default.

## AWS Deployment

The deploy workflow targets a free-tier-sized EC2 `t3.micro` with Docker Compose. The public demo must use an Elastic IP, not the instance's ephemeral public IP. Allocate or reuse the address with `AWS_REGION=us-east-1 EC2_INSTANCE_ID=<instance-id> scripts/ensure_elastic_ip.sh`, then set GitHub Actions secrets `EC2_HOST` to the printed public IP and `EC2_EIP_ALLOCATION_ID` to the printed allocation ID. Also configure `EC2_USER`, `EC2_SSH_KEY`, and `S3_BUCKET`; optionally set `AWS_REGION`, `EDGAR_USER_AGENT`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `POSTGRES_DB`. The deploy job skips cleanly until the required secrets exist, and it fails if `EC2_HOST` is the known stale ephemeral IP `3.144.102.207`. The instance should use an IAM role with least-privilege access to the filings S3 bucket; do not store AWS access keys in the repository or workflow.

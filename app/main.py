"""FastAPI app: question answering, search, corpus, financials, red flags, evals and health endpoints, plus the static UI."""

import json
import logging
from datetime import date
from pathlib import Path
from typing import Any, Literal

import psycopg
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from openai import AuthenticationError, OpenAIError
from pydantic import BaseModel, Field

from app.config import MissingConfigurationError

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)

app = FastAPI(title="Hyper-Diligence", version="0.1.0")
UI_DIR = Path(__file__).parent / "ui"
app.mount("/ui", StaticFiles(directory=UI_DIR), name="ui")


class HealthResponse(BaseModel):
    status: str = Field(examples=["ok"])
    chunks: int = Field(ge=0)


class SearchResultResponse(BaseModel):
    chunk_id: int
    content: str
    section: str | None
    ticker: str
    form: str
    filed: date
    score: float


class AskRequest(BaseModel):
    question: str = Field(min_length=1)


class CitationResponse(BaseModel):
    chunk_id: int
    ticker: str | None
    form: str | None
    filed: str | None
    section: str | None


class ToolTraceResponse(BaseModel):
    tool: str
    args: dict[str, Any]


class AskResponse(BaseModel):
    answer: str
    citations: list[CitationResponse]
    tool_trace: list[ToolTraceResponse]
    mode: str = Field(default="extractive", description="llm | extractive | extractive-fallback")


class MetricPoint(BaseModel):
    fiscal_year: int
    value: float
    unit: str
    accn: str
    filed: date


class RedFlagResponse(BaseModel):
    ticker: str
    check: str
    severity: str
    fiscal_year: int
    title: str
    detail: str
    accn: str
    filed: date
    evidence_url: str


class FinancialsResponse(BaseModel):
    ticker: str
    metrics: dict[str, list[MetricPoint]]
    red_flags: list[RedFlagResponse]


class FilingResponse(BaseModel):
    form: str
    filed: date
    accession: str
    source_url: str
    chunks: int


class CompanyResponse(BaseModel):
    ticker: str
    filings: list[FilingResponse]
    latest_fiscal_year: int | None
    revenue: float | None
    net_income: float | None
    flags: dict[str, int]


class ChunkResponse(BaseModel):
    chunk_id: int
    ticker: str
    form: str
    filed: date
    section: str | None
    content: str
    source_url: str
    accession: str


class CorpusResponse(BaseModel):
    companies: list[CompanyResponse]
    chunks: int
    pages: int = 0
    stats: dict[str, int] = {}
    retrieval_mode: str
    chat_provider: str


class EvalResponse(BaseModel):
    table_markdown: str
    modes: dict[str, dict[str, float]]
    n_questions: int | None = None
    comparison: dict[str, Any] | None = None


class LiveResponse(BaseModel):
    status: str = Field(examples=["alive"])


@app.head("/", include_in_schema=False)
@app.get("/", include_in_schema=False)
def root() -> FileResponse:
    """Serve the static workbench page. Kept out of the API schema."""
    return FileResponse(UI_DIR / "index.html")


@app.get("/livez", response_model=LiveResponse)
def livez() -> LiveResponse:
    """Liveness without the database, so a DB blip restarts nothing."""

    return LiveResponse(status="alive")


@app.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """Readiness with the corpus size: 503 when the database cannot answer.

    Unlike /livez this one does touch the database, so an orchestrator
    can hold traffic until the corpus is actually reachable. A missing
    configuration and a database error both answer 503, with the reason
    in the detail.
    """
    from app.db import count_chunks

    try:
        chunks = count_chunks()
    except MissingConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail=f"Database request failed: {type(exc).__name__}") from exc
    return HealthResponse(status="ok", chunks=chunks)


@app.get("/search", response_model=list[SearchResultResponse])
def search_endpoint(
    q: str = Query(min_length=1),
    mode: Literal["dense", "bm25", "hybrid", "hybrid_rerank"] | None = None,
    k: int = Query(default=5, ge=1, le=20),
    ticker: str | None = None,
    form: str | None = None,
) -> list[SearchResultResponse]:
    """Search the corpus in one retrieval mode, optionally filtered.

    The mode defaults to the configured retrieval mode. A missing
    configuration and a provider failure both answer 503 rather than
    an empty list, so a caller can tell "nothing matched" apart from
    "the search never ran". A rejected API key is different: it answers
    500, because retrying will not fix a configuration problem.
    """
    from app.config import get_settings
    from app.retrieval.service import search

    try:
        results = search(q, mode=mode or get_settings().retrieval_mode, k=k, ticker=ticker, form=form)  # type: ignore[arg-type]
    except MissingConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AuthenticationError as exc:
        raise HTTPException(status_code=500, detail="OpenAI authentication failed: check the API key") from exc
    except OpenAIError as exc:
        raise HTTPException(status_code=503, detail=f"OpenAI request failed: {type(exc).__name__}") from exc
    return [SearchResultResponse(**result.__dict__) for result in results]


@app.post("/ask", response_model=AskResponse)
def ask(request: AskRequest) -> AskResponse:
    """Answer one question through the agent loop, with citations.

    The tool trace is logged before the answer goes back, so a strange
    answer can be replayed from the log. Missing configuration and
    provider failures answer 503, the same contract as /search, and a
    rejected API key answers 500 there too.
    """
    from app.agent.loop import run_agent

    try:
        result = run_agent(request.question)
    except MissingConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AuthenticationError as exc:
        raise HTTPException(status_code=500, detail="OpenAI authentication failed: check the API key") from exc
    except OpenAIError as exc:
        raise HTTPException(status_code=503, detail=f"OpenAI request failed: {type(exc).__name__}") from exc
    logger.info("agent_tool_trace %s", json.dumps(result["tool_trace"], default=str))
    return AskResponse(**result)


@app.get("/corpus", response_model=CorpusResponse)
def corpus() -> CorpusResponse:
    """Everything the workbench needs on load, in one round trip."""

    from app.config import get_settings
    from app.db import get_connection

    with get_connection() as conn:
        filings = conn.execute(
            """
            SELECT f.ticker, f.form, f.filed, f.accession, f.source_url, COUNT(c.id) AS chunks
            FROM filings f LEFT JOIN chunks c ON c.filing_id = f.id
            GROUP BY f.id ORDER BY f.ticker, f.filed DESC;
            """
        ).fetchall()
        headline = conn.execute(
            """
            SELECT DISTINCT ON (ticker, metric) ticker, metric, fiscal_year, value
            FROM financial_metrics WHERE metric IN ('revenue', 'net_income')
            ORDER BY ticker, metric, fiscal_year DESC;
            """
        ).fetchall()
        flag_counts = conn.execute("SELECT ticker, severity, COUNT(*) AS n FROM red_flags GROUP BY 1, 2;").fetchall()
        total = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(array_length(regexp_split_to_array(content, '\\s+'), 1)), 0) AS words FROM chunks;"
        ).fetchone()
        stats = {row["key"]: int(row["value"]) for row in conn.execute("SELECT key, value FROM pipeline_stats;").fetchall()}

    companies: dict[str, CompanyResponse] = {}
    for row in filings:
        company = companies.setdefault(
            row["ticker"],
            CompanyResponse(ticker=row["ticker"], filings=[], latest_fiscal_year=None, revenue=None, net_income=None, flags={}),
        )
        company.filings.append(FilingResponse(**{key: row[key] for key in ("form", "filed", "accession", "source_url", "chunks")}))
    for row in headline:
        company = companies.get(row["ticker"])
        if company:
            setattr(company, row["metric"], row["value"])
            company.latest_fiscal_year = max(company.latest_fiscal_year or 0, row["fiscal_year"])
    for row in flag_counts:
        if row["ticker"] in companies:
            companies[row["ticker"]].flags[row["severity"]] = row["n"]
    settings = get_settings()
    return CorpusResponse(
        companies=list(companies.values()),
        chunks=int(total["n"] if total else 0),
        pages=_estimated_pages(int(total["words"] if total else 0)),
        stats=stats,
        retrieval_mode=settings.retrieval_mode,
        chat_provider=settings.chat_provider,
    )


def _estimated_pages(chunk_words: int) -> int:
    """Pages of filing text behind the passages, to the nearest 50.

    Chunks are 800 tokens with a 150-token overlap, so about 650/800 of the
    summed words are unique; a printed filing page holds roughly 500 words.
    """

    return int(round(chunk_words * 650 / 800 / 500 / 50) * 50)


@app.get("/chunks/{chunk_id}", response_model=ChunkResponse)
def chunk(chunk_id: int) -> ChunkResponse:
    """The full passage behind a citation, with a link to the filing on EDGAR."""

    from app.db import get_connection

    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT c.id AS chunk_id, f.ticker, f.form, f.filed, c.section, c.content, f.source_url, f.accession
            FROM chunks c JOIN filings f ON f.id = c.filing_id WHERE c.id = %s;
            """,
            (chunk_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Chunk not found")
    return ChunkResponse(**row)


@app.get("/financials/{ticker}", response_model=FinancialsResponse)
def financials(ticker: str, years: int = Query(default=6, ge=1, le=15)) -> FinancialsResponse:
    """Yearly metrics and red flags for one ticker, oldest year first.

    A ticker with no financial rows answers 404. The red flags ride
    along in the same response so the workbench needs one round trip.
    """
    from app.agent.tools import get_financials, get_red_flags

    rows = get_financials(ticker, years=years)
    if not rows:
        raise HTTPException(status_code=404, detail=f"No financial data for {ticker.upper()}")
    metrics: dict[str, list[MetricPoint]] = {}
    for row in sorted(rows, key=lambda item: item["fiscal_year"]):
        metrics.setdefault(row["metric"], []).append(
            MetricPoint(fiscal_year=row["fiscal_year"], value=row["value"], unit=row["unit"], accn=row["accn"], filed=row["filed"])
        )
    return FinancialsResponse(
        ticker=ticker.upper(), metrics=metrics, red_flags=[RedFlagResponse(**flag) for flag in get_red_flags(ticker)]
    )


@app.get("/redflags", response_model=list[RedFlagResponse])
def red_flags(ticker: str | None = None) -> list[RedFlagResponse]:
    """Every red flag in the corpus, or only one ticker's when filtered."""
    from app.agent.tools import get_red_flags

    return [RedFlagResponse(**flag) for flag in get_red_flags(ticker)]


@app.get("/evals", response_model=EvalResponse)
def evals() -> EvalResponse:
    """The most recent eval run, loaded from its saved results.

    This reads the last completed run; it never starts a new one.
    """
    from app.evals.run_evals import load_last_results

    return EvalResponse(**load_last_results())


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)

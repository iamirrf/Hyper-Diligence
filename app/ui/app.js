"use strict";

const NAMES = {
  AAPL: "Apple",
  MSFT: "Microsoft",
  NVDA: "NVIDIA",
  JPM: "JPMorgan Chase",
  TSLA: "Tesla",
};
const MODE_LABEL = { dense: "Dense", bm25: "BM25", hybrid: "Hybrid", hybrid_rerank: "Hybrid + re-rank" };
const SECTION_NAMES = {
  "1": "Business", "1A": "Risk Factors", "1B": "Unresolved Staff Comments", "1C": "Cybersecurity", "2": "Properties",
  "3": "Legal Proceedings", "5": "Market for Equity", "7": "MD&A", "7A": "Market Risk", "8": "Financial Statements",
  "9A": "Controls and Procedures", "10": "Directors and Governance", "11": "Executive Compensation", "15": "Exhibits and Schedules",
};
function previewOf(text, max = 240) {
  const sentences = String(text).split(/(?<=[.!?])\s+/);
  const prose = sentences.find((s) => {
    const tokens = s.split(/\s+/);
    return s.length >= 60 && tokens.filter((t) => /[\d$]/.test(t)).length / tokens.length <= 0.2;
  });
  const pick = prose || String(text);
  return pick.length > max ? `${pick.slice(0, max - 1).trimEnd()}…` : pick;
}
function sectionLabel(raw) {
  const text = String(raw || "").trim().replace(/[.:]+$/, "");
  if (!text) return "—";
  const item = text.match(/^Item\s+(\d+[A-C]?)$/i);
  if (item) {
    const name = SECTION_NAMES[item[1].toUpperCase()];
    return name ? `Item ${item[1].toUpperCase()} · ${name}` : `Item ${item[1].toUpperCase()}`;
  }
  return text;
}
const STOPWORDS = new Set("apple microsoft nvidia tesla jpmorgan chase jpmorganchase fiscal year company what which when where with from that this have were does did into about their there than they them your more most over under also been being such only some many much other these those would could should while after before during".split(" "));
const CHART_METRICS = [
  ["revenue", "Revenue"],
  ["net_income", "Net income"],
  ["operating_cash_flow", "Operating cash flow"],
  ["eps_diluted", "Diluted EPS"],
];

const state = { corpus: null, filingUrls: new Map(), flags: [], flagFilter: "all", mode: "hybrid", activeTicker: null };
const $ = (selector) => document.querySelector(selector);

// ---------- helpers ----------
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

async function api(path, options = {}) {
  const response = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  if (!response.ok) {
    let detail = response.statusText;
    try { detail = (await response.json()).detail || detail; } catch (_) { /* not json */ }
    throw new Error(`${response.status} ${detail}`);
  }
  return response.json();
}

function money(value, unit = "USD") {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  if (unit === "USD/shares") return `$${value.toFixed(2)}`;
  const sign = value < 0 ? "−" : "";
  const abs = Math.abs(value);
  if (abs >= 1e12) return `${sign}$${(abs / 1e12).toFixed(2)}T`;
  if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(1)}B`;
  if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(0)}M`;
  return `${sign}$${abs.toFixed(0)}`;
}

function filingKey(ticker, form, filed) {
  return `${ticker}|${form}|${filed}`;
}

/** Tiny, safe markdown: escape first, then **bold**, bullets, and citation chips. */
function renderAnswer(text) {
  const lines = esc(text).split("\n");
  let html = "";
  let inList = false;
  for (const raw of lines) {
    const line = raw.trim();
    const bullet = /^[-•*]\s+/.test(line);
    if (bullet && !inList) { html += "<ul>"; inList = true; }
    if (!bullet && inList) { html += "</ul>"; inList = false; }
    if (!line) continue;
    const body = line
      .replace(/^[-•*]\s+/, "")
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/\[([A-Z]{2,5})\s+([^\]]{3,80}?)\]/g, (_, t, rest) => {
        const m = rest.match(/^(\S+)\s+(\d{4}-\d{2}-\d{2})/);
        const key = m ? `${t}|${m[1]}|${m[2]}` : "";
        return `<span class="cite" data-key="${key}">${t} ${rest}</span>`;
      });
    html += bullet ? `<li>${body}</li>` : `<p>${body}</p>`;
  }
  return html + (inList ? "</ul>" : "");
}

function sparkline(values, { width = 200, height = 42, stroke = "#2997ff", fill = true } = {}) {
  const clean = values.filter((v) => v !== null && v !== undefined);
  if (clean.length < 2) return `<svg viewBox="0 0 ${width} ${height}"></svg>`;
  const min = Math.min(...clean, 0);
  const max = Math.max(...clean);
  const span = max - min || 1;
  const step = width / (values.length - 1);
  const points = values.map((v, i) => [i * step, height - 4 - ((v - min) / span) * (height - 8)]);
  const path = points.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const id = `g${Math.random().toString(36).slice(2, 8)}`;
  const zeroY = height - 4 - ((0 - min) / span) * (height - 8);
  return `<svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-hidden="true">
    <defs><linearGradient id="${id}" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="${stroke}" stop-opacity=".22"/><stop offset="1" stop-color="${stroke}" stop-opacity="0"/></linearGradient></defs>
    ${min < 0 ? `<line x1="0" x2="${width}" y1="${zeroY}" y2="${zeroY}" stroke="rgba(255,255,255,.15)" stroke-dasharray="2 3"/>` : ""}
    ${fill ? `<path d="${path} L${width},${height} L0,${height} Z" fill="url(#${id})"/>` : ""}
    <path d="${path}" fill="none" stroke="${stroke}" stroke-width="1.6" vector-effect="non-scaling-stroke" stroke-linejoin="round"/>
  </svg>`;
}

// ---------- status + corpus ----------
async function loadCorpus() {
  const status = $("#status");
  try {
    const corpus = await api("/corpus");
    state.corpus = corpus;
    for (const company of corpus.companies) {
      for (const filing of company.filings) {
        state.filingUrls.set(filingKey(company.ticker, filing.form, filing.filed), filing.source_url);
      }
    }
    const filings = corpus.companies.reduce((n, c) => n + c.filings.length, 0);
    $("#hero-filings").textContent = filings;
    $("#hero-tickers").textContent = corpus.companies.map((c) => c.ticker).join(" · ");
    renderProof(corpus);
    const brain = corpus.chat_provider === "azure_openai" ? "Azure OpenAI" : corpus.chat_provider === "openai" ? "OpenAI" : "extractive";
    $("#status-text").textContent = `${corpus.chunks.toLocaleString()} passages · ${MODE_LABEL[corpus.retrieval_mode] || corpus.retrieval_mode} · ${brain}`;
    status.classList.add("live");
    state.mode = corpus.retrieval_mode in MODE_LABEL ? corpus.retrieval_mode : "hybrid";
    selectTab("#mode-select", "mode", state.mode);
    renderCompanies(corpus.companies);
  } catch (error) {
    status.classList.add("down");
    $("#status-text").textContent = "Offline";
    $("#company-grid").innerHTML = `<div class="empty">Could not reach the API (${esc(error.message)}).</div>`;
  }
}

function countUp(el, target, format) {
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduce) { el.textContent = format(target); return; }
  const started = performance.now();
  const tick = (now) => {
    const t = Math.min(1, (now - started) / 1400);
    el.textContent = format(Math.round(target * (1 - Math.pow(1 - t, 3))));
    if (t < 1) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

function renderProof(corpus) {
  const stats = corpus.stats || {};
  const flags = corpus.companies.reduce((n, c) => n + Object.values(c.flags).reduce((a, b) => a + b, 0), 0);
  const fmt = (n) => n.toLocaleString();
  if (corpus.pages) countUp($("#stat-pages"), corpus.pages, (n) => `≈${fmt(n)}`);
  if (stats.curated_values) countUp($("#stat-values"), stats.curated_values, fmt);
  if (stats.curated_values && stats.changed_values) $("#stat-changed").textContent = `1 in ${Math.round(stats.curated_values / stats.changed_values)}`;
  countUp($("#stat-flags"), flags, fmt);
}

async function renderCompanies(companies) {
  const grid = $("#company-grid");
  grid.innerHTML = companies
    .map((c) => {
      const flags = ["high", "medium", "info"].filter((s) => c.flags[s]).map((s) => `<span class="sev-${s}" title="${s} flags">${c.flags[s]}</span>`).join("");
      return `<button type="button" class="company" data-ticker="${esc(c.ticker)}" aria-pressed="false">
        <span class="flag-dots">${flags}</span>
        <span class="sym">${esc(c.ticker)}</span>
        <span class="name">${esc(NAMES[c.ticker] || c.ticker)}</span>
        <span class="figure">${money(c.revenue)}</span>
        <span class="figure-label">FY${esc(c.latest_fiscal_year ?? "")} revenue · net ${money(c.net_income)}</span>
        <span class="spark" data-spark="${esc(c.ticker)}"></span>
      </button>`;
    })
    .join("");
  grid.querySelectorAll(".company").forEach((card) => card.addEventListener("click", () => openCompany(card.dataset.ticker)));
  // Sparklines load in the background so the grid paints immediately.
  for (const c of companies) {
    api(`/financials/${c.ticker}?years=8`).then((data) => {
      const revenue = (data.metrics.revenue || []).map((p) => p.value);
      const slot = grid.querySelector(`[data-spark="${c.ticker}"]`);
      if (slot) slot.innerHTML = sparkline(revenue);
    }).catch(() => {});
  }
}

async function openCompany(ticker) {
  const detail = $("#company-detail");
  document.querySelectorAll(".company").forEach((el) => el.setAttribute("aria-pressed", String(el.dataset.ticker === ticker)));
  if (state.activeTicker === ticker && !detail.hidden) {
    detail.hidden = true;
    state.activeTicker = null;
    document.querySelectorAll(".company").forEach((el) => el.setAttribute("aria-pressed", "false"));
    return;
  }
  state.activeTicker = ticker;
  detail.hidden = false;
  detail.innerHTML = `<div class="skeleton" style="width:30%"></div><div class="skeleton"></div><div class="skeleton" style="width:80%"></div>`;
  try {
    const data = await api(`/financials/${ticker}?years=8`);
    const company = state.corpus.companies.find((c) => c.ticker === ticker);
    const charts = CHART_METRICS.map(([key, label]) => {
      const series = data.metrics[key] || [];
      if (!series.length) return "";
      const last = series[series.length - 1];
      const prev = series[series.length - 2];
      const change = prev && prev.value ? (last.value - prev.value) / Math.abs(prev.value) : null;
      const delta = change === null ? "" : `<span class="delta ${change >= 0 ? "up" : "down"}">${change >= 0 ? "▲" : "▼"} ${Math.abs(change * 100).toFixed(1)}% YoY</span>`;
      const color = key === "eps_diluted" ? "#a1a1a6" : "#2997ff";
      return `<div class="chart">
        <div class="label">${label}</div>
        <div class="value">${money(last.value, last.unit)}</div>${delta}
        ${sparkline(series.map((p) => p.value), { width: 220, height: 70, stroke: color })}
        <div class="axis"><span>FY${series[0].fiscal_year}</span><span>FY${last.fiscal_year}</span></div>
      </div>`;
    }).join("");
    const filings = (company?.filings || [])
      .map((f) => `<a href="${esc(f.source_url)}" target="_blank" rel="noreferrer">${esc(f.form)} · ${esc(f.filed)} · ${f.chunks} passages ↗</a>`)
      .join("");
    detail.innerHTML = `
      <div class="detail-head"><h3>${esc(NAMES[ticker] || ticker)}</h3><span>${esc(ticker)} · SEC XBRL, as currently reported</span></div>
      <div class="charts">${charts}</div>
      ${data.red_flags.length ? `<div class="flag-list">${data.red_flags.map(flagHtml).join("")}</div>` : `<div class="empty">No red flags from the automated checks in the last five fiscal years.</div>`}
      <p class="kicker" style="margin:22px 0 4px">Filings in the corpus</p>
      <div class="filings">${filings}</div>`;
    detail.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (error) {
    detail.innerHTML = `<div class="empty">${esc(error.message)}</div>`;
  }
}

// ---------- red flags ----------
function flagHtml(flag, index = 0) {
  return `<article class="flag" style="animation-delay:${Math.min(index, 10) * 40}ms">
    <span class="sev sev-${esc(flag.severity)}">${esc(flag.severity)}</span>
    <div><h4><span class="ticker">${esc(flag.ticker)}</span>${esc(prettyTitle(flag.title))}</h4><p>${esc(flag.detail)}</p></div>
    <a href="${esc(flag.evidence_url)}" target="_blank" rel="noreferrer">Filing ${esc(flag.accn)} ↗</a>
  </article>`;
}

const prettyTitle = (t) => String(t).replace(/\beps diluted\b/gi, "diluted EPS");
const billions = (v) => (Math.abs(v) >= 1e9 ? `${v < 0 ? "−" : ""}$${(Math.abs(v) / 1e9).toFixed(2)}B` : money(v));
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const UNIT = { T: 1e12, B: 1e9, M: 1e6 };

/** The first restatement whose detail parses becomes the featured, before-and-after card. */
function renderFeatured() {
  const box = $("#featured-flag");
  const flag = state.flags.find((f) => f.check === "restatement" && f.severity === "high");
  const m = flag && flag.detail.match(/(-?)\$([\d.]+)([TBM]) as first filed (\S+) \u2192 (-?)\$([\d.]+)([TBM]) in the (\S+) filed (\S+?)\.?$/);
  const title = flag && flag.title.match(/^Quarter ended (\d{4})-(\d{2})-\d{2}: (.+?) restated ([+-][\d.]+%)$/);
  if (!m || !title) { box.hidden = true; state.featured = null; return; }
  state.featured = flag;
  const first = Number(`${m[1]}${m[2]}`) * UNIT[m[3]];
  const latest = Number(`${m[5]}${m[6]}`) * UNIT[m[7]];
  const top = Math.max(Math.abs(first), Math.abs(latest));
  const metric = prettyTitle(title[3]).replace(/^./, (c) => c.toUpperCase());
  box.innerHTML = `
    <div class="f-head"><span class="dot" aria-hidden="true"></span><span class="ticker">${esc(flag.ticker)}</span>
      Quarter ended ${MONTHS[Number(title[2]) - 1]} ${title[1]}
      <a href="${esc(flag.evidence_url)}" target="_blank" rel="noreferrer">Filing<span class="accn"> ${esc(flag.accn)}</span> ↗</a></div>
    <h3>${esc(metric)}, restated <em>${esc(title[4])}</em></h3>
    <div class="f-row"><span class="f-lbl">As first filed<small>${esc(m[4])}</small></span>
      <span class="f-track"><span class="f-fill" data-w="${((Math.abs(first) / top) * 100).toFixed(1)}"></span></span><span class="f-val">${billions(first)}</span></div>
    <div class="f-row now"><span class="f-lbl">Same quarter, a year later<small>${esc(m[9])}</small></span>
      <span class="f-track"><span class="f-fill" data-w="100"></span></span><span class="f-val">${billions(latest)}</span></div>`;
  box.hidden = false;
  const fill = () => box.querySelectorAll(".f-fill").forEach((el) => (el.style.width = `${el.dataset.w}%`));
  const seen = new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting)) { fill(); seen.disconnect(); }
  }, { threshold: 0.4 });
  seen.observe(box);
}

async function loadFlags() {
  try {
    state.flags = await api("/redflags");
    renderFeatured();
    renderFlags();
  } catch (error) {
    $("#flag-list").innerHTML = `<div class="empty">${esc(error.message)}</div>`;
  }
}

function renderFlags() {
  const items = state.flags.filter((f) => f !== state.featured && (state.flagFilter === "all" || f.severity === state.flagFilter));
  $("#flag-list").innerHTML = items.length ? items.map(flagHtml).join("") : `<div class="empty">Nothing at this severity.</div>`;
}

// ---------- ask ----------
async function ask(question) {
  const stage = $("#answer-stage");
  const button = $("#ask-button");
  stage.hidden = false;
  button.disabled = true;
  $("#question-echo").textContent = question;
  $("#answer-mode").textContent = "thinking";
  $("#answer-mode").className = "badge";
  $("#answer-timing").textContent = "";
  $("#answer-body").innerHTML = `<div class="skeleton" style="width:92%"></div><div class="skeleton" style="width:78%"></div><div class="skeleton" style="width:85%"></div>`;
  $("#answer-trace").innerHTML = "";
  $("#evidence-list").innerHTML = "";
  $("#evidence-count").textContent = "";
  stage.scrollIntoView({ behavior: "smooth", block: "start" });
  const started = performance.now();
  const waking = setTimeout(() => {
    $("#answer-body").insertAdjacentHTML("beforeend", `<p class="waking">Waking the server. The first answer after a quiet spell takes a few seconds.</p>`);
  }, 3500);
  try {
    const result = await api("/ask", { method: "POST", body: JSON.stringify({ question }) });
    clearTimeout(waking);
    const seconds = ((performance.now() - started) / 1000).toFixed(1);
    const llm = result.mode === "llm";
    const badge = $("#answer-mode");
    badge.textContent = llm ? "generated · grounded in filings" : result.mode === "extractive-fallback" ? "quoted passages · LLM unavailable" : "quoted passages";
    badge.className = llm ? "badge" : "badge extractive";
    $("#answer-timing").textContent = `${seconds}s`;
    $("#answer-body").innerHTML = renderAnswer(result.answer);
    $("#answer-body").querySelectorAll(":scope > p, li").forEach((el, i) => (el.style.animationDelay = `${i * 90}ms`));
    $("#answer-trace").innerHTML = result.tool_trace
      .map((t) => `<li>${esc(t.tool)}<span>${esc(Object.values(t.args).filter((v) => typeof v !== "object").join(" · ").slice(0, 60))}</span></li>`)
      .join("");
    renderEvidence(result.citations);
  } catch (error) {
    clearTimeout(waking);
    $("#answer-mode").textContent = "error";
    $("#answer-body").innerHTML = `<p>${esc(error.message)}</p>`;
  } finally {
    button.disabled = false;
  }
}

async function renderEvidence(citations) {
  const list = $("#evidence-list");
  $("#evidence-count").textContent = `${citations.length} passages`;
  $("#answer-stage").classList.toggle("solo", !citations.length);
  if (!citations.length) {
    list.innerHTML = "";
    return;
  }
  list.innerHTML = citations
    .map((c, i) => `<button type="button" class="source" data-chunk="${c.chunk_id}" data-key="${esc(`${c.ticker}|${c.form}|${c.filed}`)}" style="animation-delay:${i * 50}ms">
      <span class="source-top"><span class="ticker">${esc(c.ticker)}</span>${esc(c.form)} · ${esc(c.filed)} · ${esc(sectionLabel(c.section))}</span>
      <p id="preview-${c.chunk_id}">Loading passage…</p>
    </button>`)
    .join("");
  list.querySelectorAll(".source").forEach((el) => el.addEventListener("click", () => openChunk(Number(el.dataset.chunk))));
  linkCitations();
  for (const c of citations) {
    api(`/chunks/${c.chunk_id}`).then((chunk) => {
      const preview = document.getElementById(`preview-${c.chunk_id}`);
      if (preview) preview.textContent = previewOf(chunk.content);
    }).catch(() => {});
  }
}

/** A citation chip and its evidence card light up together; clicking a chip opens the passage. */
function linkCitations() {
  const sources = [...document.querySelectorAll("#evidence-list .source")];
  const chips = [...document.querySelectorAll("#answer-body .cite")];
  const light = (key, on) => {
    if (!key) return;
    for (const el of [...sources, ...chips]) if (el.dataset.key === key) el.classList.toggle("lit", on);
  };
  for (const chip of chips) {
    const match = sources.find((el) => el.dataset.key === chip.dataset.key);
    if (!match) continue;
    chip.classList.add("linkable");
    chip.addEventListener("mouseenter", () => light(chip.dataset.key, true));
    chip.addEventListener("mouseleave", () => light(chip.dataset.key, false));
    chip.addEventListener("click", () => openChunk(Number(match.dataset.chunk)));
  }
  for (const el of sources) {
    el.addEventListener("mouseenter", () => light(el.dataset.key, true));
    el.addEventListener("mouseleave", () => light(el.dataset.key, false));
  }
}

async function openChunk(chunkId, highlight = $("#question-echo").textContent) {
  const chunk = await api(`/chunks/${chunkId}`);
  $("#drawer-meta").textContent = `${chunk.ticker} · ${chunk.form} · filed ${chunk.filed} · ${chunk.accession}`;
  $("#drawer-title").textContent = `${NAMES[chunk.ticker] || chunk.ticker} — ${sectionLabel(chunk.section)}`;
  const terms = new Set(((highlight || "").toLowerCase().match(/[a-z0-9]{4,}/g) || []).filter((t) => !STOPWORDS.has(t)));
  $("#drawer-body").innerHTML = esc(chunk.content).replace(/\b([A-Za-z0-9]{4,})\b/g, (word) => (terms.has(word.toLowerCase()) ? `<mark>${word}</mark>` : word));
  $("#drawer-link").href = chunk.source_url + textFragment(chunk.content, highlight);
  $("#drawer").hidden = false;
  document.body.style.overflow = "hidden";
}

// A text fragment (#:~:text=start,end) makes the browser scroll to and highlight the
// cited sentence on SEC.gov. Only plain sentences are used; anything else falls back
// to the bare filing URL, which still opens the right document.
function textFragment(content, highlight) {
  const terms = new Set(((highlight || "").toLowerCase().match(/[a-z0-9]{4,}/g) || []).filter((t) => !STOPWORDS.has(t)));
  const DOT = "\u2024"; // decimals like 18.6 must not end a sentence
  const text = String(content || "").replace(/\s+/g, " ").replace(/(\d)\.(\d)/g, `$1${DOT}$2`);
  const sentences = (text.match(/[A-Z][^.!?]*[.!?]/g) || [])
    .map((s) => s.trim())
    .filter((s) => /^[A-Za-z0-9 ,;:'’%$()\u2024-]+[.!?]$/.test(s))
    .filter((s) => { const n = s.split(" ").length; return n >= 6 && n <= 60; })
    .map((s) => s.replaceAll(DOT, "."));
  let best = "", bestScore = 0;
  for (const s of sentences) {
    const score = (s.toLowerCase().match(/[a-z0-9]{4,}/g) || []).filter((w) => terms.has(w)).length;
    if (score > bestScore) { best = s; bestScore = score; }
  }
  if (!best) return "";
  const enc = (t) => encodeURIComponent(t).replace(/-/g, "%2D");
  const words = best.split(" ");
  if (words.length <= 10) return `#:~:text=${enc(best)}`;
  return `#:~:text=${enc(words.slice(0, 5).join(" "))},${enc(words.slice(-4).join(" "))}`;
}

function closeDrawer() {
  $("#drawer").hidden = true;
  document.body.style.overflow = "";
}

// ---------- retrieval lab ----------
async function loadEvals() {
  try {
    const evals = await api("/evals");
    const modes = Object.entries(evals.modes);
    if (!modes.length) return;
    $("#eval-n").textContent = evals.n_questions ? `n = ${evals.n_questions}` : "";
    $("#eval-bars").innerHTML = modes
      .map(([mode, m]) => `<div class="bar-row ${mode === "hybrid" ? "best" : ""}">
        <span class="mode">${esc(MODE_LABEL[mode] || mode)}${mode === "hybrid" ? ' <span class="default-tag">default</span>' : ""}</span>
        <span class="bar-track"><span class="bar-fill" data-w="${(m.mrr * 100).toFixed(1)}"></span></span>
        <span class="num">${m.mrr.toFixed(3)}<small>${m.p50_ms !== undefined ? `${Math.round(m.p50_ms)} ms · R@5 ${m.recall_at_5.toFixed(2)}` : `R@5 ${m.recall_at_5.toFixed(2)}`}</small></span>
      </div>`)
      .join("");
    requestAnimationFrame(() => document.querySelectorAll(".bar-fill").forEach((el) => (el.style.width = `${el.dataset.w}%`)));
    const cmp = evals.comparison;
    if (cmp) {
      const mrr = cmp.mrr;
      $("#eval-summary").textContent = `${evals.n_questions} questions · 10-K + 8-K · labels keyed to verbatim quotes`;
      const sig = mrr.ci_low > 0 || mrr.ci_high < 0;
      $("#eval-footnote").innerHTML = `Re-rank vs. hybrid: MRR <strong>${mrr.delta >= 0 ? "+" : ""}${mrr.delta.toFixed(3)}</strong>, 95% CI [${mrr.ci_low.toFixed(3)}, ${mrr.ci_high.toFixed(3)}] · <strong>+${Math.round(cmp.added_p50_ms)} ms</strong>. ${sig ? "Significant." : "Not significant → hybrid is the default."}`;
    }
  } catch (error) {
    $("#eval-bars").innerHTML = `<div class="empty">${esc(error.message)}</div>`;
  }
}

async function runSearch() {
  const q = $("#search-input").value.trim();
  if (!q) return;
  const started = performance.now();
  $("#search-timing").textContent = "…";
  try {
    const results = await api(`/search?q=${encodeURIComponent(q)}&mode=${state.mode}&k=6`);
    $("#search-timing").textContent = `${Math.round(performance.now() - started)} ms round trip`;
    $("#search-results").innerHTML = results.length
      ? results.map((r, i) => `<li data-chunk="${r.chunk_id}" style="animation-delay:${i * 40}ms">
          <span class="rank">${String(i + 1).padStart(2, "0")}</span>
          <div><span class="meta">${esc(r.ticker)} · ${esc(r.form)} · ${esc(r.filed)} · ${esc(sectionLabel(r.section))}</span><p>${esc(previewOf(r.content))}</p></div>
        </li>`).join("")
      : `<li><span></span><div class="meta">No results.</div></li>`;
    $("#search-results").querySelectorAll("li[data-chunk]").forEach((li) => li.addEventListener("click", () => openChunk(Number(li.dataset.chunk), q)));
  } catch (error) {
    $("#search-timing").textContent = error.message;
  }
}

function selectTab(groupSelector, attr, value) {
  document.querySelectorAll(`${groupSelector} button`).forEach((b) => b.setAttribute("aria-selected", String(b.dataset[attr] === value)));
}

// ---------- wiring ----------
function autosize(textarea) {
  textarea.style.height = "auto";
  textarea.style.height = `${Math.min(textarea.scrollHeight, 180)}px`;
}

document.addEventListener("DOMContentLoaded", () => {
  const input = $("#question-input");
  if (window.matchMedia("(max-width: 600px)").matches) input.placeholder = "Ask the filings…";
  input.addEventListener("input", () => autosize(input));
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      $("#ask-form").requestSubmit();
    }
  });
  $("#ask-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const question = input.value.trim();
    if (question) ask(question);
  });
  $("#chips").addEventListener("click", (event) => {
    const chip = event.target.closest("button[data-q]");
    if (!chip) return;
    input.value = chip.dataset.q;
    autosize(input);
    ask(chip.dataset.q);
  });
  $("#flag-filter").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-sev]");
    if (!button) return;
    state.flagFilter = button.dataset.sev;
    selectTab("#flag-filter", "sev", state.flagFilter);
    renderFlags();
  });
  $("#mode-select").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-mode]");
    if (!button) return;
    state.mode = button.dataset.mode;
    selectTab("#mode-select", "mode", state.mode);
    runSearch();
  });
  $("#search-form").addEventListener("submit", (event) => { event.preventDefault(); runSearch(); });
  document.querySelectorAll("[data-close]").forEach((el) => el.addEventListener("click", closeDrawer));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") return closeDrawer();
    const typing = /^(INPUT|TEXTAREA)$/.test(document.activeElement?.tagName || "");
    if ((event.key === "/" && !typing) || (event.key === "k" && (event.metaKey || event.ctrlKey))) {
      event.preventDefault();
      input.focus();
      input.select();
    }
  });

  const links = new Map([...document.querySelectorAll(".nav a")].map((a) => [a.getAttribute("href").slice(1), a]));
  const spy = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      links.forEach((a, id) => a.classList.toggle("active", id === entry.target.id));
    }
  }, { rootMargin: "-45% 0px -50% 0px" });
  links.forEach((_, id) => { const el = document.getElementById(id); if (el) spy.observe(el); });

  const observer = new IntersectionObserver(
    (entries) => entries.forEach((entry) => { if (entry.isIntersecting) { entry.target.classList.add("in"); observer.unobserve(entry.target); } }),
    { threshold: 0.12 },
  );
  document.querySelectorAll(".reveal").forEach((el) => observer.observe(el));

  // Deep link: /?q=<question> fills the ask bar and asks once (the slide QR uses this).
  const shared = (new URLSearchParams(window.location.search).get("q") || "").trim().slice(0, 300);
  if (shared) {
    input.value = shared;
    autosize(input);
    ask(shared);
  }

  loadCorpus();
  loadFlags();
  loadEvals();
  runSearch();
});

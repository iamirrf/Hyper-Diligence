"""HTML filing -> sectioned, token-bounded chunks.

Structure matters for citations: a passage is only as trustworthy as the
section label next to it. So extraction keeps block boundaries (one block per
line) long enough to find real Item headings, which are blocks that *start*
with "Item N." -- not cross-references inside sentences ("see Item 1A. Risk
Factors") and not table-of-contents rows (tables are flagged and skipped).
"""

import hashlib
import re
import warnings
from dataclasses import dataclass

import tiktoken
from bs4 import BeautifulSoup, NavigableString, Tag, XMLParsedAsHTMLWarning

MAX_TOKENS = 800
OVERLAP_TOKENS = 150
MIN_TOKENS = 50
_ENCODER = tiktoken.get_encoding("cl100k_base")

# Marks a line that came from a <table>, so headings inside tables (the TOC) are ignored.
TABLE_MARK = "␟"
_BLOCK_TAGS = {
    "p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
    "section", "article", "header", "footer", "center", "blockquote", "pre", "hr",
}
_ITEM_ORDER = [
    "1", "1A", "1B", "1C", "2", "3", "4", "5", "6", "7", "7A", "8",
    "9", "9A", "9B", "9C", "10", "11", "12", "13", "14", "15", "16",
]
_ITEM_RANK = {item: rank for rank, item in enumerate(_ITEM_ORDER)}
_HEADING = re.compile(
    r"^\s*(?:PART\s+[IV]+\s*[.,:\-–—]?\s*)?ITEM\s*(\d{1,2}[A-C]?)\s*[.:\-–—]",
    re.IGNORECASE,
)
_WS = re.compile(r"\s+")
# EDGAR exhibit files open with their SGML header ("EX-99.1 2 file.htm EX-99.1").
_EXHIBIT_HEADER = re.compile(r"^EX-[\d.]+\s+\d+\s+\S+\.html?\s+(?:EX-[\d.]+\s+)?", re.IGNORECASE)
# Some filers (JPMorgan) append the whole annual report after Part IV and label
# it only with running page heads; map those so citations say "MD&A", not "Item 15.".
_ANNUAL_REPORT_HEADS = {
    "management's discussion and analysis": "MD&A",
    "consolidated financial statements": "Financial Statements",
    "notes to consolidated financial statements": "Notes to Financial Statements",
    "report of independent registered public accounting firm": "Auditor's Report",
    "glossary of terms and acronyms": "Glossary",
}


@dataclass(frozen=True)
class TextChunk:
    section: str
    chunk_index: int
    content: str
    token_count: int

    @property
    def content_hash(self) -> str:
        return content_hash(self.content)


def content_hash(text: str) -> str:
    """Whitespace/case-insensitive hash, so re-published boilerplate dedupes across years."""

    return hashlib.sha1(_WS.sub(" ", text).strip().lower().encode("utf-8")).hexdigest()


def html_to_blocks(html: str) -> str:
    """Visible filing text, one block per line; table rows prefixed with TABLE_MARK."""

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
        soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "head", "title"]):
        tag.decompose()
    for tag in soup.find_all(_is_hidden_xbrl_tag):
        tag.decompose()
    for tag in soup.find_all(_is_inline_xbrl_fact_tag):
        tag.unwrap()

    # Outermost tables only; nested ones are flattened with their parent.
    for table in [t for t in soup.find_all("table") if t.find_parent("table") is None]:
        rows = []
        for row in table.find_all("tr"):
            cells = [_inline_text(cell) for cell in row.find_all(["td", "th"])]
            cells = [cell for cell in cells if cell]
            if cells:
                rows.append(" ".join(cells))
        replacement = "\n" + "\n".join(f"{TABLE_MARK}{row}" for row in rows) + "\n" if rows else "\n"
        table.replace_with(NavigableString(replacement))

    for tag in soup.find_all(_BLOCK_TAGS):
        tag.insert_before(NavigableString("\n"))
        tag.insert_after(NavigableString("\n"))

    text = soup.get_text("")
    lines = (_WS.sub(" ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line and line != TABLE_MARK)


def html_to_text(html: str) -> str:
    """Flat visible text (used for chunk content)."""

    return _flatten(html_to_blocks(html))


def chunk_filing(form: str, html: str, exhibits: list[tuple[str, str]] | None = None) -> list[TextChunk]:
    """Chunk a filing's primary document plus any exhibits (8-K press releases live in EX-99.x)."""

    blocks = html_to_blocks(html)
    if form.upper().startswith("10-K"):
        sections = split_10k_sections(blocks)
    else:
        sections = [(form.upper(), _flatten(blocks))]
    for label, exhibit_html in exhibits or []:
        sections.append((label, _EXHIBIT_HEADER.sub("", html_to_text(exhibit_html))))

    chunks: list[TextChunk] = []
    index = 0
    for section, section_text in sections:
        for content in split_text(section_text):
            token_count = count_tokens(content)
            if token_count < MIN_TOKENS:
                continue
            chunks.append(TextChunk(section=section, chunk_index=index, content=content, token_count=token_count))
            index += 1
    return chunks


def split_10k_sections(blocks: str) -> list[tuple[str, str]]:
    """Split on real Item headings, in filing order.

    A heading must start a non-table block, and items must move forward
    (Item 7 cannot be followed by Item 1A); out-of-order hits are page headers
    or references, so they stay inside the current section.
    """

    lines = blocks.split("\n")
    starts: list[tuple[int, str]] = []
    last_rank = -1
    for line_no, line in enumerate(lines):
        if line.startswith(TABLE_MARK):
            continue
        match = _HEADING.match(line)
        if not match:
            continue
        item = match.group(1).upper()
        rank = _ITEM_RANK.get(item)
        if rank is None or rank <= last_rank:
            continue
        starts.append((line_no, f"Item {item}."))
        last_rank = rank

    if not starts:
        return [("10-K", _flatten(blocks))]
    starts.extend(_annual_report_starts(lines, after=starts[-1][0]))

    sections: list[tuple[str, str]] = []
    preamble = _flatten("\n".join(lines[: starts[0][0]]))
    if count_tokens(preamble) >= MIN_TOKENS:
        sections.append(("10-K", preamble))
    for position, (line_no, label) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
        body = _flatten("\n".join(lines[line_no:end]))
        if body:
            sections.append((label, body))
    return sections


def _annual_report_starts(lines: list[str], after: int) -> list[tuple[int, str]]:
    starts: list[tuple[int, str]] = []
    current: str | None = None
    for line_no in range(after + 1, len(lines)):
        line = lines[line_no]
        if line.startswith(TABLE_MARK):
            continue
        key = line.replace("\u2019", "'").strip().lower()
        label = _ANNUAL_REPORT_HEADS.get(key)
        if label and label != current:
            starts.append((line_no, label))
            current = label
    return starts


def split_text(text: str, max_tokens: int = MAX_TOKENS, overlap: int = OVERLAP_TOKENS) -> list[str]:
    token_ids = _ENCODER.encode(text)
    if len(token_ids) <= max_tokens:
        return [text]

    chunks: list[str] = []
    start = 0
    stride = max_tokens - overlap
    while start < len(token_ids):
        end = min(start + max_tokens, len(token_ids))
        chunk = _ENCODER.decode(token_ids[start:end]).strip()
        if chunk:
            chunks.append(chunk)
        if end == len(token_ids):
            break
        start += stride
    return chunks


def count_tokens(text: str) -> int:
    return len(_ENCODER.encode(text))


def _flatten(blocks: str) -> str:
    return _WS.sub(" ", blocks.replace(TABLE_MARK, " ")).strip()


def _inline_text(tag: Tag) -> str:
    """Cell text without inserting spaces between styled fragments of one word."""

    for br in tag.find_all("br"):
        br.replace_with(NavigableString(" "))
    for block in tag.find_all(["p", "div"]):
        block.insert_after(NavigableString(" "))
    return _WS.sub(" ", tag.get_text("")).strip()


def _is_hidden_xbrl_tag(tag: object) -> bool:
    name = getattr(tag, "name", None)
    if not isinstance(name, str):
        return False
    lowered = name.lower()
    if lowered in {"ix:header", "ix:hidden", "ix:references", "ix:resources", "xbrli:context", "xbrli:unit"}:
        return True
    style = getattr(tag, "attrs", {}).get("style", "")
    return isinstance(style, str) and "display:none" in style.replace(" ", "").lower()


def _is_inline_xbrl_fact_tag(tag: object) -> bool:
    name = getattr(tag, "name", None)
    return isinstance(name, str) and name.lower() in {"ix:nonnumeric", "ix:nonfraction", "ix:continuation"}

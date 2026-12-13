from app.ingest.chunk import count_tokens, chunk_filing, split_text


def test_split_text_respects_max_tokens_and_overlap() -> None:
    text = " ".join(f"token{i}" for i in range(1200))
    chunks = split_text(text, max_tokens=100, overlap=20)

    assert len(chunks) > 1
    assert all(count_tokens(chunk) <= 100 for chunk in chunks)
    assert any(word in chunks[0] and word in chunks[1] for word in chunks[0].split()[-30:])


def test_chunk_filing_drops_tiny_chunks() -> None:
    assert chunk_filing("8-K", "<html><body><p>too small</p></body></html>") == []


def test_html_to_text_removes_hidden_xbrl_but_keeps_visible_facts() -> None:
    html = """
    <html>
      <body>
        <ix:header>
          <ix:hidden>taxonomy noise context false 2025 FY</ix:hidden>
          <xbrli:context>more metadata</xbrli:context>
        </ix:header>
        <p>Revenue was <ix:nonfraction>100</ix:nonfraction> million.</p>
      </body>
    </html>
    """

    chunks = chunk_filing("8-K", html + (" real filing prose" * 80))
    text = " ".join(chunk.content for chunk in chunks)

    assert "taxonomy noise" not in text
    assert "more metadata" not in text
    assert "Revenue was 100 million" in text


def test_10k_sections_ignore_toc_tables_and_cross_references() -> None:
    from app.ingest.chunk import split_10k_sections, html_to_blocks

    filler = " ".join(["Plain disclosure text"] * 30)
    html = f"""
    <html><body>
      <table><tr><td>Item 1.</td><td>Business</td></tr><tr><td>Item 7.</td><td>MD&amp;A</td></tr></table>
      <p>Item 1. Business</p><p>We sell things. {filler} For more, see Item 7. Management's Discussion.</p>
      <p>Item 1A. Risk Factors</p><p>{filler}</p>
      <p>Item 7. Management's Discussion and Analysis</p><p>{filler} Refer to Item 1A. Risk Factors above.</p>
      <p>Item 1A. Risk Factors</p><p>page header repeated out of order</p>
    </body></html>
    """
    labels = [label for label, _ in split_10k_sections(html_to_blocks(html))]

    assert labels == ["Item 1.", "Item 1A.", "Item 7."]


def test_styled_fragments_do_not_split_words() -> None:
    from app.ingest.chunk import html_to_text

    html = "<p>PRINCIPAL ACCOU<span style='font-weight:bold'>NTANT</span> FEES</p><p>Next block</p>"

    assert html_to_text(html) == "PRINCIPAL ACCOUNTANT FEES Next block"


def test_8k_exhibits_become_their_own_section() -> None:
    from app.ingest.chunk import chunk_filing

    cover = "<p>" + "Item 2.02 Results of Operations. " * 20 + "</p>"
    release = "<p>" + "Revenue was a record for the quarter. " * 40 + "</p>"
    chunks = chunk_filing("8-K", cover, [("Ex. 99.1", release)])

    assert {chunk.section for chunk in chunks} == {"8-K", "Ex. 99.1"}


def test_annual_report_running_heads_relabel_after_last_item() -> None:
    from app.ingest.chunk import split_10k_sections

    filler = " ".join(["words"] * 120)
    blocks = "\n".join([
        "Item 15. Exhibits", filler,
        "Management’s discussion and analysis", filler,
        "Management’s discussion and analysis", filler,
        "Notes to consolidated financial statements", filler,
    ])

    assert [label for label, _ in split_10k_sections(blocks)] == ["Item 15.", "MD&A", "Notes to Financial Statements"]


def test_content_hash_ignores_whitespace_and_case() -> None:
    from app.ingest.chunk import content_hash

    assert content_hash("Item 2. Properties  We own\nland") == content_hash("item 2. properties we own land")


def test_exhibit_sgml_header_is_stripped() -> None:
    from app.ingest.chunk import chunk_filing

    release = "<p>EX-99.1 2 q3pr.htm EX-99.1 NVIDIA Announces Results. " + "Revenue grew strongly. " * 40 + "</p>"
    chunks = chunk_filing("8-K", "<p>cover</p>", [("Ex. 99.1", release)])

    assert chunks[0].content.startswith("NVIDIA Announces Results.")

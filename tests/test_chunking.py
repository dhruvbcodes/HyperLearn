from tutor.notes.chunking import MAX_CHARS, OVERLAP, chunk_markdown


def test_headings_become_breadcrumbs():
    chunks = chunk_markdown("# Top\nintro\n## Sub\nbody\n### Deep\nmore\n## Next\nlast\n")
    assert [(c.heading, c.content) for c in chunks] == [
        ("Top", "intro"),
        ("Top > Sub", "body"),
        ("Top > Sub > Deep", "more"),
        ("Top > Next", "last"),
    ]
    assert [c.ordinal for c in chunks] == [0, 1, 2, 3]


def test_frontmatter_is_stripped():
    chunks = chunk_markdown("---\ntitle: x\ntags: [a]\n---\n# H\ntext\n")
    assert [(c.heading, c.content) for c in chunks] == [("H", "text")]


def test_text_before_first_heading_has_empty_heading():
    assert chunk_markdown("plain intro\n# H\nx")[0].heading == ""


def test_empty_sections_skipped():
    chunks = chunk_markdown("# A\n\n# B\n\n## C\ntext\n")
    assert [c.heading for c in chunks] == ["B > C"]
    assert chunk_markdown("") == [] and chunk_markdown("---\na: 1\n---\n") == []


def test_hash_lines_in_code_fences_are_not_headings():
    text = "# Real\n```python\n# comment\nprint(1)\n```\nafter\n~~~\n## also not\n~~~\n"
    chunks = chunk_markdown(text)
    assert len(chunks) == 1 and chunks[0].heading == "Real"
    assert "# comment" in chunks[0].content and "## also not" in chunks[0].content


def test_long_section_splits_on_paragraphs_with_overlap():
    paragraphs = [f"Paragraph {i}. " + "word " * 60 for i in range(10)]
    chunks = chunk_markdown("# Long\n" + "\n\n".join(paragraphs))
    assert len(chunks) > 1
    assert all(len(c.content) <= MAX_CHARS for c in chunks)
    assert all(c.heading == "Long" for c in chunks)
    tail = chunks[0].content[-OVERLAP:].lstrip()
    assert chunks[1].content.startswith(tail[:40])


def test_giant_paragraph_hard_splits():
    chunks = chunk_markdown("# Big\n" + "x" * 5000)
    assert len(chunks) >= 4 and all(len(c.content) <= MAX_CHARS for c in chunks)
    covered = chunks[0].content + "".join(c.content[OVERLAP:] for c in chunks[1:])
    assert covered == "x" * 5000

"""Tests for pal.pdf_structure: PDF chapter detection and extraction."""
import json
from unittest.mock import MagicMock

import pytest

from agent_core.inference import CompletionResult
from pal.pdf_structure import (
    ChapterBoundary,
    build_llm_sample,
    detect_from_llm_toc,
    detect_from_toc,
    detect_from_typography,
)
from pal.pdf_structure import detect_chapters, plan_chapters, read_outline
from pal.pdf_structure import slugify


def test_slugify_lowercases_and_replaces_spaces():
    assert slugify("Agentic Design Patterns") == "agentic-design-patterns"


def test_slugify_strips_punctuation():
    assert slugify("Chapter 1: The Pattern!") == "chapter-1-the-pattern"


def test_slugify_collapses_multiple_separators():
    assert slugify("foo --- bar   baz") == "foo-bar-baz"


def test_slugify_trims_leading_trailing_hyphens():
    assert slugify("-foo-") == "foo"


def test_slugify_handles_empty_and_whitespace_only():
    assert slugify("") == "untitled"
    assert slugify("   ") == "untitled"


def _fake_page(blocks):
    """Build a fake page whose get_text("dict") returns the given blocks.

    `blocks` is a list of (size, text, bbox_y_top) tuples. Each becomes a
    single-line, single-span block in the dict shape pymupdf returns.
    """
    page = MagicMock()
    page_dict = {
        "blocks": [
            {
                "type": 0,
                "bbox": [0, bbox_y, 100, bbox_y + size + 2],
                "lines": [{
                    "spans": [{"size": size, "text": text, "font": "TestFont", "flags": 0}],
                }],
            }
            for size, text, bbox_y in blocks
        ]
    }
    page.get_text.return_value = page_dict
    return page


def _fake_doc(pages):
    doc = MagicMock()
    doc.__len__.return_value = len(pages)
    doc.__iter__.return_value = iter(pages)
    doc.__getitem__.side_effect = lambda i: pages[i]
    return doc


def test_chapter_boundary_has_title_and_start_page():
    b = ChapterBoundary(title="Introduction", start_page=2)
    assert b.title == "Introduction"
    assert b.start_page == 2


def test_detect_from_toc_returns_level_one_entries():
    doc = MagicMock()
    doc.__len__.return_value = 100
    doc.get_toc.return_value = [
        [1, "Introduction", 3],
        [2, "Background", 5],
        [1, "The First Pattern", 17],
        [2, "Example", 20],
        [1, "Conclusion", 98],
    ]
    boundaries = detect_from_toc(doc)
    assert boundaries is not None
    assert len(boundaries) == 3
    assert boundaries[0].title == "Introduction"
    assert boundaries[0].start_page == 2  # pymupdf TOC is 1-indexed, we use 0-indexed
    assert boundaries[1].title == "The First Pattern"
    assert boundaries[1].start_page == 16
    assert boundaries[2].title == "Conclusion"
    assert boundaries[2].start_page == 97


def test_detect_from_toc_returns_none_when_toc_empty():
    doc = MagicMock()
    doc.__len__.return_value = 100
    doc.get_toc.return_value = []
    assert detect_from_toc(doc) is None


def test_detect_from_toc_returns_none_when_only_one_level_one():
    doc = MagicMock()
    doc.__len__.return_value = 50
    doc.get_toc.return_value = [
        [1, "Only Chapter", 1],
        [2, "Section A", 2],
    ]
    assert detect_from_toc(doc) is None


def test_detect_from_toc_ignores_level_two_plus():
    doc = MagicMock()
    doc.__len__.return_value = 20
    doc.get_toc.return_value = [
        [2, "Subsection Before Chapter 1", 1],
        [1, "Chapter One", 3],
        [3, "Deep Subsection", 4],
        [1, "Chapter Two", 10],
    ]
    boundaries = detect_from_toc(doc)
    assert boundaries is not None
    assert [b.title for b in boundaries] == ["Chapter One", "Chapter Two"]


def test_detect_from_toc_filters_invalid_entries():
    """Malformed TOC entries (page <= 0, empty title) should be filtered
    rather than leaking into boundaries."""
    doc = MagicMock()
    doc.__len__.return_value = 100
    doc.get_toc.return_value = [
        [1, "Good One", 3],
        [1, "Broken Link", 0],       # page 0 = broken destination
        [1, "", 10],                  # empty title
        [1, "   ", 15],               # whitespace-only title
        [1, "Negative", -1],          # negative page
        [1, "Good Two", 20],
    ]
    boundaries = detect_from_toc(doc)
    assert boundaries is not None
    assert len(boundaries) == 2
    assert boundaries[0].title == "Good One"
    assert boundaries[0].start_page == 2
    assert boundaries[1].title == "Good Two"
    assert boundaries[1].start_page == 19


def test_detect_from_toc_descends_into_oversized_level_one():
    """A level-1 entry spanning >= 40 pages with >= 2 level-2 children is
    replaced by its children. Small level-1 entries are kept as-is."""
    doc = MagicMock()
    doc.__len__.return_value = 455
    doc.get_toc.return_value = [
        [1, "Foreword", 6],
        [1, "Prologue", 11],
        [1, "Part I: The Patterns", 40],       # spans 40 to 355 = 316 pages, huge
        [2, "Chapter 1: Prompt Chaining", 41],
        [2, "Chapter 2: Routing", 55],
        [2, "Chapter 3: Parallelization", 72],
        [1, "Part II: The Supplement", 356],   # spans 356 to 444 = 89 pages
        [2, "Supplement A", 360],
        [2, "Supplement B", 400],
        [1, "Glossary", 445],
        [1, "Index", 449],
    ]
    boundaries = detect_from_toc(doc)
    assert boundaries is not None
    titles = [b.title for b in boundaries]
    assert "Foreword" in titles
    assert "Prologue" in titles
    # Oversized Part I is replaced by its three chapter children.
    assert "Part I: The Patterns" not in titles
    assert "Chapter 1: Prompt Chaining" in titles
    assert "Chapter 2: Routing" in titles
    assert "Chapter 3: Parallelization" in titles
    # Oversized Part II is replaced by its two supplement children.
    assert "Part II: The Supplement" not in titles
    assert "Supplement A" in titles
    assert "Supplement B" in titles
    # Small level-1 entries stay as-is.
    assert "Glossary" in titles
    assert "Index" in titles


def test_detect_from_toc_keeps_oversized_level_one_without_children():
    """A level-1 entry spanning >= 40 pages with fewer than two level-2
    children stays as-is (no useful structure to descend into)."""
    doc = MagicMock()
    doc.__len__.return_value = 200
    doc.get_toc.return_value = [
        [1, "Preface", 5],
        [1, "Huge Monolith", 20],              # spans 20-199 = 180 pages
        # No level-2 children under Huge Monolith
        [1, "Appendix", 200],                  # spans 200-199 = actually 0 pages
    ]
    # Adjust: make it clearer - put Appendix at end of doc
    doc.get_toc.return_value = [
        [1, "Preface", 5],
        [1, "Huge Monolith", 20],
    ]
    doc.__len__.return_value = 200
    boundaries = detect_from_toc(doc)
    assert boundaries is not None
    titles = [b.title for b in boundaries]
    # Huge Monolith has no level-2 children, so it stays.
    assert "Huge Monolith" in titles
    assert "Preface" in titles


def test_detect_from_toc_keeps_small_level_one_with_children():
    """A level-1 entry smaller than 40 pages is kept even if it has
    level-2 children (we don't want every heading becoming a file)."""
    doc = MagicMock()
    doc.__len__.return_value = 150
    doc.get_toc.return_value = [
        [1, "Chapter One", 5],
        [2, "Section 1.1", 8],
        [2, "Section 1.2", 15],
        [1, "Chapter Two", 25],               # spans 25-49 = 25 pages (< 40)
        [2, "Section 2.1", 30],
        [2, "Section 2.2", 40],
        [1, "Chapter Three", 50],             # spans 50-149 = 100 pages (>= 40)
        [2, "Section 3.1", 60],
        [2, "Section 3.2", 100],
    ]
    boundaries = detect_from_toc(doc)
    assert boundaries is not None
    titles = [b.title for b in boundaries]
    # Chapters One and Two kept at level 1 because they are small.
    assert "Chapter One" in titles
    assert "Chapter Two" in titles
    assert "Section 1.1" not in titles
    assert "Section 2.1" not in titles
    # Chapter Three is big with children, so descends.
    assert "Chapter Three" not in titles
    assert "Section 3.1" in titles
    assert "Section 3.2" in titles


def test_detect_from_toc_recursive_descent():
    """Oversized level-2 within an oversized level-1 descends into level-3."""
    doc = MagicMock()
    doc.__len__.return_value = 500
    doc.get_toc.return_value = [
        [1, "Front Matter", 1],
        [1, "The Book", 10],                   # level 1: huge (490 pages)
        [2, "Chapter 1", 11],                  # level 2: 39 pages - NOT oversized
        [2, "Chapter 2: Big One", 50],         # level 2: 400 pages - oversized
        [3, "Section A", 60],
        [3, "Section B", 200],
        [3, "Section C", 300],
        [2, "Chapter 3", 450],                 # level 2: 49 pages - oversized but no level-3 children within
    ]
    boundaries = detect_from_toc(doc)
    assert boundaries is not None
    titles = [b.title for b in boundaries]
    assert "Front Matter" in titles
    assert "The Book" not in titles             # level-1 descended
    assert "Chapter 1" in titles                # level-2 stays (small)
    assert "Chapter 2: Big One" not in titles   # level-2 descended
    assert "Section A" in titles
    assert "Section B" in titles
    assert "Section C" in titles
    assert "Chapter 3" in titles                # level-2 stays (no children within its range)


def test_detect_from_typography_finds_chapters_at_large_font():
    # Three pages: each starts with a big heading then body text
    pages = [
        _fake_page([
            (18, "Introduction", 50),
            (11, "Body paragraph one.", 100),
            (11, "Body paragraph two.", 150),
        ]),
        _fake_page([
            (11, "More body text.", 50),
            (11, "Still body text.", 100),
        ]),
        _fake_page([
            (18, "The First Pattern", 50),
            (11, "Pattern body.", 100),
        ]),
    ]
    doc = _fake_doc(pages)
    boundaries = detect_from_typography(doc)
    assert boundaries is not None
    assert len(boundaries) == 2
    assert boundaries[0].title == "Introduction"
    assert boundaries[0].start_page == 0
    assert boundaries[1].title == "The First Pattern"
    assert boundaries[1].start_page == 2


def test_detect_from_typography_returns_none_when_flat_typography():
    # All body size, no candidates.
    pages = [
        _fake_page([(11, "All body.", 50), (11, "More.", 100)]),
        _fake_page([(11, "Still body.", 50)]),
    ]
    doc = _fake_doc(pages)
    assert detect_from_typography(doc) is None


def test_detect_from_typography_requires_at_least_two_candidates():
    # Only one big-font block across the whole doc.
    pages = [
        _fake_page([(18, "Only Heading", 50), (11, "Body.", 100)]),
        _fake_page([(11, "All body.", 50)]),
    ]
    doc = _fake_doc(pages)
    assert detect_from_typography(doc) is None


def test_detect_from_typography_skips_long_blocks():
    # A big-font block but longer than the 150-char ceiling should not count.
    long_text = "x" * 200
    pages = [
        _fake_page([(18, long_text, 50), (11, "Body.", 100)]),
        _fake_page([(18, "Real Heading Two", 50), (11, "Body.", 100)]),
        _fake_page([(18, "Real Heading Three", 50), (11, "Body.", 100)]),
    ]
    doc = _fake_doc(pages)
    boundaries = detect_from_typography(doc)
    assert boundaries is not None
    assert [b.title for b in boundaries] == ["Real Heading Two", "Real Heading Three"]


def test_detect_from_typography_preserves_multiline_title():
    """A chapter title that wraps across two lines within one block
    should be preserved as "line one line two", not collapsed."""
    page_one = MagicMock()
    page_one.get_text.return_value = {
        "blocks": [
            {
                "type": 0,
                "bbox": [0, 50, 100, 90],
                "lines": [
                    {"spans": [{"size": 18, "text": "Chapter One:", "font": "F", "flags": 0}]},
                    {"spans": [{"size": 18, "text": "A Beginning", "font": "F", "flags": 0}]},
                ],
            },
            {
                "type": 0,
                "bbox": [0, 100, 100, 120],
                "lines": [{"spans": [{"size": 11, "text": "Body text.", "font": "F", "flags": 0}]}],
            },
        ]
    }
    page_two = MagicMock()
    page_two.get_text.return_value = {
        "blocks": [
            {
                "type": 0,
                "bbox": [0, 50, 100, 90],
                "lines": [{"spans": [{"size": 18, "text": "Chapter Two", "font": "F", "flags": 0}]}],
            },
            {
                "type": 0,
                "bbox": [0, 100, 100, 120],
                "lines": [{"spans": [{"size": 11, "text": "Body text.", "font": "F", "flags": 0}]}],
            },
        ]
    }
    doc = _fake_doc([page_one, page_two])
    boundaries = detect_from_typography(doc)
    assert boundaries is not None
    assert len(boundaries) == 2
    assert boundaries[0].title == "Chapter One: A Beginning"
    assert boundaries[0].start_page == 0
    assert boundaries[1].title == "Chapter Two"


def test_build_llm_sample_compact_per_page():
    pages = [
        _fake_page([(14, "Front Matter", 50), (11, "Acknowledgements text.", 100)]),
        _fake_page([(18, "Introduction", 50), (11, "Welcome to the book.", 100)]),
        _fake_page([(11, "Body continues.", 50)]),
    ]
    doc = _fake_doc(pages)
    sample = build_llm_sample(doc, head_chars=40)
    # Each line has page number, leading font size, snippet.
    lines = sample.strip().splitlines()
    assert len(lines) == 3
    assert lines[0].startswith("p.1")
    assert "Front Matter" in lines[0]
    assert lines[1].startswith("p.2")
    assert "Introduction" in lines[1]
    assert lines[2].startswith("p.3")


@pytest.mark.asyncio
async def test_detect_from_llm_toc_parses_page_numbers():
    pages = [
        _fake_page([(18, "Chapter One", 50), (11, "Body.", 100)]),
        _fake_page([(11, "More body.", 50)]),
        _fake_page([(18, "Chapter Two", 50), (11, "Body.", 100)]),
    ]
    doc = _fake_doc(pages)

    class FakeInference:
        async def complete(self, messages, **kwargs):
            return CompletionResult(
                type="text",
                content=json.dumps([
                    {"page": 1, "title": "Chapter One"},
                    {"page": 3, "title": "Chapter Two"},
                ]),
            )

    boundaries = await detect_from_llm_toc(read_outline(doc), FakeInference())
    assert boundaries is not None
    assert len(boundaries) == 2
    assert boundaries[0].title == "Chapter One"
    assert boundaries[0].start_page == 0  # 1-indexed in LLM response, 0-indexed internally
    assert boundaries[1].title == "Chapter Two"
    assert boundaries[1].start_page == 2


@pytest.mark.asyncio
async def test_detect_from_llm_toc_returns_none_on_empty_response():
    pages = [_fake_page([(11, "Body.", 50)])]
    doc = _fake_doc(pages)

    class FakeInference:
        async def complete(self, messages, **kwargs):
            return CompletionResult(type="text", content="[]")

    assert await detect_from_llm_toc(read_outline(doc), FakeInference()) is None


@pytest.mark.asyncio
async def test_detect_from_llm_toc_returns_none_on_malformed_json():
    pages = [_fake_page([(11, "Body.", 50)])]
    doc = _fake_doc(pages)

    class FakeInference:
        async def complete(self, messages, **kwargs):
            return CompletionResult(type="text", content="not json at all")

    assert await detect_from_llm_toc(read_outline(doc), FakeInference()) is None


@pytest.mark.asyncio
async def test_detect_from_llm_toc_coerces_page_types():
    """Tolerate float and string pages in LLM output (1.0 and '1' both mean page 1)."""
    pages = [
        _fake_page([(18, "Chapter One", 50), (11, "Body.", 100)]),
        _fake_page([(11, "More body.", 50)]),
        _fake_page([(18, "Chapter Two", 50), (11, "Body.", 100)]),
    ]
    doc = _fake_doc(pages)

    class FakeInference:
        async def complete(self, messages, **kwargs):
            return CompletionResult(
                type="text",
                content=json.dumps([
                    {"page": 1.0, "title": "Chapter One"},
                    {"page": "3", "title": "Chapter Two"},
                ]),
            )

    boundaries = await detect_from_llm_toc(read_outline(doc), FakeInference())
    assert boundaries is not None
    assert len(boundaries) == 2
    assert boundaries[0].title == "Chapter One"
    assert boundaries[0].start_page == 0
    assert boundaries[1].title == "Chapter Two"
    assert boundaries[1].start_page == 2


@pytest.mark.asyncio
async def test_detect_from_llm_toc_rejects_bool_page():
    """bool is int in Python; reject it explicitly to avoid confusing True -> page 1."""
    pages = [_fake_page([(11, "Body.", 50)])]
    doc = _fake_doc(pages)

    class FakeInference:
        async def complete(self, messages, **kwargs):
            return CompletionResult(
                type="text",
                content=json.dumps([
                    {"page": True, "title": "A"},
                    {"page": False, "title": "B"},
                ]),
            )

    assert await detect_from_llm_toc(read_outline(doc), FakeInference()) is None


@pytest.mark.asyncio
async def test_detect_chapters_uses_toc_when_available():
    doc = MagicMock()
    doc.get_toc.return_value = [
        [1, "A", 1], [1, "B", 10], [1, "C", 20],
    ]
    doc.__len__.return_value = 30
    result = await detect_chapters(read_outline(doc), inference=None)
    assert result.method == "toc"
    assert len(result.boundaries) == 3


@pytest.mark.asyncio
async def test_detect_chapters_falls_through_to_typography():
    pages = [
        _fake_page([(18, "Intro", 50), (11, "body", 100)]),
        _fake_page([(18, "Next", 50), (11, "body", 100)]),
    ]
    doc = _fake_doc(pages)
    doc.get_toc.return_value = []
    result = await detect_chapters(read_outline(doc), inference=None)
    assert result.method == "typography"
    assert len(result.boundaries) == 2


@pytest.mark.asyncio
async def test_detect_chapters_falls_through_to_llm_when_no_typography():
    # Flat typography (no font-size transitions).
    pages = [_fake_page([(11, "body", 50)]), _fake_page([(11, "body", 50)])]
    doc = _fake_doc(pages)
    doc.get_toc.return_value = []

    class FakeInference:
        async def complete(self, messages, **kwargs):
            return CompletionResult(
                type="text",
                content=json.dumps([
                    {"page": 1, "title": "One"},
                    {"page": 2, "title": "Two"},
                ]),
            )

    result = await detect_chapters(read_outline(doc), inference=FakeInference())
    assert result.method == "llm-toc"
    assert len(result.boundaries) == 2


@pytest.mark.asyncio
async def test_detect_chapters_returns_single_file_when_all_tiers_fail():
    pages = [_fake_page([(11, "body", 50)])]
    doc = _fake_doc(pages)
    doc.get_toc.return_value = []

    class FakeInference:
        async def complete(self, messages, **kwargs):
            return CompletionResult(type="text", content="[]")

    result = await detect_chapters(read_outline(doc), inference=FakeInference())
    assert result.method == "single-file"
    assert result.boundaries == []


@pytest.mark.asyncio
async def test_detect_chapters_skips_llm_when_inference_is_none():
    pages = [_fake_page([(11, "body", 50)])]
    doc = _fake_doc(pages)
    doc.get_toc.return_value = []
    result = await detect_chapters(read_outline(doc), inference=None)
    assert result.method == "single-file"


def _plan(starts, pages, **kwargs):
    boundaries = [ChapterBoundary(title=t, start_page=p) for t, p in starts]
    return [(c.title, c.start_page, c.end_page) for c in plan_chapters(boundaries, pages, **kwargs)]


def test_each_chapter_runs_to_the_next_one():
    assert _plan([("A", 0), ("B", 5), ("C", 12)], 20) == [("A", 0, 4), ("B", 5, 11), ("C", 12, 19)]


def test_pages_before_the_first_chapter_are_kept():
    """They hold the abstract or summary, and used to be dropped silently."""
    assert _plan([("A", 2)], 10) == [("Front matter", 0, 1), ("A", 2, 9)]


def test_no_chapters_is_one_chapter_with_everything():
    assert _plan([], 7) == [("", 0, 6)]


@pytest.mark.parametrize("starts", [
    [("A", 5), ("B", 5), ("C", 8)],                # two on one page
    [("C", 8), ("A", 0), ("B", 3)],                # out of order
    [("A", 0), ("B", 20)], [("A", -3), ("B", 4)],  # not in the document
])
@pytest.mark.parametrize("min_pages", [1, 4])
def test_every_page_is_in_exactly_one_chapter(starts, min_pages):
    plan = _plan(starts, 10, min_pages=min_pages)
    assert [p for _, a, b in plan for p in range(a, b + 1)] == list(range(10))


def test_a_short_chapter_takes_in_the_next_and_keeps_both_titles():
    assert _plan([("Intro", 2), ("Method", 3), ("Results", 9)], 30, min_pages=5) == [
        ("Front matter; Intro; Method", 0, 8), ("Results", 9, 29)]


def test_chapters_listed_out_of_order_are_put_in_page_order():
    assert _plan([("C", 8), ("A", 0), ("B", 3)], 10) == [("A", 0, 2), ("B", 3, 7), ("C", 8, 9)]

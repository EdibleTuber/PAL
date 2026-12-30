"""Tests for Researcher -- search, fetch, summarize orchestration."""
import asyncio
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, patch, call

import pytest

from pal.researcher import Researcher, ResearchReport, ResearchResult, SourceResult
from agent_core.websearch import SearchResult
from agent_core.utils.fetcher import FetchResult, FetchError


@pytest.fixture
def mock_websearch():
    ws = AsyncMock()
    ws.search.return_value = [
        SearchResult(url="https://docs.python.org/asyncio", title="asyncio docs", snippet="Official docs"),
        SearchResult(url="https://realpython.com/asyncio", title="Real Python asyncio", snippet="Tutorial"),
        SearchResult(url="https://stackoverflow.com/asyncio", title="SO asyncio", snippet="Q&A"),
        SearchResult(url="https://extra.com/asyncio", title="Extra", snippet="Extra result"),
    ]
    return ws


@pytest.fixture
def mock_fetcher():
    f = AsyncMock()
    f.fetch.return_value = FetchResult(
        url="https://docs.python.org/asyncio",
        title="asyncio docs",
        text="# asyncio\n\nAsync I/O framework for Python.\n",
        content_hash="abcd1234" * 8,
        byte_size=1234,
    )
    return f


@pytest.fixture
def vault(tmp_path):
    v = tmp_path / "vault"
    v.mkdir()
    return v


@pytest.mark.asyncio
async def test_research_single_topic(mock_websearch, mock_fetcher, vault):
    """Basic single topic research gets 3 sources by default."""
    r = Researcher(mock_websearch, mock_fetcher, vault)
    report = await r.research_topic("asyncio")

    assert len(report.results) == 1
    result = report.results[0]
    assert result.topic == "asyncio"
    assert len(result.sources) == 3
    assert report.total_saved == 3


@pytest.mark.asyncio
async def test_research_respects_depth(mock_websearch, mock_fetcher, vault):
    """depth=2 only fetches 2 sources."""
    r = Researcher(mock_websearch, mock_fetcher, vault)
    report = await r.research_topic("asyncio", depth=2)

    result = report.results[0]
    assert len(result.sources) == 2
    assert mock_fetcher.fetch.call_count == 2


@pytest.mark.asyncio
async def test_research_deduplicates_urls(mock_websearch, mock_fetcher, vault):
    """Same URL from refinement not fetched twice."""
    # Initial search returns 1 result, refinement returns overlapping URL + 1 new
    mock_websearch.search.side_effect = [
        [SearchResult(url="https://a.com/page", title="A", snippet="A")],
        [
            SearchResult(url="https://a.com/page", title="A", snippet="A"),
            SearchResult(url="https://b.com/page", title="B", snippet="B"),
        ],
        [SearchResult(url="https://c.com/page", title="C", snippet="C")],
        [SearchResult(url="https://a.com/page", title="A dup", snippet="A dup")],
    ]
    r = Researcher(mock_websearch, mock_fetcher, vault)
    report = await r.research_topic("test", depth=3)

    # a.com should only be fetched once even though it appeared twice
    fetched_urls = [c.args[0] for c in mock_fetcher.fetch.call_args_list]
    assert fetched_urls.count("https://a.com/page") == 1
    # Should have fetched a.com, b.com, c.com = 3 unique total, but only need depth=3
    assert mock_fetcher.fetch.call_count <= 3


@pytest.mark.asyncio
async def test_research_refines_query_on_thin_results(mock_websearch, mock_fetcher, vault):
    """Calls search multiple times if initial results < depth."""
    mock_websearch.search.side_effect = [
        # Initial search: only 1 result
        [SearchResult(url="https://a.com/page", title="A", snippet="A")],
        # "test tutorial": 1 result
        [SearchResult(url="https://b.com/page", title="B", snippet="B")],
        # "test documentation": 1 result
        [SearchResult(url="https://c.com/page", title="C", snippet="C")],
        # "test guide": 1 result
        [SearchResult(url="https://d.com/page", title="D", snippet="D")],
    ]
    r = Researcher(mock_websearch, mock_fetcher, vault)
    report = await r.research_topic("test", depth=3)

    sources = report.results[0].sources
    assert mock_websearch.search.call_count > 1
    assert len(sources) == 3


@pytest.mark.asyncio
async def test_research_flags_topic_with_no_results(mock_websearch, mock_fetcher, vault):
    """Empty results flag the topic."""
    mock_websearch.search.return_value = []
    r = Researcher(mock_websearch, mock_fetcher, vault)
    report = await r.research_topic("obscure nonexistent topic")

    result = report.results[0]
    assert result.flagged is True
    assert "obscure nonexistent topic" in report.flagged_topics


@pytest.mark.asyncio
async def test_research_handles_fetch_failure(mock_websearch, mock_fetcher, vault):
    """FetchError doesn't crash, reports failures."""
    mock_fetcher.fetch.side_effect = FetchError("connection refused")
    r = Researcher(mock_websearch, mock_fetcher, vault)
    report = await r.research_topic("asyncio", depth=2)

    result = report.results[0]
    assert len(result.sources) == 2
    assert all(s.status == "fetch_failed" for s in result.sources)
    assert report.total_failed == 2
    assert report.total_saved == 0


@pytest.mark.asyncio
async def test_research_batch_from_list(mock_websearch, mock_fetcher, vault):
    """Multiple topics, results for each."""
    r = Researcher(mock_websearch, mock_fetcher, vault)
    report = await r.research_topics(["asyncio", "dataclasses"], depth=2)

    assert len(report.results) == 2
    assert report.results[0].topic == "asyncio"
    assert report.results[1].topic == "dataclasses"


@pytest.mark.asyncio
async def test_research_progress_callback(mock_websearch, mock_fetcher, vault):
    """on_progress is called during research."""
    progress_messages = []

    def on_progress(msg):
        progress_messages.append(msg)

    r = Researcher(mock_websearch, mock_fetcher, vault, on_progress=on_progress)
    await r.research_topic("asyncio", depth=1)

    assert len(progress_messages) > 0


@pytest.mark.asyncio
async def test_research_saves_sources(mock_websearch, mock_fetcher, vault):
    """Files actually created in sources/."""
    r = Researcher(mock_websearch, mock_fetcher, vault)
    await r.research_topic("asyncio", depth=1)

    raw_dir = vault / "sources"
    assert raw_dir.exists()
    raw_files = list(raw_dir.glob("*.md"))
    assert len(raw_files) >= 1


@pytest.mark.asyncio
async def test_research_cross_topic_dedup(mock_websearch, mock_fetcher, vault):
    """URLs fetched in topic 1 not re-fetched in topic 2."""
    mock_websearch.search.return_value = [
        SearchResult(url="https://shared.com/page", title="Shared", snippet="Shared"),
        SearchResult(url="https://unique.com/page", title="Unique", snippet="Unique"),
    ]
    r = Researcher(mock_websearch, mock_fetcher, vault)
    report = await r.research_topics(["topic1", "topic2"], depth=2)

    fetched_urls = [c.args[0] for c in mock_fetcher.fetch.call_args_list]
    assert fetched_urls.count("https://shared.com/page") == 1
    assert fetched_urls.count("https://unique.com/page") == 1


@pytest.mark.asyncio
async def test_researcher_emits_per_url_fetch_success(tmp_path):
    """Researcher._fetch_and_save emits 'Saved: ...' on success."""
    from unittest.mock import MagicMock, AsyncMock
    from pal.researcher import Researcher

    captured = []
    def on_progress(msg):
        captured.append(msg)

    fetcher = MagicMock()
    fetcher.fetch = AsyncMock(return_value=MagicMock(
        text="some content",
        title="A page",
        url="https://example.com/page",
        content_hash="abcd1234abcd",
        byte_size=12,
    ))
    researcher = Researcher(
        websearch=MagicMock(),
        fetcher=fetcher,
        vault_path=tmp_path,
        on_progress=on_progress,
    )
    await researcher._fetch_and_save("https://example.com/page", "topic-slug")
    assert any("Saved:" in m for m in captured), captured


@pytest.mark.asyncio
async def test_researcher_emits_per_url_fetch_failure(tmp_path):
    """Researcher._fetch_and_save emits 'Fetch failed (...)' on FetchError."""
    from unittest.mock import MagicMock, AsyncMock
    from agent_core.utils.fetcher import FetchError
    from pal.researcher import Researcher

    captured = []
    def on_progress(msg):
        captured.append(msg)

    fetcher = MagicMock()
    fetcher.fetch = AsyncMock(side_effect=FetchError("timeout"))
    researcher = Researcher(
        websearch=MagicMock(),
        fetcher=fetcher,
        vault_path=tmp_path,
        on_progress=on_progress,
    )
    await researcher._fetch_and_save("https://example.com/page", "topic-slug")
    assert any("Fetch failed" in m for m in captured), captured


# ---------------------------------------------------------------------------
# Q5 — vault writes inside the per-source guard
# ---------------------------------------------------------------------------

def _blocking_web_dir(vault: Path) -> None:
    """Make sources a regular file so mkdir/write on it raises."""
    (vault / "sources").write_text("blocking file")


def _ok_fetcher():
    fetcher = AsyncMock()
    fetcher.fetch.return_value = FetchResult(
        url="https://a.example/1",
        title="A1",
        text="# A1\n\nBody text.",
        content_hash="abcd1234" * 8,
        byte_size=100,
    )
    return fetcher


async def test_fetch_and_save_write_failure_returns_save_failed(tmp_path):
    """Q5: a filesystem error while saving fetched content must cost one
    source (status=save_failed), not raise and abort the research run."""
    vault = tmp_path / "vault"
    vault.mkdir()
    _blocking_web_dir(vault)

    researcher = Researcher(
        websearch=AsyncMock(),
        fetcher=_ok_fetcher(),
        vault_path=vault,
    )
    src = await researcher._fetch_and_save("https://a.example/1", "topic")
    assert src.status == "save_failed"
    assert src.path == ""
    assert src.error


async def test_research_topics_survives_save_failure_and_continues(tmp_path):
    """Q5: a save failure in one topic must not abort the remaining topics --
    the run returns a report with the bad source marked and the next topic
    still processed."""
    vault = tmp_path / "vault"
    vault.mkdir()
    _blocking_web_dir(vault)

    ws = AsyncMock()

    async def search(topic):
        if topic.startswith("alpha"):
            return [SearchResult(url="https://a.example/1", title="A1", snippet="s")]
        return []

    ws.search.side_effect = search

    researcher = Researcher(
        websearch=ws,
        fetcher=_ok_fetcher(),
        vault_path=vault,
    )
    report = await researcher.research_topics(["alpha", "beta"], depth=3)
    assert len(report.results) == 2
    assert report.results[0].sources[0].status == "save_failed"
    assert report.results[1].flagged
    assert report.total_failed == 1


async def test_research_indexes_new_pages_and_names_outdated_articles(tmp_path):
    fetcher = _ok_fetcher()
    ws = AsyncMock()
    ws.search.return_value = [SearchResult(url="https://a.example/1", title="A1", snippet="s")]
    retrieval = AsyncMock()
    retrieval.trigger_reindex.return_value = {"job_id": "j"}
    r = Researcher(ws, fetcher, tmp_path, retrieval)

    first = (await r.research_topic("alpha")).results[0].sources[0]
    full = tmp_path / first.path
    assert first.saved == "new" and "Body text." in full.read_text()
    retrieval.trigger_reindex.assert_awaited_once_with(paths=[str(full)])

    article = tmp_path / "articles" / "AI" / "x.md"
    article.parent.mkdir(parents=True)
    article.write_text(f"---\ntitle: X\nsources:\n- path: {first.path}\n  hash: h\n---\n\nText\n")

    same = (await r.research_topic("alpha")).results[0].sources[0]
    assert (same.saved, same.outdated_articles) == ("unchanged", [])
    assert retrieval.trigger_reindex.await_count == 1

    fetcher.fetch.return_value.text = "# A1\n\nNew text."
    changed = (await r.research_topic("alpha")).results[0].sources[0]
    assert (changed.saved, changed.outdated_articles) == ("updated", ["articles/AI/x.md"])


async def test_one_failed_search_keeps_the_other_topics(tmp_path):
    ws = AsyncMock()

    async def search(query):
        if query.startswith("beta"):
            raise ConnectionError("no route")
        return [SearchResult(url="https://a.example/1", title="A1", snippet="s")]

    ws.search.side_effect = search
    retrieval = AsyncMock()
    report = await Researcher(ws, _ok_fetcher(), tmp_path, retrieval).research_topics(["alpha", "beta"], depth=1)
    assert report.total_saved == 1 and "no route" in report.results[1].search_error
    retrieval.trigger_reindex.assert_awaited_once()

"""Approved research always searches, within limits the model cannot change."""
import json
from types import SimpleNamespace

import pytest

from agent_core.utils.fetcher import FetchResult
from agent_core.websearch import SearchResult
from pal import researcher
from pal.page_fetcher import PdfPage
from pal.pdf_structure import Chapter
from pal.research_plan import MAX_QUESTIONS, plan
from pal.researcher import Researcher
from pal.sources import in_vault, save_source, source_path
from pal.tools.research import _format_research_report

QUESTIONS = [{"question": f"What is q{n}?", "query": f"find q{n}"} for n in (1, 2)]


class _World:
    """A model, a web and an index. The model picks every page it is shown."""

    def __init__(self, vault, plan_reply=None):
        self.vault = vault
        self.plan_reply = json.dumps(QUESTIONS) if plan_reply is None else plan_reply
        self.prompts, self.queries, self.fetched = [], [], []
        self.job, self.pages = "done", 6

    async def complete(self, messages, **kwargs):
        user = messages[1]["content"]
        self.prompts.append(user)
        if "Plan web research" in user:
            return SimpleNamespace(content=self.plan_reply)
        limit = int(user.split("Pick at most ")[1].split(",")[0])
        found = user.count("https://")
        return SimpleNamespace(content=json.dumps(list(range(1, min(found, limit) + 1))))

    async def web(self, query):
        self.queries.append(query)
        slug = query.replace(" ", "-")
        return [SearchResult(url=f"https://{slug}.example/{n}", title="t", snippet="s") for n in range(self.pages)]

    async def fetch(self, url):
        self.fetched.append(url)
        return FetchResult(url=url, title="T", text=f"text of {url}", content_hash="", byte_size=1)

    async def search(self, *args, **kwargs):
        raise AssertionError("research must not judge what the vault knows")

    async def trigger_reindex(self, paths):
        return {"job_id": "j"}

    async def get_reindex_job(self, job_id):
        return {"status": self.job}

    async def run(self, depth=3):
        r = Researcher(SimpleNamespace(search=self.web), SimpleNamespace(fetch=self.fetch), self, self.vault, self)
        report = await r.research_topic("the topic", depth=depth)
        return report, report.results[0]


def _have(vault, *urls):
    for url in urls:
        save_source(vault, url=url, title="T", text=f"text of {url}")


async def test_every_question_is_searched_and_named_without_a_verdict(tmp_path):
    w = _World(tmp_path)
    report, result = await w.run()
    assert w.queries == ["find q1", "find q2"] and len(w.fetched) == 3
    text = _format_research_report(report)
    assert "looked for: What is q1?" in text and "3 new or changed pages saved" in text
    assert "answered" not in text and "still open" not in text


async def test_pages_the_vault_has_do_not_use_up_the_depth(tmp_path):
    """Observed live: a second run spent its depth on pages from the first."""
    w = _World(tmp_path)
    first, _ = await w.run(depth=3)
    seen = set(w.fetched)
    w.fetched = []
    second, result = await w.run(depth=3)
    assert (first.total_saved, second.total_saved, second.total_known) == (3, 3, 3)
    assert len(set(w.fetched) - seen) == 3
    text = _format_research_report(second)
    assert "3 new or changed pages saved, 3 already in the vault" in text
    assert text.count("(already in the vault)") == 3


async def test_a_known_page_that_changed_is_saved_again(tmp_path):
    save_source(tmp_path, url="https://find-q1.example/0", title="T", text="old text")
    w = _World(tmp_path)
    w.pages = 1
    report, result = await w.run(depth=1)
    assert sorted(s.saved for s in result.sources) == ["new", "updated"]
    assert report.total_known == 0 and "text changed, saved again" in _format_research_report(report)


@pytest.mark.parametrize("known", [0, 1, 12])
@pytest.mark.parametrize("unusable_picks", [False, True])
@pytest.mark.parametrize("depth", [1, 3, 10])
async def test_the_depth_limits_new_and_known_pages(tmp_path, depth, known, unusable_picks):
    many = [{"question": f"What is q{n}?", "query": f"find q{n}"} for n in range(50)]
    w = _World(tmp_path, plan_reply=json.dumps(many))
    _have(tmp_path, *[f"https://find-q{n % 4}.example/{n // 4}" for n in range(known)])
    if unusable_picks:
        complete = w.complete

        async def broken(messages, **kwargs):
            if "Choose which web search" in messages[1]["content"]:
                return SimpleNamespace(content="sorry")
            return await complete(messages, **kwargs)

        w.complete = broken
    report, _ = await w.run(depth)
    assert len(w.queries) == MAX_QUESTIONS
    assert report.total_saved == depth and report.total_known == min(known, depth)


async def test_a_pdf_saved_by_chapter_is_known(tmp_path):
    folder = tmp_path / source_path("https://find-q1.example/0").removesuffix(".md")
    folder.mkdir(parents=True)
    assert in_vault(tmp_path, "https://find-q1.example/0")
    assert not in_vault(tmp_path, "https://find-q1.example/1")


async def test_nothing_to_save_is_reported(tmp_path):
    w = _World(tmp_path)

    async def fetch(url):
        raise ConnectionError("down")

    w.fetch = fetch
    report, result = await w.run()
    assert report.total_saved == 0 and result.flagged
    assert "3 could not be read" in _format_research_report(report)


async def test_pages_that_are_not_indexed_yet_are_reported(tmp_path):
    w = _World(tmp_path)
    w.job = "error"
    report, _ = await w.run()
    assert report.total_saved == 3
    assert "may not find the new pages yet" in _format_research_report(report)


async def test_one_failed_query_does_not_lose_the_others(tmp_path):
    w = _World(tmp_path)
    web = w.web

    async def flaky(query):
        if query == "find q1":
            raise ConnectionError("rate limited")
        return await web(query)

    w.web = flaky
    report, result = await w.run()
    assert report.total_saved and not result.search_error


@pytest.mark.parametrize("reply", [
    "", "no", "{}", "[]", "[1]", '[{"question": "x"}]', '[{"question": 1, "query": 2}]', None])
async def test_without_a_usable_plan_the_topic_is_the_query(reply):
    async def complete(*a, **k):
        return SimpleNamespace(content=reply)

    [q] = await plan("the topic", SimpleNamespace(complete=complete))
    assert (q.text, q.query) == ("the topic", "the topic")


@pytest.mark.parametrize("size,wait", [(10, 2), (5_000, 5), (900_000, 9)])
async def test_the_wait_for_the_index_grows_with_the_text_up_to_a_limit(
    tmp_path, monkeypatch, size, wait,
):
    """Giving up early on a long report would leave its questions open."""
    now = [0.0]

    async def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(researcher, "asyncio", SimpleNamespace(
        sleep=sleep, get_running_loop=lambda: SimpleNamespace(time=lambda: now[0])))
    monkeypatch.setattr(researcher, "_INDEX_WAIT_SECONDS", 2)
    monkeypatch.setattr(researcher, "_INDEX_WAIT_MAX_SECONDS", 9)
    w = _World(tmp_path)
    w.job = "running"
    (tmp_path / "a.md").write_text("x" * size)
    r = Researcher(None, None, w, tmp_path, w)
    source = researcher.SourceResult(url="u", title="t", path="a.md", saved="new", changed=["a.md"])
    assert await r._index([source]) is False
    assert now[0] == pytest.approx(wait, abs=0.3)


async def test_a_pdf_saved_by_chapter_counts_once_and_names_every_file(tmp_path):
    w = _World(tmp_path)
    indexed = []

    async def fetch(url):
        w.fetched.append(url)
        chapters = [Chapter(t, n, n, f"text of {t}") for n, t in enumerate(("Intro", "Attacks"))]
        return PdfPage(url=url, title="R", text="all", content_hash="", byte_size=1, chapters=chapters)

    async def trigger_reindex(paths):
        indexed.extend(paths)
        return {"job_id": "j"}

    w.fetch, w.trigger_reindex = fetch, trigger_reindex
    report, result = await w.run(depth=1)
    [source] = result.sources
    assert report.total_saved == 1 and len(source.files) == 2
    assert indexed == [str(tmp_path / f) for f in source.files]
    text = _format_research_report(report)
    assert all(f"source: {f}" in text for f in source.files)
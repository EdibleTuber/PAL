"""Researcher -- find web pages on a topic, and save them as sources.

Each topic gets a few questions, one search for each, and the results that fit
are fetched and saved. It does not judge what the vault knows: PAL does that,
before it proposes research and after it has read what was saved. The limits
below hold whatever the model replies.
"""
import asyncio
import html
import logging
import re
from dataclasses import dataclass, field, replace
from itertools import zip_longest
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

from agent_core.utils.fetcher import FetchError
from pal.articles import articles_citing
from pal.research_plan import Question, plan
from pal.source_picker import fetchable_url, full_text_urls, pick_sources
from pal.sources import in_vault, save_chapters, save_source

logger = logging.getLogger(__name__)

_MAX_CANDIDATES = 24  # per topic
# How long to wait for new sources to be indexed. A long report takes minutes.
_INDEX_WAIT_SECONDS = 120
_INDEX_WAIT_MAX_SECONDS = 450
_INDEX_BYTES_PER_SECOND = 1000  # measured about 1400 at its slowest

_BOT_CHECK = re.compile(
    r"not a (?:ro)?bot|are you (?:a )?human|just a moment|verify(?:ing)? (?:that )?you are|"
    r"checking your browser|enable javascript and cookies|access denied",
    re.IGNORECASE,
)
_BOT_CHECK_MAX_CHARS = 2_000  # a real page that uses such words is longer


def _short_url(url: str, max_len: int = 40) -> str:
    """Compact URL for progress messages: hostname + truncated path."""
    parsed = urlparse(url)
    host = parsed.hostname or "unknown"
    path = parsed.path or ""
    combined = host + path
    if len(combined) <= max_len:
        return combined
    return combined[: max_len - 3] + "..."


@dataclass
class SourceResult:
    url: str
    title: str
    path: str = ""  # vault-relative, once saved; a folder if saved by chapter
    files: list[str] = field(default_factory=list)  # the source files
    changed: list[str] = field(default_factory=list)  # those to index
    stale: list[str] = field(default_factory=list)  # their old text may be cited
    saved: str = ""  # "new" | "updated" | "unchanged"
    outdated_articles: list[str] = field(default_factory=list)  # cite the old text
    status: str = "ok"
    error: Optional[str] = None


@dataclass
class ResearchResult:
    topic: str
    sources: list[SourceResult] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)  # what was looked for
    indexed: bool = True  # False if search may not find the new pages yet
    rejected: int = 0  # pages found but not worth fetching
    flagged: bool = False
    search_error: str = ""


@dataclass
class ResearchReport:
    results: list[ResearchResult] = field(default_factory=list)
    total_saved: int = 0  # new pages, and known ones whose text changed
    total_known: int = 0  # pages the vault already had
    total_failed: int = 0
    flagged_topics: list[str] = field(default_factory=list)


class Researcher:
    """Orchestrates search -> fetch -> save for research topics."""

    def __init__(
        self,
        websearch,
        fetcher,
        inference,
        vault_path: Path,
        retrieval=None,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.websearch = websearch
        self.fetcher = fetcher
        self.inference = inference
        self.retrieval = retrieval
        self.vault_path = vault_path
        self.on_progress = on_progress
        self._fetched_urls: set[str] = set()

    def _progress(self, msg: str) -> None:
        if self.on_progress:
            self.on_progress(msg)
        logger.info(msg)

    async def _search(self, queries: list[str]) -> list:
        """Unique readable results of all queries, taking turns between them.

        Raises only if every query fails.
        """
        found, errors = [], []
        for query in queries:  # one at a time: search services limit the rate
            self._progress(f"Searching: {query}")
            try:
                found.append(await self.websearch.search(query))
            except Exception as exc:
                self._progress(f"Search failed ({query}): {exc}")
                errors.append(exc)
        if errors and not found:
            raise errors[0]
        unique, seen = [], set(self._fetched_urls)
        for row in zip_longest(*found):
            for hit in row:
                url = fetchable_url(hit.url) if hit is not None else None
                if url is not None and url not in seen:
                    seen.add(url)
                    unique.append(replace(hit, url=url))
        return unique[:_MAX_CANDIDATES]

    async def _index(self, sources: list[SourceResult]) -> bool:
        """Index new sources and wait, so PAL can search them right away."""
        paths = [
            str((self.vault_path / f).resolve()) for s in sources for f in s.changed
        ]
        size = sum(Path(p).stat().st_size for p in paths)
        wait = min(max(_INDEX_WAIT_SECONDS, size / _INDEX_BYTES_PER_SECOND), _INDEX_WAIT_MAX_SECONDS)
        if not paths or self.retrieval is None:
            return True
        self._progress(f"Indexing {size // 1000} kB of new text")
        job = await self.retrieval.trigger_reindex(paths=paths)
        if not job or not job.get("job_id"):
            return False
        deadline = asyncio.get_running_loop().time() + wait
        while asyncio.get_running_loop().time() < deadline:
            state = await self.retrieval.get_reindex_job(job["job_id"])
            if state is None or state.get("status") == "error":
                return False
            if state.get("status") == "done":
                return True
            await asyncio.sleep(0.25)
        return False

    async def _fetch(self, url: str):
        for full in full_text_urls(url):
            try:
                result = await self.fetcher.fetch(full)
                if result.text.strip():
                    return result
            except Exception as exc:
                logger.info("No full text at %s: %s", full, exc)
        return await self.fetcher.fetch(url)

    async def _fetch_and_save(self, url: str, topic: str) -> SourceResult:
        """Fetch a URL, save its text as a source, return SourceResult."""
        try:
            fetch_result = await self._fetch(url)
        except FetchError as exc:
            self._progress(f"Fetch failed ({_short_url(url)}): {exc}")
            return SourceResult(
                url=url,
                title="",
                status="fetch_failed",
                error=str(exc),
            )
        except Exception as exc:
            self._progress(f"Fetch failed ({_short_url(url)}): {exc}")
            return SourceResult(
                url=url,
                title="",
                status="fetch_failed",
                error=str(exc),
            )

        if not fetch_result.text.strip():
            self._progress(
                f"Fetch failed ({_short_url(url)}): no text found"
            )
            return SourceResult(
                url=url,
                title=fetch_result.title or "",
                status="extract_empty",
                error="no text found on the page",
            )

        title = html.unescape(fetch_result.title or "") or _short_url(url)
        start = f"{title}\n{fetch_result.text}"[:_BOT_CHECK_MAX_CHARS]
        if len(fetch_result.text) < _BOT_CHECK_MAX_CHARS and _BOT_CHECK.search(start):
            self._progress(f"Fetch failed ({_short_url(url)}): the site asked for a bot check")
            return SourceResult(
                url=url, title=title, status="fetch_failed",
                error="the site showed a bot check instead of the page",
            )
        try:
            chapters = getattr(fetch_result, "chapters", None)
            if chapters:
                saved = save_chapters(
                    self.vault_path, url=url, title=title, chapters=chapters, topic=topic,
                )
            else:
                saved = save_source(
                    self.vault_path, url=url, title=title, text=fetch_result.text, topic=topic,
                )
        except Exception as exc:
            # Vault write failure: cost one source, not the whole run.
            self._progress(f"Save failed ({_short_url(url)}): {exc}")
            return SourceResult(url=url, title=title, status="save_failed", error=str(exc))

        self._progress(f"Saved: {_short_url(url)}")
        return SourceResult(
            url=url, title=title, path=saved.path, saved=saved.status,
            files=list(saved.files), changed=list(saved.changed), stale=list(saved.stale),
        )

    async def _research_one(self, topic: str, depth: int, verbose: bool) -> ResearchResult:
        """Research one topic, saving at most `depth` pages."""
        self._progress(f"Researching: {topic}")
        result = ResearchResult(topic=topic)

        questions = await plan(topic, self.inference)
        result.questions = [q.text for q in questions]
        result.queries = [q.query for q in questions]
        try:
            candidates = await self._search(result.queries)
        except Exception as exc:
            result.search_error = f"{type(exc).__name__}: {exc}"
            self._progress(f"Search failed for {topic}: {result.search_error}")
            candidates = []
        saved = await self._save_best(topic, questions, candidates, depth, result)
        result.indexed = await self._index(saved)
        result.flagged = not saved
        return result

    async def _pick(self, wanted: str, candidates: list, limit: int) -> list:
        """The candidates that fit, best first, or the first ones if unsure."""
        picked = await pick_sources(wanted, candidates, limit, self.inference)
        if picked is None:
            self._progress("Couldn't check relevance; using the search order")
            return candidates[:limit]
        return picked

    async def _save_best(
        self, topic: str, questions: list[Question], candidates: list, limit: int,
        result: ResearchResult,
    ) -> list[SourceResult]:
        """Fetch and save the candidates that fit. Returns those saved.

        Pages the vault already has are fetched again, in case they changed, but
        do not count towards the limit: a repeated run then finds new ones.
        """
        if not candidates:
            return []
        wanted = f"{topic}\nQuestions to answer:\n" + "\n".join(f"- {q.text}" for q in questions)
        known = [c for c in candidates if in_vault(self.vault_path, c.url)]
        new = [c for c in candidates if c not in known]
        # Chosen apart, or the known pages could crowd out the new ones.
        picked = [
            hit for group in (new, known) if group
            for hit in await self._pick(wanted, group, limit)
        ]
        result.rejected += len(candidates) - len(picked)
        if not picked:
            self._progress(f"None of the {len(candidates)} pages found fit")
            return []
        self._fetched_urls.update(hit.url for hit in picked)
        self._progress(f"Fetching {len(picked)} pages for: {topic}")
        # _fetch_and_save never raises, so a bad page costs one page.
        sources = await asyncio.gather(*(self._fetch_and_save(h.url, topic) for h in picked))
        for source in sources:
            # Their citations point at lines that may have moved.
            source.outdated_articles = sorted(
                {a for f in source.stale for a in articles_citing(self.vault_path, f)})
        result.sources += sources
        return [s for s in sources if s.status == "ok"]

    async def research_topic(self, topic: str, depth: int = 3, verbose: bool = False) -> ResearchReport:
        """Convenience wrapper for researching a single topic."""
        return await self.research_topics([topic], depth=depth, verbose=verbose)

    async def research_topics(
        self,
        topics: list[str],
        depth: int = 3,
        verbose: bool = False,
    ) -> ResearchReport:
        """Main entry point -- process topics sequentially, return report."""
        self._fetched_urls = set()
        report = ResearchReport()

        for topic in topics:
            result = await self._research_one(topic, depth, verbose)
            report.results.append(result)

            if result.flagged:
                report.flagged_topics.append(result.topic)

        # Tally
        for result in report.results:
            for source in result.sources:
                if source.status == "ok" and source.saved == "unchanged":
                    report.total_known += 1
                elif source.status == "ok":
                    report.total_saved += 1
                else:
                    report.total_failed += 1

        self._progress(
            f"Research complete: {report.total_saved} saved, "
            f"{report.total_known} already in the vault, {report.total_failed} not readable"
        )
        return report

"""Researcher -- find out what the vault is missing on a topic, and save it.

Each topic gets a few questions. Questions the vault already answers are
skipped; the rest are searched, the results that fit are fetched and saved as
sources, and what is still open gets one more round with different queries.
The limits below hold whatever the model replies.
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
from pal.research_plan import Question, answered, new_queries, plan
from pal.source_picker import fetchable_url, full_text_urls, pick_sources
from pal.sources import save_chapters, save_source

logger = logging.getLogger(__name__)

# Per topic. Each round makes one search per open question.
MAX_ROUNDS = 2
_MAX_CANDIDATES = 24
_PASSAGES_PER_QUESTION = 8
_HITS_PER_QUESTION = 24  # enough to be left with passages once notes are dropped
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
    covered: list[str] = field(default_factory=list)  # answered before any search
    still_open: list[str] = field(default_factory=list)
    checked: bool = True  # False if the vault could not be searched
    rejected: int = 0  # pages found but not worth fetching
    flagged: bool = False
    search_error: str = ""


@dataclass
class ResearchReport:
    results: list[ResearchResult] = field(default_factory=list)
    total_saved: int = 0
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

    async def _split_by_coverage(
        self, questions: list[Question],
    ) -> tuple[list[Question], list[Question], bool]:
        """(answered by the vault, still open, whether the vault was searched)."""
        if self.retrieval is None:
            return [], questions, False
        covered, still_open, checked = [], [], True
        for q in questions:
            try:
                hits = await self.retrieval.search(q.text, limit=_HITS_PER_QUESTION)
            except Exception as exc:
                logger.warning("Could not search the vault: %s", exc)
                checked = False
                still_open.append(q)
                continue
            # Notes are what the user and PAL wrote, not research on the question.
            passages = [
                str(h.get("passage") or h.get("summary") or "") for h in hits
                if not str(h.get("id", "")).startswith("notes/")
            ]
            passages = [p for p in passages if p][:_PASSAGES_PER_QUESTION]
            done = await answered(q.text, passages, self.inference)
            (covered if done else still_open).append(q)
        return covered, still_open, checked

    async def _index(self, sources: list[SourceResult]) -> bool:
        """Index new sources and wait, so the next check can find them."""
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
        covered, still_open, result.checked = await self._split_by_coverage(questions)
        result.covered = [q.text for q in covered]
        if covered:
            self._progress(f"The vault already answers {len(covered)} of {len(questions)} questions")

        for round_no in range(1, MAX_ROUNDS + 1):
            left = depth - sum(s.status == "ok" for s in result.sources)
            if not still_open or left <= 0:
                break
            if round_no == 1:
                queries = [q.query for q in still_open]
                # Keep some pages back for what the first round leaves open.
                left -= depth // 3
            else:
                queries = await new_queries(
                    topic, [q.text for q in still_open], result.queries, self.inference,
                )
                if not queries:
                    break
            result.queries += queries
            try:
                candidates = await self._search(queries)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                self._progress(f"Search failed for {topic}: {error}")
                if round_no == 1:
                    result.search_error = error
                break
            saved = await self._save_best(topic, still_open, candidates, left, result)
            if not saved:
                continue
            if not await self._index(saved):
                result.checked = False
                continue
            _, still_open, checked = await self._split_by_coverage(still_open)
            result.checked = result.checked and checked

        result.still_open = [q.text for q in still_open]
        result.flagged = bool(still_open) and not any(s.status == "ok" for s in result.sources)
        return result

    async def _save_best(
        self, topic: str, questions: list[Question], candidates: list, limit: int,
        result: ResearchResult,
    ) -> list[SourceResult]:
        """Fetch and save the candidates that fit. Returns those saved."""
        if not candidates:
            return []
        wanted = f"{topic}\nQuestions to answer:\n" + "\n".join(f"- {q.text}" for q in questions)
        picked = await pick_sources(wanted, candidates, limit, self.inference)
        if picked is None:
            self._progress("Couldn't check relevance; using the search order")
            picked = candidates[:limit]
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
                if source.status == "ok":
                    report.total_saved += 1
                else:
                    report.total_failed += 1

        self._progress(
            f"Research complete: {report.total_saved} saved, {report.total_failed} failed"
        )
        return report

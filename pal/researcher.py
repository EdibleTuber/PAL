"""Researcher -- search, fetch and save pages as sources.

Searches SearxNG for topics, fetches top results, saves the full text of each.
Handles query refinement on thin results, URL dedup across topics,
and progress reporting.
"""
import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

from agent_core.utils.fetcher import FetchError
from pal.articles import articles_citing
from pal.sources import save_source

logger = logging.getLogger(__name__)

_REFINEMENT_SUFFIXES = ["tutorial", "documentation", "guide"]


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
    path: str = ""  # vault-relative, once saved
    saved: str = ""  # "new" | "updated" | "unchanged"
    outdated_articles: list[str] = field(default_factory=list)  # cite the old text
    status: str = "ok"
    error: Optional[str] = None


@dataclass
class ResearchResult:
    topic: str
    sources: list[SourceResult] = field(default_factory=list)
    refined_query: Optional[str] = None
    flagged: bool = False
    search_error: str = ""


@dataclass
class ResearchReport:
    results: list[ResearchResult] = field(default_factory=list)
    total_saved: int = 0
    total_failed: int = 0
    flagged_topics: list[str] = field(default_factory=list)
    reindex: Optional[dict] = None


class Researcher:
    """Orchestrates search -> fetch -> save for research topics."""

    def __init__(
        self,
        websearch,
        fetcher,
        vault_path: Path,
        retrieval=None,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.websearch = websearch
        self.fetcher = fetcher
        self.retrieval = retrieval
        self.vault_path = vault_path
        self.on_progress = on_progress
        self._fetched_urls: set[str] = set()

    def _progress(self, msg: str) -> None:
        if self.on_progress:
            self.on_progress(msg)
        logger.info(msg)

    async def _search_with_refinement(self, topic: str, depth: int):
        """Search SearxNG, refine query if fewer than depth unique results."""
        results = await self.websearch.search(topic)
        # Filter out already-fetched URLs
        unique = []
        seen_urls = set()
        for r in results:
            if r.url not in self._fetched_urls and r.url not in seen_urls:
                seen_urls.add(r.url)
                unique.append(r)

        refined_query = None

        if len(unique) < depth:
            for suffix in _REFINEMENT_SUFFIXES:
                if len(unique) >= depth:
                    break
                refined = f"{topic} {suffix}"
                refined_query = refined
                self._progress(f"Refining search: {refined}")
                extra = await self.websearch.search(refined)
                for r in extra:
                    if r.url not in self._fetched_urls and r.url not in seen_urls:
                        seen_urls.add(r.url)
                        unique.append(r)

        return unique[:depth], refined_query

    async def _fetch_and_save(self, url: str, topic: str) -> SourceResult:
        """Fetch a URL, save its text as a source, return SourceResult."""
        try:
            fetch_result = await self.fetcher.fetch(url)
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
                f"Fetch failed ({_short_url(url)}): trafilatura returned empty content"
            )
            return SourceResult(
                url=url,
                title=fetch_result.title or "",
                status="extract_empty",
                error="trafilatura returned empty content",
            )

        title = fetch_result.title or _short_url(url)
        try:
            saved = save_source(
                self.vault_path, url=url, title=title, text=fetch_result.text, topic=topic,
            )
        except Exception as exc:
            # Vault write failure: cost one source, not the whole run.
            self._progress(f"Save failed ({_short_url(url)}): {exc}")
            return SourceResult(url=url, title=title, status="save_failed", error=str(exc))

        self._progress(f"Saved: {_short_url(url)}")
        return SourceResult(url=url, title=title, path=saved.path, saved=saved.status)

    async def _research_one(self, topic: str, depth: int, verbose: bool) -> ResearchResult:
        """Search, fetch and save for one topic."""
        self._progress(f"Researching: {topic}")

        try:
            search_results, refined_query = await self._search_with_refinement(topic, depth)
        except Exception as exc:
            # Keep what earlier topics saved; the report names this one.
            error = f"{type(exc).__name__}: {exc}"
            self._progress(f"Search failed for {topic}: {error}")
            return ResearchResult(topic=topic, flagged=True, search_error=error)

        if not search_results:
            self._progress(f"No results found for: {topic}")
            return ResearchResult(topic=topic, flagged=True)

        # Mark URLs as fetched before launching concurrent fetches
        urls_to_fetch = [r.url for r in search_results]
        for url in urls_to_fetch:
            self._fetched_urls.add(url)

        # Concurrent fetches within the topic.
        # Note: asyncio.gather does NOT cancel sibling fetch tasks on first
        # exception -- they keep running orphaned. _fetch_and_save is total
        # (it returns a failed SourceResult instead of raising), so a bad
        # source costs one source rather than aborting the run.
        self._progress(f"Fetching {len(urls_to_fetch)} sources for: {topic}")
        fetch_tasks = [self._fetch_and_save(url, topic) for url in urls_to_fetch]
        sources = list(await asyncio.gather(*fetch_tasks))
        for source in sources:
            if source.saved == "updated":
                # Their citations point at lines that may have moved.
                source.outdated_articles = articles_citing(self.vault_path, source.path)

        return ResearchResult(
            topic=topic,
            sources=sources,
            refined_query=refined_query,
        )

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

        changed = [
            str((self.vault_path / s.path).resolve())
            for r in report.results for s in r.sources if s.saved in ("new", "updated")
        ]
        if changed and self.retrieval is not None:
            report.reindex = await self.retrieval.trigger_reindex(paths=changed)

        self._progress(
            f"Research complete: {report.total_saved} saved, {report.total_failed} failed"
        )
        return report

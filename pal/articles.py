"""Articles: articles/<topic>/<slug>.md, each written from sources it lists.

An update rewrites the article from all of its sources, old and new, never from
the previous article text. So an article cannot drift away from its sources.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_core.boundary import SANITIZATION_SYSTEM_PROMPT, generate_guid, wrap_untrusted
from agent_core.utils.frontmatter import parse_frontmatter, serialize_frontmatter
from pal.sources import SourceError, load_source
from pal.writer import ArticleWriter, Draft, WriteError

logger = logging.getLogger(__name__)

ARTICLES_DIR = "articles"
NOTES_DIR = "notes"
# The system prompt tells PAL to point this out when it relies on the article.
CHAT_BANNER = "> _Source: chat-derived synthesis"
_MAX_CANDIDATES = 40
_COMMON = frozenset("with from into that this what when your using guide about their have more".split())


class ArticleError(ValueError):
    """An article path that is unusable, or an article without sources."""


@dataclass(frozen=True)
class ArticleInfo:
    path: str  # vault-relative
    title: str
    created: str
    sources: dict[str, str]  # path -> content hash when the article was written


def _info(rel: str, text: str) -> ArticleInfo:
    meta, _ = parse_frontmatter(text)
    listed = meta.get("sources")
    sources = {
        str(s["path"]): str(s.get("hash") or "")
        for s in (listed if isinstance(listed, list) else [])
        if isinstance(s, dict) and s.get("path")
    }
    return ArticleInfo(
        rel, str(meta.get("title") or Path(rel).stem), str(meta.get("created") or ""), sources,
    )


def list_articles(vault_path: Path) -> list[ArticleInfo]:
    root = vault_path / ARTICLES_DIR
    return [
        _info(str(p.relative_to(vault_path)), p.read_text(errors="replace"))
        for p in sorted(root.rglob("*.md"))
    ]


def articles_citing(vault_path: Path, source: str) -> list[str]:
    return [a.path for a in list_articles(vault_path) if source in a.sources]


def load_article(vault_path: Path, path: str) -> ArticleInfo:
    root = (vault_path / ARTICLES_DIR).resolve()
    full = (vault_path / path).resolve()
    if full.suffix != ".md" or not full.is_relative_to(root):
        raise ArticleError(f"not an article: {path}")
    if not full.is_file():
        raise ArticleError(f"article not found: {path}")
    rel = str(full.relative_to(vault_path.resolve()))
    return _info(rel, full.read_text(errors="replace"))


def new_article_path(vault_path: Path, category: str, title: str) -> str:
    """A free path for a new article."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:80].strip("-") or "untitled"
    rel = f"{ARTICLES_DIR}/{category}/{slug}.md"
    n = 2
    while (vault_path / rel).exists():
        rel = f"{ARTICLES_DIR}/{category}/{slug}-{n}.md"
        n += 1
    return rel


class ArticleStore:
    def __init__(
        self, vault_path: Path, wiki, inference, categorizer, retrieval=None,
        max_body_chars: int = 150_000,
    ) -> None:
        self.vault_path = vault_path
        self.wiki = wiki
        self.inference = inference
        self.categorizer = categorizer
        self.retrieval = retrieval
        self.writer = ArticleWriter(inference, max_body_chars=max_body_chars)
        # Two turns writing at once could each miss the other's new article.
        self._lock = asyncio.Lock()

    async def write(self, topic: str, source_paths: list[str]) -> dict[str, Any]:
        """Write an article on `topic`, or update the one that covers it."""
        async with self._lock:
            existing = await self._covering(topic, source_paths)
            sources = [*(existing.sources if existing else ()), *source_paths]
            return await self._write(existing.title if existing else topic, sources, existing)

    async def merge(self, src: str, dst: str) -> dict[str, Any]:
        """Rewrite `dst` from the sources of both articles. Leaves `src` in place."""
        async with self._lock:
            try:
                a, b = load_article(self.vault_path, src), load_article(self.vault_path, dst)
                self._need_sources(a, b)
            except ArticleError as exc:
                return {"status": "error", "reason": str(exc)}
            topic = f"{b.title}, including: {a.title}"
            return await self._write(topic, [*b.sources, *a.sources], b)

    async def combine(self, articles: list[str], target: str, title: str) -> dict[str, Any]:
        """Write a new article at `target` from the sources of several others."""
        problem = self._target_problem(target)
        if problem:
            return {"status": "error", "reason": problem}
        async with self._lock:
            try:
                found = [load_article(self.vault_path, p) for p in articles]
                self._need_sources(*found)
            except ArticleError as exc:
                return {"status": "error", "reason": str(exc)}
            sources = [path for a in found for path in a.sources]
            return await self._write(title, sources, None, target=target, title=title)

    async def promote_note(self, note: str, title: str) -> dict[str, Any]:
        """Copy a note the user approved into articles/, marked as from a chat."""
        root = (self.vault_path / NOTES_DIR).resolve()
        full = (self.vault_path / note).resolve()
        if full.suffix != ".md" or not full.is_relative_to(root) or not full.is_file():
            return {"status": "error", "reason": f"not a note: {note}"}
        _, body = parse_frontmatter(full.read_text())
        if not body.strip():
            return {"status": "error", "reason": f"the note is empty: {note}"}
        now = datetime.now(timezone.utc)
        banner = f"{CHAT_BANNER} (no transcript). User-approved on {now:%Y-%m-%d}._"
        async with self._lock:
            category = await self._category(title, body)
            rel = new_article_path(self.vault_path, category, title)
            stamp = now.isoformat(timespec="seconds")
            meta = {"title": title, "created": stamp, "updated": stamp, "from_note": note}
            self.wiki.git_init()
            self._put(rel, title, meta, f"{banner}\n\n{body.strip()}\n")
        outcome = {"status": "created", "title": title, "article_path": rel}
        return await self._indexed(outcome)

    def _target_problem(self, target: str) -> str:
        root = (self.vault_path / ARTICLES_DIR).resolve()
        full = (self.vault_path / target).resolve()
        if full.suffix != ".md" or not full.is_relative_to(root) or full.parent == root:
            return f"target must look like articles/<topic>/<name>.md, got: {target}"
        if full.exists():
            return f"target already exists: {target}"
        return ""

    async def _category(self, title: str, body: str) -> str:
        return await self.categorizer.categorize(
            title=title, body=body, vault_path=self.vault_path / ARTICLES_DIR,
        )

    async def _indexed(self, outcome: dict[str, Any]) -> dict[str, Any]:
        if self.retrieval is not None:
            full = str((self.vault_path / outcome["article_path"]).resolve())
            outcome["reindex"] = await self.retrieval.trigger_reindex(paths=[full])
        return outcome

    @staticmethod
    def _need_sources(*articles: ArticleInfo) -> None:
        for a in articles:
            if not a.sources:
                raise ArticleError(f"{a.path} lists no sources, so it cannot be rewritten")

    async def _write(
        self, topic: str, source_paths: list[str], existing: ArticleInfo | None,
        *, target: str = "", title: str = "",
    ) -> dict[str, Any]:
        paths = list(dict.fromkeys(source_paths))
        try:
            sources = [load_source(self.vault_path, p) for p in paths]
        except SourceError as exc:
            # Leaving one out would silently drop its facts from an update.
            return {"status": "error", "reason": str(exc)}
        try:
            draft = await self.writer.write(topic, sources)
        except WriteError as exc:
            return {"status": "insufficient", "reason": str(exc)}
        except Exception as exc:
            logger.exception("Article writing failed")
            return {"status": "error", "reason": f"{type(exc).__name__}: {exc}"}

        title = existing.title if existing else (title or draft.title)
        if existing:
            rel = existing.path
        elif target:
            rel = target
        else:
            category = await self._category(title, draft.body)
            rel = new_article_path(self.vault_path, category, title)
        hashes = {s.path: s.content_hash for s in sources}
        self._save(rel, title, draft, hashes, existing)
        outcome = {
            "status": "updated" if existing else "created",
            "title": title,
            "article_path": rel,
            "sources": draft.cited,
            "unused_sources": [p for p in hashes if p not in draft.cited],
            "removed_claims": len(draft.removed_claims),
            "bad_citations": draft.bad_citations,
            "cut_short": draft.cut_short,
        }
        return await self._indexed(outcome)

    def _save(
        self, rel: str, title: str, draft: Draft, hashes: dict[str, str],
        existing: ArticleInfo | None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        meta = {
            "title": title,
            "created": (existing.created if existing else "") or now,
            "updated": now,
            "sources": [{"path": p, "hash": hashes[p]} for p in draft.cited],
        }
        self.wiki.git_init()
        if existing:
            # Keeps any edits the user made by hand in the vault's history.
            self.wiki.git_commit(f"before update: {title}")
        self._put(rel, title, meta, draft.body)
        logger.info("Wrote %s from %d sources", rel, len(draft.cited))

    def _put(self, rel: str, title: str, meta: dict, body: str) -> None:
        full = self.vault_path / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        tmp = full.with_suffix(".tmp")
        tmp.write_text(serialize_frontmatter(meta, f"\n{body}"))
        os.replace(tmp, full)
        self.wiki.rebuild_index()
        self.wiki.git_commit(f"article: {title}")

    async def _covering(self, topic: str, source_paths: list[str]) -> ArticleInfo | None:
        """The article that already covers `topic`, if the model finds one."""
        words = {w for w in re.findall(r"\w{3,}", topic.lower())} - _COMMON

        def closeness(a: ArticleInfo) -> int:
            shared = len(words & set(re.findall(r"\w{3,}", a.title.lower())))
            return shared + 2 * len(set(source_paths) & set(a.sources))

        near = sorted(
            (a for a in list_articles(self.vault_path) if a.sources and closeness(a)),
            key=closeness, reverse=True,
        )[:_MAX_CANDIDATES]
        if not near:
            return None
        guid = generate_guid()
        listing = "\n".join(f"{n}. {' '.join(a.title.split())}" for n, a in enumerate(near, 1))
        try:
            result = await self.inference.complete([
                {"role": "system", "content": SANITIZATION_SYSTEM_PROMPT},
                {"role": "user", "content": (
                    f"New material is about this topic: {topic}\n\n"
                    "Which existing article covers the same subject, so that the "
                    "material belongs in it? A broader, narrower or merely related "
                    "subject is not the same. Reply with only its number, or NONE.\n\n"
                    + wrap_untrusted(listing, guid)
                )},
            ], reasoning="off", max_tokens=20)
        except Exception as exc:
            logger.warning("Article match failed, writing a new article: %s", exc)
            return None
        match = re.fullmatch(r"\W*(\d+)\W*", result.content or "")
        n = int(match.group(1)) if match else 0
        return near[n - 1] if 1 <= n <= len(near) else None

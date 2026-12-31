"""Sources: the full text of a web page or document part, unchanged, in sources/.

Answers and notes cite sources by path and line, so a source file is only rewritten when
the page's text has changed. The line numbers in notes are then corrected.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from agent_core.utils.frontmatter import parse_frontmatter, serialize_frontmatter
from pal.citations import NoteChanges, update_citations
from pal.pdf_structure import Chapter, chapter_filename

SOURCES_DIR = "sources"

_TRACKING = re.compile(r"^(utm_.*|gclid|fbclid|msclkid|mc_[ce]id|igshid)$", re.I)
_DEFAULT_PORTS = {"http": 80, "https": 443}


class SourceError(ValueError):
    """A source path that is unusable: outside sources/, missing, or empty."""


@dataclass(frozen=True)
class Source:
    path: str               # vault-relative
    title: str
    url: str
    content_hash: str
    lines: tuple[str, ...]  # body lines
    first_line: int         # file line number of lines[0], 1-based

    @property
    def last_line(self) -> int:
        return self.first_line + len(self.lines) - 1


@dataclass(frozen=True)
class SavedSource:
    path: str    # a file, or the folder of a document saved by chapter
    status: str  # "new" | "updated" | "unchanged"
    files: tuple[str, ...] = ()    # every file of the document
    changed: tuple[str, ...] = ()  # those that are new or have new text
    notes: NoteChanges = field(default_factory=NoteChanges)  # that cite changed lines


def canonical_url(url: str) -> str:
    """One spelling per page, so the same page is not saved twice."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if parts.port and parts.port != _DEFAULT_PORTS.get(parts.scheme.lower()):
        host = f"{host}:{parts.port}"
    query = urlencode([
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not _TRACKING.match(k)
    ])
    return urlunsplit((parts.scheme.lower(), host, parts.path.rstrip("/"), query, ""))


def source_path(url: str) -> str:
    """The vault path for a page: readable, and unique by its canonical URL."""
    url = canonical_url(url)
    parts = urlsplit(url)
    # http/https and www. variants are the same page.
    identity = re.sub(r"^https?://(www\.)?", "", url)
    digest = hashlib.sha256(identity.encode()).hexdigest()[:8]
    host = (parts.hostname or "page").removeprefix("www.")
    slug = re.sub(r"[^a-z0-9]+", "-", f"{host}{parts.path}".lower()).strip("-")
    return f"{SOURCES_DIR}/{slug[:60].strip('-')}-{digest}.md"


def in_vault(vault_path: Path, url: str) -> bool:
    """True if this page was saved before, as a file or by chapter."""
    path = vault_path / source_path(url)
    return path.exists() or path.with_suffix("").is_dir()


def save_source(
    vault_path: Path, *, url: str, title: str, text: str, topic: str = "",
) -> SavedSource:
    """Save a page's text. Raises SourceError if there is none."""
    body = text.strip("\n")
    if not body.strip():
        raise SourceError(f"no text to save for {url}")
    rel = source_path(url)
    status, notes = _save(vault_path, rel, _web_meta(title or rel, canonical_url(url), topic), body)
    return SavedSource(
        rel, status, files=(rel,),
        changed=() if status == "unchanged" else (rel,), notes=notes,
    )


def save_chapters(
    vault_path: Path, *, url: str, title: str, chapters: list[Chapter], topic: str = "",
) -> SavedSource:
    """Save a long web PDF as a folder with one source per chapter.

    If the PDF has changed, files of chapters it no longer has are kept, because
    notes may cite them.
    """
    folder = source_path(url).removesuffix(".md")
    before = {
        str(p.relative_to(vault_path)) for p in (vault_path / folder).glob("*.md")
    }
    status, notes = {}, NoteChanges()
    for number, chapter in enumerate(chapters, start=1):
        rel = f"{folder}/{chapter_filename(number, chapter.title)}"
        meta = {
            # Browsers open a PDF link with #page=N at that page.
            **_web_meta(
                f"{title or folder}: {chapter.title}",
                f"{canonical_url(url)}#page={chapter.start_page + 1}", topic,
            ),
            "section_number": number,
            "section_range": chapter.page_range,
        }
        status[rel], cited = _save(vault_path, rel, meta, chapter.markdown.strip("\n"))
        notes += cited
    changed = tuple(p for p, s in status.items() if s != "unchanged")
    gone = before - set(status)
    overall = "new" if not before else "updated" if changed or gone else "unchanged"
    return SavedSource(folder, overall, tuple(status), changed, notes)


def _web_meta(title: str, url: str, topic: str) -> dict:
    return {
        "title": " ".join(title.split()),
        "url": url,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "topic": " ".join(topic.split()),
    }


def _save(vault_path: Path, rel: str, meta: dict, body: str) -> tuple[str, NoteChanges]:
    """Write the file unless its text is already there.

    Returns the status, and the notes corrected because the file changed.
    """
    full = vault_path / rel
    if not full.exists():
        write_source_file(full, meta, body)
        return "new", NoteChanges()
    old = full.read_text()
    if parse_frontmatter(old)[0].get("content_hash") == _digest(body):
        return "unchanged", NoteChanges()
    write_source_file(full, meta, body)
    return "updated", update_citations(vault_path, rel, old, full.read_text())


def write_source_file(full: Path, meta: dict, text: str) -> None:
    """Write a source with its content hash, all at once or not at all."""
    body = text.strip("\n")
    full.parent.mkdir(parents=True, exist_ok=True)
    tmp = full.with_suffix(".tmp")
    tmp.write_text(serialize_frontmatter(
        {**meta, "content_hash": _digest(body)}, f"\n{body}\n",
    ))
    os.replace(tmp, full)


def in_sources(vault_path: Path, path: str) -> bool:
    """True if `path`, however it is spelled, is in sources/."""
    root = (vault_path / SOURCES_DIR).resolve()
    return (vault_path / path).resolve().is_relative_to(root)


def _digest(body: str) -> str:
    return hashlib.sha256(body.encode()).hexdigest()


def load_source(vault_path: Path, path: str) -> Source:
    """Read a source, keeping the line numbers of the file itself."""
    root = (vault_path / SOURCES_DIR).resolve()
    full = (vault_path / path).resolve()
    if full.suffix != ".md" or not full.is_relative_to(root):
        raise SourceError(f"not a source: {path}")
    if not full.is_file():
        raise SourceError(f"source not found: {path}")
    text = full.read_text(errors="replace")
    meta, body = parse_frontmatter(text)
    if not body.strip():
        raise SourceError(f"source is empty: {path}")
    return Source(
        path=str(full.relative_to(vault_path.resolve())),
        title=str(meta.get("title") or full.stem),
        url=str(meta.get("url") or meta.get("source_url") or ""),
        content_hash=str(meta.get("content_hash") or ""),
        lines=tuple(body.split("\n")),
        first_line=text[: len(text) - len(body)].count("\n") + 1,
    )

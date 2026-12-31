"""Fetch web pages and web PDFs as text."""
from __future__ import annotations

import asyncio
import hashlib
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from agent_core.utils.fetcher import FetchError, FetchResult, URLFetcher, check_url_safety
from pal.pdf import PdfError, read_chapters, read_outline
from pal.pdf_structure import Chapter, ChapterBoundary, plan_chapters

MAX_PDF_BYTES = 25_000_000
MAX_PDF_PAGES = 200  # longer ones are books: too slow to index during research
SPLIT_PAGES = 40  # a PDF this long is saved by chapter
_MIN_CHAPTER_PAGES = 5
# What word processors put in the title field instead of a title.
_NOT_A_TITLE = re.compile(r"^(untitled.*|microsoft word.*|.*\.(docx?|tex|dvi|pdf|indd))?$", re.I)


@dataclass
class PdfPage(FetchResult):
    """A fetched PDF. `chapters` is empty unless it is long enough to split."""
    chapters: list[Chapter] = field(default_factory=list)


class PageFetcher(URLFetcher):
    """URLFetcher that also reads PDFs, with the same address checks."""

    def __init__(self, max_bytes: int, timeout: int) -> None:
        super().__init__(max_bytes=max_bytes, timeout=timeout)
        self._converting = asyncio.Semaphore(2)

    async def fetch(self, url: str) -> FetchResult:
        if urlsplit(url).path.lower().endswith(".pdf"):
            return await self._fetch_pdf(url)
        try:
            return await super().fetch(url)
        except FetchError as exc:
            # Many PDF links do not end in .pdf; the content type tells.
            if "content type: application/pdf" not in str(exc):
                raise
        return await self._fetch_pdf(url)

    async def _fetch_pdf(self, url: str) -> PdfPage:
        raw = await self._download(url)
        try:
            async with self._converting:
                title, chapters = await _read(raw)
        except PdfError as exc:
            raise FetchError(str(exc)) from exc
        return PdfPage(
            url=url, title=title, text="\n\n".join(c.markdown for c in chapters),
            content_hash=hashlib.sha256(raw).hexdigest(), byte_size=len(raw),
            chapters=chapters if len(chapters) > 1 else [],
        )

    async def _download(self, url: str) -> bytes:
        check_url_safety(url)
        async with httpx.AsyncClient(
            timeout=self.timeout, follow_redirects=False, headers=self.headers,
        ) as client, client.stream("GET", url) as resp:
            if resp.status_code != 200:
                raise FetchError(f"HTTP {resp.status_code} for {url}")
            raw = bytearray()
            async for chunk in resp.aiter_bytes():
                raw += chunk
                if len(raw) > MAX_PDF_BYTES:
                    raise FetchError(f"PDF too large (over {MAX_PDF_BYTES} bytes)")
        if b"%PDF-" not in raw[:1024]:
            raise FetchError("the link looked like a PDF but is not one")
        return bytes(raw)


async def _read(raw: bytes) -> tuple[str, list[Chapter]]:
    """(title, chapters) of a PDF. Short PDFs have one chapter."""
    with tempfile.TemporaryDirectory(prefix="pal-pdf-") as tmp:
        pdf = Path(tmp) / "in.pdf"
        pdf.write_bytes(raw)
        outline = await read_outline(pdf)
        if outline.pages > MAX_PDF_PAGES:
            raise PdfError(
                f"the PDF has {outline.pages} pages, over the limit of {MAX_PDF_PAGES}; "
                "download it and use /import"
            )
        boundaries: list[ChapterBoundary] = []
        if outline.pages >= SPLIT_PAGES and outline.boundaries:
            boundaries = [
                ChapterBoundary(c.title, c.start_page)
                for c in plan_chapters(outline.boundaries, outline.pages, _MIN_CHAPTER_PAGES)
            ]
        chapters = await read_chapters(pdf, boundaries, outline.pages)
    title = " ".join(outline.title.split())
    if _NOT_A_TITLE.match(title):
        heading = re.search(r"^#{1,3} +(.+)$", chapters[0].markdown, re.M)
        title = re.sub(r"[*_`]", "", heading.group(1)).strip() if heading else ""
    return title, chapters

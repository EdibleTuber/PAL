"""Fetch web pages and web PDFs as text."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from agent_core.utils.fetcher import FetchError, FetchResult, URLFetcher, check_url_safety

MAX_PDF_BYTES = 25_000_000
MAX_PDF_PAGES = 200  # longer ones are books: slow to index, better split by /import
_CONVERT_SECONDS = 180
_SCRIPT = Path(__file__).with_name("pdf_text.py")
# What word processors put in the title field instead of a title.
_NOT_A_TITLE = re.compile(r"^(untitled.*|microsoft word.*|.*\.(docx?|tex|dvi|pdf|indd))?$", re.I)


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

    async def _fetch_pdf(self, url: str) -> FetchResult:
        raw = await self._download(url)
        async with self._converting:
            title, text = await _convert(raw)
        return FetchResult(
            url=url, title=title, text=text,
            content_hash=hashlib.sha256(raw).hexdigest(), byte_size=len(raw),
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


async def _convert(raw: bytes) -> tuple[str, str]:
    """(title, markdown) of a PDF, converted in a separate process."""
    with tempfile.TemporaryDirectory(prefix="pal-pdf-") as tmp:
        pdf, out = Path(tmp) / "in.pdf", Path(tmp) / "out.json"
        pdf.write_bytes(raw)
        # -I and the bare environment: no PAL settings or tokens reach the parser.
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(_SCRIPT), str(pdf), str(out), str(MAX_PDF_PAGES),
            cwd=tmp, env={"PATH": "/usr/bin:/bin", "HOME": tmp, "TMPDIR": tmp},
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            code = await asyncio.wait_for(proc.wait(), _CONVERT_SECONDS)
        except asyncio.TimeoutError:
            raise FetchError(f"PDF took longer than {_CONVERT_SECONDS}s to read") from None
        finally:
            if proc.returncode is None:  # timeout, or the turn was cancelled
                proc.kill()
                await proc.wait()
        if code != 0 or not out.is_file():
            raise FetchError("the PDF could not be read")
        result = json.loads(out.read_text(encoding="utf-8"))
    if result.get("error"):
        raise FetchError(result["error"])
    text = result["text"]
    if not text.strip():
        raise FetchError("the PDF has no text, only images")
    title = " ".join(result["title"].split())
    if _NOT_A_TITLE.match(title):
        heading = re.search(r"^#{1,3} +(.+)$", text, re.M)
        title = re.sub(r"[*_`]", "", heading.group(1)).strip() if heading else ""
    return title, text

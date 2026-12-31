"""Read PDFs, for /import and for research. Parsing runs in a separate process."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

from pal.pdf_structure import Chapter, ChapterBoundary, Outline, plan_chapters

_SCRIPT = Path(__file__).with_name("pdf_text.py")
_OUTLINE_SECONDS = 60


class PdfError(ValueError):
    """The PDF cannot be read. The message says why."""


async def read_outline(pdf: Path) -> Outline:
    """Page count, title and chapter candidates. Quick: converts nothing."""
    result = await _run("outline", pdf, seconds=_OUTLINE_SECONDS)
    boundaries = [ChapterBoundary(**b) for b in result.pop("boundaries")]
    return Outline(**result, boundaries=boundaries)


async def read_chapters(
    pdf: Path, boundaries: list[ChapterBoundary], pages: int,
) -> list[Chapter]:
    """The PDF's text by chapter, leaving no page out. Chapters without text are
    skipped. With no boundaries, one chapter holds everything."""
    chapters = plan_chapters(boundaries, pages)
    ranges = json.dumps([[c.start_page, c.end_page] for c in chapters])
    # Pages usually take well under a second.
    result = await _run("convert", pdf, ranges, seconds=120 + 3 * pages)
    for chapter, text in zip(chapters, result["texts"], strict=True):
        chapter.markdown = text
    chapters = [c for c in chapters if c.markdown.strip()]
    if not chapters:
        raise PdfError("the PDF has no text, only images")
    return chapters


async def _run(mode: str, pdf: Path, *args: str, seconds: float) -> dict:
    with tempfile.TemporaryDirectory(prefix="pal-pdf-") as tmp:
        out = Path(tmp) / "out.json"
        # -I and the bare environment: no PAL settings or tokens reach the parser.
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(_SCRIPT), mode, str(pdf.resolve()), str(out), *args,
            cwd=tmp, env={"PATH": "/usr/bin:/bin", "HOME": tmp, "TMPDIR": tmp},
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            code = await asyncio.wait_for(proc.wait(), seconds)
        except asyncio.TimeoutError:
            raise PdfError(f"the PDF took longer than {seconds:.0f}s to read") from None
        finally:
            if proc.returncode is None:  # timeout, or the turn was cancelled
                proc.kill()
                await proc.wait()
        if code != 0 or not out.is_file():
            raise PdfError("the PDF could not be read")
        result = json.loads(out.read_text(encoding="utf-8"))
    if result.get("error"):
        raise PdfError(result["error"])
    return result

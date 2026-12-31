"""Web PDFs: recognised, size- and address-checked, converted out of process."""
import asyncio
import os
from pathlib import Path

import httpx
import pymupdf
import pytest

from agent_core.utils.fetcher import FetchError
from pal import page_fetcher
from pal import pdf as pdf_module
from pal.page_fetcher import PageFetcher

BODY = "Passages are matched by meaning and by exact words, then merged by rank."


def _pdf(pages=1, title="", text=BODY, password=None) -> bytes:
    doc = pymupdf.open()
    for n in range(pages):
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), "Ranking Passages", fontsize=22)
            page.insert_text((72, 120), f"{text} Page {n + 1}.", fontsize=11)
    doc.set_metadata({"title": title})
    if password:
        return doc.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw=password, user_pw=password)
    return doc.tobytes()


@pytest.fixture
def web(monkeypatch):
    """Serve `web.reply`, or a redirect in `web.redirects`, and record the URLs asked for."""
    class Web:
        reply = httpx.Response(200)
        asked: list[str] = []
        redirects: dict[str, str] = {}
    state = Web()
    state.asked, state.redirects = [], {}

    def handle(request):
        state.asked.append(str(request.url))
        if to := state.redirects.get(str(request.url)):
            return httpx.Response(301, headers={"location": to})
        r = state.reply
        return httpx.Response(r.status_code, headers=r.headers, content=r.content)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(handle), **kw))
    # Names under .example never resolve; literal private addresses still fail.
    return state


def _serve(web, content, ctype="application/pdf", status=200, **headers):
    web.reply = httpx.Response(
        status, headers={"content-type": ctype, **headers}, content=content)


@pytest.fixture
def fetcher():
    return PageFetcher(max_bytes=2_000_000, timeout=5)


@pytest.mark.parametrize("url", [
    "https://site.example/paper.pdf", "https://site.example/paper.PDF?x=1",
    "https://site.example/download/7",
])
@pytest.mark.asyncio
async def test_a_pdf_is_read_by_name_or_by_content_type(web, fetcher, url):
    _serve(web, _pdf(title="Ranking in Practice"))
    page = await fetcher.fetch(url)
    assert BODY.split(",")[0] in page.text
    assert page.title == "Ranking in Practice" and page.url == url


@pytest.mark.parametrize("junk", ["", "Microsoft Word - final2.docx", "paper.tex", "Untitled-1"])
@pytest.mark.asyncio
async def test_a_junk_title_is_replaced_by_the_first_heading(web, fetcher, junk):
    _serve(web, _pdf(title=junk))
    assert (await fetcher.fetch("https://site.example/a.pdf")).title == "Ranking Passages"


@pytest.mark.asyncio
async def test_ordinary_pages_still_go_through_the_page_reader(web, fetcher):
    _serve(web, (
        f"<html><head><title>T</title></head><body><article><p>{BODY * 5}</p></article>"
        "</body></html>").encode(), "text/html")
    page = await fetcher.fetch("https://site.example/p")
    assert page.title == "T" and BODY in page.text


@pytest.mark.parametrize("content,status,why", [
    (b"<html>Please log in</html>", 200, "not one"),
    (b"%PDF-1.7\ngarbage", 200, "could not be read"),
    (_pdf(), 403, "HTTP 403"),
    (_pdf(), 302, "another site"),
    (_pdf(text=""), 200, "no text"),
    (_pdf(password="x"), 200, "password"),
])
@pytest.mark.asyncio
async def test_unusable_pdfs_say_why(web, fetcher, content, status, why):
    _serve(web, content, status=status, location="http://127.0.0.1/x")
    with pytest.raises(FetchError, match=why):
        await fetcher.fetch("https://site.example/a.pdf")
    assert web.asked == ["https://site.example/a.pdf"]


@pytest.mark.asyncio
async def test_too_large_or_too_long_is_refused(web, fetcher, monkeypatch):
    _serve(web, _pdf(pages=3))
    monkeypatch.setattr(page_fetcher, "MAX_PDF_PAGES", 2)
    with pytest.raises(FetchError, match="3 pages.*/import"):
        await fetcher.fetch("https://site.example/a.pdf")
    monkeypatch.setattr(page_fetcher, "MAX_PDF_BYTES", 100)
    with pytest.raises(FetchError, match="too large"):
        await fetcher.fetch("https://site.example/a.pdf")


@pytest.mark.asyncio
async def test_a_pdf_redirect_is_followed_only_within_the_site(web, fetcher):
    _serve(web, _pdf())
    web.redirects = {
        "http://site.example/a.pdf": "https://site.example/a.pdf",
        "https://site.example/b.pdf": "https://other.example/b.pdf",
    }
    assert BODY in (await fetcher.fetch("http://site.example/a.pdf")).text
    with pytest.raises(FetchError, match="another site"):
        await fetcher.fetch("https://site.example/b.pdf")
    assert "https://other.example/b.pdf" not in web.asked


async def test_private_addresses_are_never_asked(web, fetcher):
    _serve(web, _pdf())
    with pytest.raises(FetchError, match="private"):
        await fetcher.fetch("http://192.168.1.14/a.pdf")
    assert web.asked == []


def _fake_reader(tmp_path, monkeypatch, convert):
    """A script that outlines a one-page PDF, then runs `convert`."""
    script = tmp_path / "fake.py"
    script.write_text(
        "import json, os, sys, time\n"
        "def reply(**r): json.dump(r, open(sys.argv[3], 'w'))\n"
        "if sys.argv[1] == 'outline':\n"
        "    reply(pages=1, method='single-file', boundaries=[], sample='', title='T')\n"
        f"else:\n    {convert}\n")
    monkeypatch.setattr(pdf_module, "_SCRIPT", script)


@pytest.mark.asyncio
async def test_the_pdf_process_does_not_see_pals_environment(web, fetcher, tmp_path, monkeypatch):
    monkeypatch.setenv("PAL_MANAGER_TOKEN", "secret-token")
    _fake_reader(tmp_path, monkeypatch, "reply(texts=[repr(dict(os.environ))])")
    _serve(web, _pdf())
    page = await fetcher.fetch("https://site.example/a.pdf")
    assert "PATH" in page.text and "secret-token" not in page.text


@pytest.mark.asyncio
async def test_output_of_a_crashed_reader_is_not_used(web, fetcher, tmp_path, monkeypatch):
    _fake_reader(tmp_path, monkeypatch, "reply(texts=['half']); sys.exit(1)")
    _serve(web, _pdf())
    with pytest.raises(FetchError, match="could not be read"):
        await fetcher.fetch("https://site.example/a.pdf")


@pytest.mark.parametrize("how", ["timeout", "cancel"])
@pytest.mark.asyncio
async def test_a_stuck_reader_is_killed(tmp_path, monkeypatch, how):
    pidfile = tmp_path / "pid"
    _fake_reader(
        tmp_path, monkeypatch, f"open({str(pidfile)!r}, 'w').write(str(os.getpid())); time.sleep(20)")
    task = asyncio.create_task(
        pdf_module._run("convert", tmp_path / "a.pdf", seconds=1.5 if how == "timeout" else 15))
    if how == "cancel":
        while not (pidfile.exists() and pidfile.read_text()):
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(pdf_module.PdfError, match="longer than"):
            await task
    with pytest.raises(ProcessLookupError):
        os.kill(int(pidfile.read_text()), 0)


def _report(pages=12) -> bytes:
    doc = pymupdf.open(stream=_pdf(pages=pages, title="The Report"))
    doc.set_toc([[1, "Attacks", 3], [1, "Terms", 7], [1, "Defences", 8]])
    return doc.tobytes()


@pytest.mark.asyncio
async def test_only_a_long_pdf_is_split_and_no_page_is_lost(web, fetcher, monkeypatch):
    _serve(web, _report())
    assert (await fetcher.fetch("https://site.example/r.pdf")).chapters == []
    monkeypatch.setattr(page_fetcher, "SPLIT_PAGES", 12)
    page = await fetcher.fetch("https://site.example/r.pdf")
    assert [(c.title, c.page_range) for c in page.chapters] == [
        ("Front matter; Attacks", "p.1-p.6"), ("Terms; Defences", "p.7-p.12")]
    for n in range(12):
        [chapter] = [c for c in page.chapters if f"Page {n + 1}." in c.markdown]
        assert chapter.start_page <= n <= chapter.end_page

"""Integration tests for /import command."""
import asyncio
from pathlib import Path

import pytest

from agent_core.client import DaemonConnection as PalClient
from pal.config import Config

from tests.conftest import make_pal_agent, start_pal_daemon
from agent_core.inference import CompletionResult


@pytest.fixture()
async def import_daemon(socket_path, mock_inference_server, tmp_path):
    cfg = Config(
        inference_url=mock_inference_server,
        model="test-model",
        socket_path=socket_path,
        history_depth=50,
        vault_path=tmp_path / "vault",
        collection_id="vault",
        username="testuser",
        searxng_url=mock_inference_server,
        fetch_max_bytes=2_000_000,
        fetch_timeout=10,
    )
    daemon = make_pal_agent(cfg)
    task = await start_pal_daemon(daemon)
    for _ in range(100):
        if socket_path.exists():
            break
        await asyncio.sleep(0.01)
    yield daemon, tmp_path / "vault"
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass


def _place_csv(vault: Path, name: str, content: str) -> str:
    """Helper: place a CSV file in _inbox/ and return its relative path."""
    inbox = vault / "_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    csv_path = inbox / name
    csv_path.write_text(content)
    return f"_inbox/{name}"


@pytest.mark.asyncio
async def test_import_csv_creates_article(import_daemon, socket_path, monkeypatch):
    daemon, vault = import_daemon

    rel_path = _place_csv(
        vault, "employees.csv",
        "Name,Role,Department\nAlice,Engineer,Platform\nBob,Designer,Product\n"
    )

    client = PalClient(socket_path)
    await client.connect()
    resp = await client.command("import", rel_path)
    assert "sources/employees/" in resp.text
    await client.close()

    articles = list((vault / "sources" / "employees").glob("*.md"))
    assert len(articles) >= 1
    content = articles[0].read_text()
    assert "Alice" in content
    # Frontmatter should reflect source shape.
    assert "source_file: _inbox/employees.csv" in content
    assert "source_type: csv" in content
    assert "detection_method: headings" in content


@pytest.mark.asyncio
async def test_import_archives_source(import_daemon, socket_path, monkeypatch):
    daemon, vault = import_daemon

    rel_path = _place_csv(
        vault, "data.csv",
        "a,b\n1,2\n"
    )

    client = PalClient(socket_path)
    await client.connect()
    resp = await client.command("import", rel_path)
    await client.close()

    # Source has been moved to _inbox/done/
    assert not (vault / rel_path).exists()
    assert (vault / "_inbox" / "done" / "data.csv").exists()
    # Raw-sources output exists.
    assert (vault / "sources" / "data").exists()


@pytest.mark.asyncio
async def test_import_rejects_path_outside_the_inbox(import_daemon, socket_path):
    daemon, vault = import_daemon

    # Create a file outside _inbox/
    (vault / "Research").mkdir(parents=True, exist_ok=True)
    (vault / "Research" / "article.csv").write_text("A,B\n1,2\n")

    client = PalClient(socket_path)
    await client.connect()
    with pytest.raises(RuntimeError, match="_inbox/"):
        await client.command("import", "Research/article.csv")
    await client.close()


@pytest.mark.asyncio
async def test_import_rejects_unsupported_format(import_daemon, socket_path):
    daemon, vault = import_daemon
    inbox = vault / "_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "data.json").write_text('{"key": "value"}')

    client = PalClient(socket_path)
    await client.connect()
    with pytest.raises(RuntimeError, match="Unsupported"):
        await client.command("import", "_inbox/data.json")
    await client.close()


@pytest.mark.asyncio
async def test_import_empty_args(import_daemon, socket_path):
    daemon, vault = import_daemon
    client = PalClient(socket_path)
    await client.connect()
    with pytest.raises(RuntimeError, match="Usage"):
        await client.command("import", "")
    await client.close()


@pytest.mark.asyncio
async def test_import_path_traversal(import_daemon, socket_path):
    daemon, vault = import_daemon
    client = PalClient(socket_path)
    await client.connect()
    with pytest.raises(RuntimeError, match="Invalid"):
        await client.command("import", "_inbox/../../etc/passwd")
    await client.close()


@pytest.mark.asyncio
async def test_import_converts_underscores_to_hyphens_in_slug(import_daemon, socket_path, monkeypatch):
    """Filenames with underscores should produce hyphenated doc slugs."""
    daemon, vault = import_daemon

    rel_path = _place_csv(
        vault, "Agentic_Design_Patterns.csv",
        "Pattern,Description\nReAct,Reasoning and Acting\n"
    )

    client = PalClient(socket_path)
    await client.connect()
    resp = await client.command("import", rel_path)
    await client.close()

    # The doc slug should hyphenate the underscored filename.
    doc_dir = vault / "sources" / "agentic-design-patterns"
    assert doc_dir.exists()
    articles = list(doc_dir.glob("*.md"))
    assert len(articles) >= 1


@pytest.mark.asyncio
async def test_import_splits_multi_heading_document(import_daemon, socket_path, monkeypatch):
    """A document with multiple H1 headings should produce multiple articles."""
    daemon, vault = import_daemon

    # Create an HTML file with two H1 headings
    inbox = vault / "_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    md_file = inbox / "multi-chapter.html"
    md_file.write_text(
        "<html><body>"
        "<h1>Chapter One</h1><p>First chapter content with enough text to extract.</p>"
        "<h1>Chapter Two</h1><p>Second chapter content with enough text to extract.</p>"
        "</body></html>"
    )

    client = PalClient(socket_path)
    await client.connect()
    resp = await client.command("import", "_inbox/multi-chapter.html")
    await client.close()

    # Should have created 2 articles under sources/multi-chapter/
    articles = list((vault / "sources" / "multi-chapter").glob("*.md"))
    assert len(articles) == 2
    assert "2 section" in resp.text


@pytest.mark.asyncio
async def test_import_single_chunk_still_works(import_daemon, socket_path, monkeypatch):
    """A document with no headings still produces a single article."""
    daemon, vault = import_daemon

    rel_path = _place_csv(vault, "simple.csv", "A,B\n1,2\n3,4\n")

    client = PalClient(socket_path)
    await client.connect()
    resp = await client.command("import", rel_path)
    await client.close()

    articles = list((vault / "sources" / "simple").glob("*.md"))
    assert len(articles) == 1


@pytest.mark.asyncio
async def test_import_pdf_with_toc_produces_chapters(import_daemon, socket_path, tmp_path):
    import fitz

    daemon, vault = import_daemon

    # Build a synthetic PDF with a TOC and three trivial pages.
    pdf_path_on_disk = vault / "_inbox" / "test-book.pdf"
    pdf_path_on_disk.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    for i, title in enumerate(["Introduction page", "Pattern page", "Conclusion page"]):
        page = doc.new_page()
        page.insert_text((72, 72), title, fontsize=18)
        page.insert_text((72, 120), f"Body text for page {i + 1}.", fontsize=11)
    doc.set_toc([
        [1, "Introduction", 1],
        [1, "The Pattern", 2],
        [1, "Conclusion", 3],
    ])
    doc.save(str(pdf_path_on_disk))
    doc.close()

    client = PalClient(socket_path)
    await client.connect()
    resp = await client.command("import", "_inbox/test-book.pdf")
    await client.close()

    assert "detection: toc" in resp.text
    out_dir = vault / "sources" / "test-book"
    assert out_dir.exists()
    files = sorted(f.name for f in out_dir.glob("*.md"))
    assert files == ["01-introduction.md", "02-the-pattern.md", "03-conclusion.md"]

    # Archived source.
    assert not pdf_path_on_disk.exists()
    assert (vault / "_inbox" / "done" / "test-book.pdf").exists()

    # Frontmatter sanity on one chapter.
    first = (out_dir / "01-introduction.md").read_text()
    assert "source_type: pdf" in first
    assert "detection_method: toc" in first
    assert "section_range: p.1-p.1" in first


@pytest.mark.asyncio
async def test_import_pdf_keeps_the_pages_before_the_first_chapter(import_daemon, socket_path):
    import pymupdf

    _, vault = import_daemon
    path = vault / "_inbox" / "report.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    for text in ("The executive summary.", "First chapter.", "Second chapter."):
        doc.new_page().insert_text((72, 120), text, fontsize=11)
    doc.set_toc([[1, "One", 2], [1, "Two", 3]])
    doc.save(str(path))

    client = PalClient(socket_path)
    await client.connect()
    await client.command("import", "report.pdf")
    await client.close()
    out = vault / "sources" / "report"
    assert sorted(f.name for f in out.iterdir()) == ["01-front-matter.md", "02-one.md", "03-two.md"]
    assert "The executive summary." in (out / "01-front-matter.md").read_text()


@pytest.mark.asyncio
async def test_import_of_a_broken_pdf_says_so_and_leaves_it_in_the_inbox(import_daemon, socket_path):
    _, vault = import_daemon
    path = vault / "_inbox" / "bad.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.7 nonsense")
    client = PalClient(socket_path)
    await client.connect()
    with pytest.raises(RuntimeError, match="could not be read"):
        await client.command("import", "bad.pdf")
    await client.close()
    assert path.exists() and not list((vault / "sources").rglob("*.md"))


@pytest.mark.asyncio
async def test_import_pdf_llm_toc_fallback_runs_on_main(import_daemon, socket_path, tmp_path):
    """When LLM-TOC triggers, the batch backend raises, and the user
    picks 'main', the retry should succeed on the main inference."""
    import fitz
    from agent_core.inference import BatchUnavailableError, CompletionResult

    daemon, vault = import_daemon

    # Build a synthetic PDF with no TOC and flat typography so both
    # tier-1 and tier-2 return None, forcing tier-3 LLM-TOC.
    pdf_path = vault / "_inbox" / "no-structure.pdf"
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    for i in range(3):
        page = doc.new_page()
        page.insert_text((72, 72), f"uniform body for page {i}", fontsize=11)
    doc.save(str(pdf_path))
    doc.close()

    # Mock: batch raises BatchUnavailable; main returns an empty TOC
    # (which also results in single-file fallback — we just want to
    # confirm main was called, not batch).
    batch_calls = {"n": 0}
    main_calls = {"n": 0}

    async def batch_complete(messages, **kwargs):
        batch_calls["n"] += 1
        raise BatchUnavailableError("batch down")

    async def main_complete(messages, **kwargs):
        main_calls["n"] += 1
        import json
        return CompletionResult(type="text", content=json.dumps([]))

    from unittest.mock import AsyncMock
    daemon.batch_inference = AsyncMock()
    daemon.batch_inference.complete.side_effect = batch_complete
    daemon.batch_inference.is_batch = True
    daemon.inference.complete = main_complete

    # Auto-approve the BatchFallbackProposal with state="main" when it
    # arrives. We do this by patching _handle_connection's local
    # emit_proposal indirectly: intercept the writer.write path.
    # Simplest: patch approval_registry.create_proposal to immediately
    # mark the proposal as approved with state="main".
    import agent_core.approval_registry
    original_create = agent_core.approval_registry.ApprovalRegistry.create_proposal

    def auto_approve_create(self, *args, **kwargs):
        pid = original_create(self, *args, **kwargs)
        if kwargs.get("kind") == "batch_fallback":
            self.approve(pid, state="main")
        return pid

    monkeypatch_obj = pytest.MonkeyPatch()
    monkeypatch_obj.setattr(
        agent_core.approval_registry.ApprovalRegistry,
        "create_proposal",
        auto_approve_create,
    )
    try:
        client = PalClient(socket_path)
        await client.connect()
        resp = await client.command("import", "_inbox/no-structure.pdf")
        await client.close()
    finally:
        monkeypatch_obj.undo()

    assert batch_calls["n"] >= 1, "batch inference should have been attempted"
    assert main_calls["n"] >= 1, "main inference should have been the fallback"
    # Import succeeded to some form (either chapters or single-file); any
    # response text means we didn't crash on BatchUnavailableError.
    assert resp.text


def _build_flat_pdf(vault: Path, name: str) -> Path:
    """A 3-page PDF with no TOC and flat typography: tier-1 and tier-2
    structural detection return None, forcing tier-3 LLM-TOC."""
    import fitz

    pdf_path = vault / "_inbox" / name
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    for i in range(3):
        page = doc.new_page()
        page.insert_text((72, 72), f"uniform body for page {i}", fontsize=11)
    doc.save(str(pdf_path))
    doc.close()
    return pdf_path


@pytest.mark.asyncio
async def test_import_pdf_unanswered_fallback_proposal_expires_to_single_file(
    import_daemon, socket_path, tmp_path, monkeypatch,
):
    """A2: a batch_fallback proposal that is never answered must not hang
    the import forever. The wait must be bounded by the proposal's
    expires_at; on expiry the import degrades to single-file."""
    from datetime import datetime, timedelta, timezone

    import agent_core.approval_registry
    from agent_core.inference import BatchUnavailableError
    from unittest.mock import AsyncMock

    daemon, vault = import_daemon
    _build_flat_pdf(vault, "never-answered.pdf")

    async def batch_complete(messages, **kwargs):
        raise BatchUnavailableError("batch down")

    daemon.batch_inference = AsyncMock()
    daemon.batch_inference.complete.side_effect = batch_complete
    daemon.batch_inference.is_batch = True

    # Shorten the proposal's expiry so the bound is observable in-test;
    # never answer the proposal.
    original_create = agent_core.approval_registry.ApprovalRegistry.create_proposal

    def short_expiry_create(self, *args, **kwargs):
        pid = original_create(self, *args, **kwargs)
        self.get(pid).expires_at = (
            datetime.now(timezone.utc) + timedelta(seconds=0.4)
        )
        return pid

    monkeypatch.setattr(
        agent_core.approval_registry.ApprovalRegistry,
        "create_proposal",
        short_expiry_create,
    )

    client = PalClient(socket_path)
    await client.connect()
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        resp = await asyncio.wait_for(
            client.command("import", "_inbox/never-answered.pdf"), timeout=10,
        )
    except asyncio.TimeoutError:
        # Unblock the daemon-side wait so fixture teardown is clean.
        daemon.approval_registry.expire_stale()
        pytest.fail(
            "import hung on an unanswered batch_fallback proposal (A2)"
        )
    finally:
        await client.close()
    elapsed = loop.time() - started

    assert "single-file" in resp.text
    assert (vault / "sources" / "never-answered" / "full.md").exists()
    assert elapsed < 5, (
        f"import took {elapsed:.1f}s; wait not bounded by expires_at"
    )


@pytest.mark.asyncio
async def test_import_pdf_llm_toc_main_branch_failure_degrades_to_single_file(
    import_daemon, socket_path, tmp_path,
):
    """Q1: the 'main' branch of the batch-fallback flow must degrade to a
    single-file import when detection on the main inference fails, matching
    the retry branch's degradation semantics, instead of propagating and
    abandoning the import.

    Note: inference.complete errors are already swallowed inside
    detect_from_llm_toc (pdf_structure.py catches Exception and returns
    None), so the test drives an error that escapes tier 3's internal
    catch on the main-inference call (e.g. build_llm_sample, which runs
    outside that try).
    """
    from agent_core.inference import BatchUnavailableError
    from unittest.mock import AsyncMock

    import agent_core.approval_registry
    from pal import pdf_structure

    daemon, vault = import_daemon
    _build_flat_pdf(vault, "main-down.pdf")

    async def batch_complete(messages, **kwargs):
        raise BatchUnavailableError("batch down")

    daemon.batch_inference = AsyncMock()
    daemon.batch_inference.complete.side_effect = batch_complete
    daemon.batch_inference.is_batch = True

    # Auto-approve the BatchFallbackProposal with choice="main".
    original_create = agent_core.approval_registry.ApprovalRegistry.create_proposal

    def auto_approve_main(self, *args, **kwargs):
        pid = original_create(self, *args, **kwargs)
        if kwargs.get("kind") == "batch_fallback":
            self.approve(pid, state="main")
        return pid

    # Fail tier-3 detection on the main-inference call, after the internal
    # inference catch would have applied (escapes to the unguarded branch).
    real_llm_toc = pdf_structure.detect_from_llm_toc

    async def failing_main_llm_toc(doc, inference):
        if inference is daemon.inference:
            raise RuntimeError("tier-3 detection failed on main")
        return await real_llm_toc(doc, inference)

    monkeypatch_obj = pytest.MonkeyPatch()
    monkeypatch_obj.setattr(
        agent_core.approval_registry.ApprovalRegistry,
        "create_proposal",
        auto_approve_main,
    )
    monkeypatch_obj.setattr(
        pdf_structure, "detect_from_llm_toc", failing_main_llm_toc,
    )
    client = None
    try:
        client = PalClient(socket_path)
        await client.connect()
        resp = await client.command("import", "_inbox/main-down.pdf")
    finally:
        if client is not None:
            await client.close()
        monkeypatch_obj.undo()

    assert "single-file" in resp.text
    assert (vault / "sources" / "main-down" / "full.md").exists()

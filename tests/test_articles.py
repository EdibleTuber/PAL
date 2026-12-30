"""Articles are written, updated, merged and filed from their sources."""
import json
import re
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_core.utils.frontmatter import parse_frontmatter
from pal.articles import CHAT_BANNER, ArticleStore, load_article
from pal.reorg import Reorganizer
from pal.sources import save_source
from pal.tools.vault import DeleteFile, EditFile, MoveFile, ReplaceInFile
from pal.wiki import WikiManager


class _Model:
    """Cites every source it is given; answers the topic match with `match`."""

    match = "NONE"

    def __init__(self):
        self.matches, self.writes = [], []

    async def complete(self, messages, **kwargs):
        user = messages[-1]["content"]
        if "Which existing article" in user:
            self.matches.append(user)
            return SimpleNamespace(content=self.match, usage=None)
        if "check claims" in messages[0]["content"]:
            return SimpleNamespace(content="\n".join(f"C{i}: OK" for i in range(1, 9)), usage=None)
        self.writes.append(user)
        numbers = [ln.split("|")[0].strip() for ln in user.splitlines() if "| alpha" in ln]
        facts = [f"Fact [S{n}:{no}]" for n, no in enumerate(numbers, 1)]
        return SimpleNamespace(content="TITLE: Model Title\n\n## Overview\n\n" + "\n".join(facts), usage=None)


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(k, "t")
    for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(k, "t@example.invalid")
    vault = tmp_path / "vault"
    vault.mkdir()
    model, wiki = _Model(), WikiManager(vault)
    retrieval = AsyncMock()
    retrieval.trigger_reindex.return_value = {"job_id": "j"}
    store = ArticleStore(
        vault, wiki, model, SimpleNamespace(categorize=AsyncMock(return_value="AI")), retrieval)

    def source(n):
        return save_source(vault, url=f"https://e.com/{n}", title=f"P{n}", text=f"alpha {n}").path

    agent = SimpleNamespace(
        config=SimpleNamespace(vault_path=vault), wiki=wiki, retrieval=None, articles=store,
        reorganizer=Reorganizer(vault, wiki, store))
    return SimpleNamespace(
        vault=vault, model=model, store=store, wiki=wiki, source=source,
        ctx=SimpleNamespace(agent=agent), retrieval=retrieval)


async def _two(env):
    a = await env.store.write("Alpha", [env.source(1)])
    b = await env.store.write("Beta", [env.source(2)])
    (env.vault / a["article_path"]).rename(env.vault / "articles/AI/a.md")
    (env.vault / b["article_path"]).rename(env.vault / "articles/AI/b.md")
    return "articles/AI/a.md", "articles/AI/b.md"


async def test_new_article_is_filed_with_its_sources(env):
    s = env.source(1)
    out = await env.store.write("Alpha", [s, s])
    assert out["status"] == "created" and out["sources"] == [s]
    assert out["reindex"] == {"job_id": "j"}, "wait_for_reindex needs the job id"
    assert out["article_path"] == "articles/AI/model-title.md"
    meta, body = parse_frontmatter((env.vault / out["article_path"]).read_text())
    source_meta, _ = parse_frontmatter((env.vault / s).read_text())
    assert meta["sources"] == [{"path": s, "hash": source_meta["content_hash"]}]
    assert f"Sources: [1] {s}" in body
    env.retrieval.trigger_reindex.assert_awaited_with(paths=[str(env.vault / out["article_path"])])
    assert env.model.matches == [], "nothing to match against yet"


async def test_update_rewrites_from_old_and_new_sources(env):
    s1, s2 = env.source(1), env.source(2)
    first = await env.store.write("Alpha", [s1])
    path = env.vault / first["article_path"]
    path.write_text(path.read_text() + "\nBy hand\n")
    created = "2020-01-01T00:00:00+00:00"
    path.write_text(re.sub("created: .*", f"created: '{created}'", path.read_text()))
    env.model.match = "1"
    out = await env.store.write("Model Title again", [s2])
    assert (out["status"], out["article_path"]) == ("updated", first["article_path"])
    assert "alpha 1" in env.model.writes[-1] and "alpha 2" in env.model.writes[-1]
    assert "By hand" not in env.model.writes[-1]
    info = load_article(env.vault, first["article_path"])
    assert set(info.sources) == {s1, s2} and info.created == created
    log = subprocess.run(
        ["git", "log", "-p", "--", first["article_path"]], cwd=env.vault, capture_output=True, text=True)
    assert "+By hand" in log.stdout, "a hand edit must stay in the history"


@pytest.mark.parametrize("reply", ["NONE", "", "7", "0", "1 or 2"])
async def test_an_unclear_match_writes_a_new_article(env, reply):
    first = await env.store.write("Alpha", [env.source(1)])
    env.model.match = reply
    out = await env.store.write("Model Title", [env.source(2)])
    assert env.model.matches and out["status"] == "created"
    assert out["article_path"] != first["article_path"]


async def test_a_missing_source_stops_an_update(env):
    s1 = env.source(1)
    first = await env.store.write("Alpha", [s1])
    before = (env.vault / first["article_path"]).read_text()
    (env.vault / s1).unlink()
    env.model.match = "1"
    out = await env.store.write("Model Title", [env.source(2)])
    assert out["status"] == "error" and s1 in out["reason"]
    assert (env.vault / first["article_path"]).read_text() == before


async def test_reorg_merge_uses_both_articles_sources(env):
    """The old merge always failed: it passed no source to the compiler."""
    a, b = await _two(env)
    (env.vault / "notes").mkdir()
    (env.vault / "notes/n.md").write_text(f"---\ntitle: N\n---\n\n[x]({a})\n")
    env.wiki.git_commit("setup")
    [row] = await env.ctx.agent.reorganizer.execute_operations_async(
        [{"type": "merge", "src": a, "dst": b}])
    assert (row["status"], row["references_rewritten"]) == ("ok", 1), row
    assert not (env.vault / a).exists()
    assert len(load_article(env.vault, b).sources) == 2
    assert f"]({b})" in (env.vault / "notes/n.md").read_text()
    shown = subprocess.run(["git", "log", "--oneline", "--", a], cwd=env.vault, capture_output=True, text=True)
    assert shown.stdout.count("\n") >= 2


async def test_a_failed_merge_changes_nothing(env):
    a, b = await _two(env)
    (env.vault / a).write_text("---\ntitle: A\n---\n\nNo sources\n")
    before = (env.vault / b).read_text()
    [row] = await env.ctx.agent.reorganizer.execute_operations_async(
        [{"type": "merge", "src": a, "dst": b}])
    assert row["status"] == "error" and "no sources" in row["reason"]
    assert (env.vault / a).exists() and (env.vault / b).read_text() == before


async def test_combine_writes_a_third_article(env):
    a, b = await _two(env)
    out = await env.store.combine([a, b], "articles/AI/both.md", "Both")
    assert (out["status"], out["article_path"], out["title"]) == ("created", "articles/AI/both.md", "Both")
    assert (env.vault / a).exists() and len(load_article(env.vault, "articles/AI/both.md").sources) == 2


@pytest.mark.parametrize("target", [
    "articles/AI/a.md", "articles/top.md", "notes/x.md", "articles/../sources/x.md", "../x.md", "articles/AI/x.txt"])
async def test_combine_refuses_a_bad_target(env, target):
    a, b = await _two(env)
    writes = len(env.model.writes)
    out = await env.store.combine([a, b], target, "Both")
    assert out["status"] == "error" and len(env.model.writes) == writes


async def test_promoted_note_is_marked_and_never_an_update_target(env):
    (env.vault / "notes").mkdir()
    (env.vault / "notes/n.md").write_text("---\ntitle: N\n---\n\nMy thoughts\n")
    out = await env.store.promote_note("notes/n.md", 'My: "odd" title')
    meta, body = parse_frontmatter((env.vault / out["article_path"]).read_text())
    assert meta["title"] == 'My: "odd" title' and body.strip().startswith(CHAT_BANNER)
    assert "My thoughts" in body and (env.vault / "notes/n.md").exists()
    env.model.match = "1"
    assert (await env.store.write("My odd title", [env.source(1)]))["status"] == "created"
    assert (await env.store.promote_note("notes/../sources/x.md", "T"))["status"] == "error"


async def test_article_titles_reach_the_matcher_as_data(env):
    await env.store.write("Alpha", [env.source(1)])
    env.model.match = "1"
    await env.store.write("Model Title", [env.source(2)])
    asked = env.model.matches[-1]
    assert asked.index("<untrusted-content") < asked.index("1. Model Title") < asked.index("</untrusted-content")


@pytest.mark.parametrize("spelling", ["{}", "articles/../{}", "./{}"])
async def test_no_tool_changes_a_source(env, spelling):
    s = env.source(1)
    (env.vault / "articles").mkdir()
    before = (env.vault / s).read_text()
    path = spelling.format(s)
    for tool, args in [
        (EditFile, {"path": path, "content": "x"}),
        (ReplaceInFile, {"path": path, "old_string": "alpha", "new_string": "x"}),
        (MoveFile, {"src": path, "dst": "notes/x.md"}),
    ]:
        assert json.loads(await tool().run(args, env.ctx))["status"] == "error", tool.name
    assert (env.vault / s).read_text() == before


async def test_a_cited_source_cannot_be_deleted(env):
    s, unused = env.source(1), env.source(2)
    await env.store.write("Alpha", [s])
    out = json.loads(await DeleteFile().run({"path": f"./{s}"}, env.ctx))
    assert out["status"] == "error" and "articles/AI/model-title.md" in out["reason"]
    assert json.loads(await DeleteFile().run({"path": unused}, env.ctx))["status"] == "deleted"


async def test_editing_an_article_keeps_its_sources(env):
    s = env.source(1)
    path = (await env.store.write("Alpha", [s]))["article_path"]
    assert json.loads(await EditFile().run({"path": path, "content": "New"}, env.ctx))["status"] == "updated"
    assert set(load_article(env.vault, path).sources) == {s}


async def test_lint_reports_changed_and_missing_sources(env):
    s1, s2 = env.source(1), env.source(2)
    await env.store.write("Alpha", [s1, s2])
    assert env.wiki.lint() == []
    save_source(env.vault, url="https://e.com/1", title="P1", text="other")
    (env.vault / s2).unlink()
    issues = [i["issue"] for i in env.wiki.lint()]
    assert len(issues) == 2
    assert any("changed" in i and s1 in i for i in issues) and any("nusable" in i for i in issues)


def test_index_lists_articles_and_notes_but_not_sources(env):
    env.source(1)
    env.wiki.write_article("notes/n.md", "N", "x")
    assert [a["path"] for a in env.wiki.list_articles()] == ["notes/n.md"]

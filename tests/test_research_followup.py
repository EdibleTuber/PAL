"""PAL reads what research saved before it may propose more.

Observed live: PAL saved 13 pages, ignored them, and proposed the same research
again in the same turn.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_core.inference import CompletionResult, ToolCall
from pal.researcher import ResearchReport, ResearchResult
from tests.test_research_refusal import (  # noqa: F401  (fixtures)
    _always_propose, _chat, _new_ctx, _proposal_call, agent, user,
)

DONE = CompletionResult(type="text", content="All covered.")


def _call(name, /, **arguments):
    return CompletionResult(type="tool_calls", tool_calls=[
        ToolCall(id=f"{name}-{id(arguments)}", name=name, arguments=arguments)])


@pytest.fixture()
def research(agent, user):  # noqa: F811
    """An agent whose user approves everything and whose research finds pages."""
    user.answer = "approve"
    report = ResearchReport(results=[ResearchResult(topic="t")], total_saved=2)
    agent.researcher.research_topics = AsyncMock(return_value=report)
    agent.report = report
    return agent


def _script(agent, *steps):  # noqa: F811
    """Replies in order. "research" runs the last approved proposal."""
    steps = list(steps)

    async def complete(*args, **kwargs):
        step = steps.pop(0)
        if step == "research":
            [pid] = [p for p, v in agent.approval_registry._proposals.items() if v.status == "approved"]
            return _call("research_topic", proposal_id=pid)
        return step

    agent.inference.complete = AsyncMock(side_effect=complete)


def _tool_results(ctx):
    return [m["content"] for m in ctx.conversation.messages if m["role"] == "tool"]


async def test_a_second_proposal_without_reading_does_not_reach_the_user(research, user):  # noqa: F811
    _script(research, _proposal_call(0), "research", _proposal_call(1), DONE)
    ctx = _new_ctx(research, user)
    [msg] = await _chat(research, ctx)
    assert len(user.asked) == 1 and msg.text == "All covered."
    after_research, refused = _tool_results(ctx)[1:]
    for result in (after_research, refused):  # our instruction is outside the boundary
        assert "read the sources" in result.split("</untrusted-content>")[1]
    assert "have not been read yet" in refused


@pytest.mark.parametrize("reading", [
    ("cat", {"path": "_index.md"}), ("grep", {"pattern": "x"}), ("lookup_name", {"name": "x"}), ("read_lines", {"path": "_index.md"})])
async def test_after_reading_pal_may_propose_a_follow_up(research, user, reading):  # noqa: F811
    name, args = reading
    _script(research, _proposal_call(0), "research", _call(name, **args), _proposal_call(1), DONE)
    await _chat(research, _new_ctx(research, user))
    assert len(user.asked) == 2


async def test_listing_files_is_not_reading_them(research, user):  # noqa: F811
    _script(research, _proposal_call(0), "research", _call("ls", path="."), _proposal_call(1), DONE)
    await _chat(research, _new_ctx(research, user))
    assert len(user.asked) == 1


async def test_a_model_that_never_reads_is_stopped(research, user):  # noqa: F811
    _script(research, _proposal_call(0), "research", *[_proposal_call(n) for n in range(1, 40)])
    ctx = _new_ctx(research, user)
    [msg] = await _chat(research, ctx)
    assert len(user.asked) == 1 and "stopped" in msg.text
    assert research.inference.complete.await_count == 4


async def test_no_follow_up_is_needed(research, user):  # noqa: F811
    _script(research, _proposal_call(0), "research", DONE)
    [msg] = await _chat(research, _new_ctx(research, user))
    assert msg.text == "All covered." and len(user.asked) == 1


async def test_research_that_found_nothing_leaves_nothing_to_read(research, user):  # noqa: F811
    research.report.total_saved = 0
    _script(research, _proposal_call(0), "research", _proposal_call(1), DONE)
    await _chat(research, _new_ctx(research, user))
    assert len(user.asked) == 2

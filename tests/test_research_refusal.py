"""A declined or expired research proposal ends research for that turn.

Observed live: the model answered each decline with a near-identical proposal,
so the user was asked again and again within a single turn.
"""
import json
from datetime import datetime, timedelta, timezone
from itertools import count
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from agent_core.agent import HandlerContext
from agent_core.conversation import Conversation
from agent_core.inference import CompletionResult, ToolCall
from agent_core.protocol import ChatMessage, ErrorMessage, ResponseMessage, decode_message
from pal.config import Config
from pal.tools.research import ProposeResearch

from tests.conftest import make_pal_agent


class _Writer:
    def __init__(self) -> None:
        self.written: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.written.append(data)

    async def drain(self) -> None:
        pass


class _User:
    """Answers each proposal as it is emitted, and remembers what was asked."""

    def __init__(self, registry) -> None:
        self.registry = registry
        self.answer = "decline"
        self.asked: list = []

    async def __call__(self, msg) -> None:
        self.asked.append(msg)
        if self.answer == "decline":
            self.registry.decline(msg.proposal_id)
        elif self.answer == "approve":
            self.registry.approve(msg.proposal_id)
        elif self.answer == "edit":
            self.registry.edit(msg.proposal_id, new_topic="edited")
        elif self.answer == "ignore":
            self.registry.get(msg.proposal_id).expires_at = (
                datetime.now(timezone.utc) - timedelta(seconds=1)
            )


@pytest.fixture()
def agent(tmp_path: Path):
    agent = make_pal_agent(Config(
        socket_path=tmp_path / "pal.sock", vault_path=tmp_path / "vault",
    ))
    agent.decide_mode = lambda conv: "on"
    agent.system_prompt = lambda ctx: "SYS"
    agent.scanner.maybe_scan = AsyncMock()
    return agent


@pytest.fixture()
def user(agent):
    return _User(agent.approval_registry)


def _new_ctx(agent, user, conversation=None) -> HandlerContext:
    """A fresh context, as Daemon._handle_connection builds for every message."""
    return HandlerContext(
        conversation=conversation or Conversation(history_depth=500),
        channel_id="test", writer=_Writer(), agent=agent, emit=user,
    )


def _proposal_call(n: int) -> CompletionResult:
    return CompletionResult(type="tool_calls", tool_calls=[ToolCall(
        id=f"c{n}", name="propose_research",
        arguments={"topic": f"QLoRA guide v{n}", "rationale": "find guides"},
    )])


def _always_propose(agent) -> None:
    ids = count()
    agent.inference.complete = AsyncMock(side_effect=lambda *a, **k: _proposal_call(next(ids)))


async def _chat(agent, ctx) -> list:
    yielded = [m async for m in agent.handle_chat(ChatMessage(text="research QLoRA"), ctx)]
    written = [decode_message(raw.rstrip(b"\n")) for raw in ctx.writer.written]
    return [m for m in written + yielded if isinstance(m, (ResponseMessage, ErrorMessage))]


@pytest.mark.parametrize("answer", ["decline", "ignore"])
async def test_model_that_keeps_proposing_asks_the_user_only_once(agent, user, answer):
    user.answer = answer
    _always_propose(agent)
    ctx = _new_ctx(agent, user)

    messages = await _chat(agent, ctx)

    assert len(user.asked) == 1
    assert [type(m) for m in messages] == [ResponseMessage]
    assert "instead" in messages[0].text
    # One call to propose, one that ignores the refusal, then the turn is over.
    assert agent.inference.complete.await_count == 2


async def test_stopped_turn_leaves_every_tool_call_answered(agent, user):
    _always_propose(agent)
    ctx = _new_ctx(agent, user)
    await _chat(agent, ctx)

    history = ctx.conversation.messages
    called = [c["id"] for m in history for c in m.get("tool_calls") or []]
    answered = [m["tool_call_id"] for m in history if m["role"] == "tool"]
    assert called and called == answered
    assert history[-1]["role"] == "assistant" and history[-1]["content"]


async def test_model_that_accepts_the_refusal_gets_to_reply(agent, user):
    agent.inference.complete = AsyncMock(side_effect=[
        _proposal_call(0), CompletionResult(type="text", content="Okay, what next?"),
    ])
    messages = await _chat(agent, _new_ctx(agent, user))
    assert [m.text for m in messages] == ["Okay, what next?"]


async def test_next_message_may_propose_again(agent, user):
    _always_propose(agent)
    conversation = Conversation(history_depth=500)
    await _chat(agent, _new_ctx(agent, user, conversation))
    asked_before = len(user.asked)
    await _chat(agent, _new_ctx(agent, user, conversation))
    assert len(user.asked) == asked_before + 1


@pytest.mark.parametrize("answer", ["approve", "edit"])
async def test_accepted_proposal_does_not_block_a_later_one(agent, user, answer):
    user.answer = answer
    ctx = _new_ctx(agent, user)
    for topic in ("first", "second"):
        result = json.loads(await ProposeResearch().run(
            {"topic": topic, "rationale": "r"}, ctx,
        ))
        assert result["status"] == "approved"
    assert len(user.asked) == 2


@pytest.mark.parametrize("answer,status", [("decline", "declined"), ("ignore", "expired")])
async def test_refusal_tells_the_model_to_stop_outside_the_boundary(
    agent, user, answer, status,
):
    user.answer = answer
    _always_propose(agent)
    ctx = _new_ctx(agent, user)
    await _chat(agent, ctx)

    results = [m["content"] for m in ctx.conversation.messages if m["role"] == "tool"]
    assert f'"status": "{status}"' in results[0]
    for result in results:
        inside, _, after = result.rpartition("</untrusted-content>")
        assert "Do not propose" in after
        assert "Do not propose" not in inside


async def test_a_broken_search_is_not_asked_about_again(agent, user):
    """Observed live: with search down, the model proposed the same research 12
    times and then saved a note from its own general knowledge."""
    user.answer = "approve"
    agent.websearch.search = agent.researcher.websearch.search = AsyncMock(
        side_effect=ConnectionError("no route"))
    n = count()

    def reply(messages, *a, **k):
        last = messages[-1]["content"]
        if '"approved"' in last:
            pid = json.loads(last[last.index("{"):last.rindex("}") + 1])["proposal_id"]
            return CompletionResult(type="tool_calls", tool_calls=[ToolCall(
                id=f"r{next(n)}", name="research_topic", arguments={"proposal_id": pid})])
        return _proposal_call(next(n))

    agent.inference.complete = AsyncMock(side_effect=reply)
    ctx = _new_ctx(agent, user)
    messages = await _chat(agent, ctx)

    assert len(user.asked) == 1
    assert "Web search isn't working" in messages[-1].text
    results = [m["content"] for m in ctx.conversation.messages if m["role"] == "tool"]
    assert "no route" in results[1]
    assert "general knowledge" in results[1].rpartition("</untrusted-content>")[2]

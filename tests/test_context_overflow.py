"""PAL's side of agent_core 1.14 context compaction.

agent_core raises ContextOverflowError while assembling a request that cannot
fit even after compaction. PAL has to turn that into a readable error and route
/learn through the same budget as chat.
"""
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent_core.compaction import CompactionRunner, estimate_messages
from agent_core.conversation import Conversation
from agent_core.inference import CompletionResult, ToolCall
from agent_core.protocol import ChatMessage, ErrorMessage, ResponseMessage, decode_message
from pal.commands.domain import Learn
from pal.config import Config

from tests.conftest import make_pal_agent

WINDOW = 32_768
OVERSIZED = "x " * 100_000  # ~50k tokens at agent_core's 4 chars/token


class _Writer:
    def __init__(self) -> None:
        self.written: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.written.append(data)

    async def drain(self) -> None:
        pass


@pytest.fixture()
def turn(tmp_path: Path):
    """(agent, ctx) with a real Conversation and a real CompactionRunner."""
    cfg = Config(
        socket_path=tmp_path / "pal.sock",
        vault_path=tmp_path / "vault",
        context_window_tokens=WINDOW,
    )
    agent = make_pal_agent(cfg)
    agent.decide_mode = lambda conv: "on"
    agent.system_prompt = lambda ctx: "SYS"
    agent.scanner.maybe_scan = AsyncMock()
    agent.batch_inference = None
    agent.inference.complete = AsyncMock(
        return_value=CompletionResult(type="text", content="done"),
    )
    runner = CompactionRunner(
        config=cfg, channel_id="test", history_dir=tmp_path / "history",
        agent=agent, store_provider=lambda: None,
    )

    ctx = MagicMock()
    ctx.agent = agent
    ctx.conversation = Conversation(history_depth=50, compactor=runner)
    ctx.channel_id = "test"
    ctx.writer = _Writer()
    return agent, ctx


async def _chat(agent, ctx, text: str) -> list:
    """Every terminal message the client would receive for one turn."""
    ctx.writer.written.clear()
    yielded = [m async for m in agent.handle_chat(ChatMessage(text=text), ctx)]
    written = [decode_message(raw.rstrip(b"\n")) for raw in ctx.writer.written]
    return [m for m in written + yielded if isinstance(m, (ResponseMessage, ErrorMessage))]


def _assert_readable_overflow(messages: list) -> None:
    assert [type(m) for m in messages] == [ErrorMessage]
    assert "too large" in messages[0].error
    assert "32,768" in messages[0].error
    assert "irreducible" not in messages[0].error


async def test_oversized_message_gets_a_readable_error(turn):
    agent, ctx = turn
    _assert_readable_overflow(await _chat(agent, ctx, OVERSIZED))
    agent.inference.complete.assert_not_awaited()


async def test_channel_works_again_after_an_oversized_message(turn):
    agent, ctx = turn
    await _chat(agent, ctx, OVERSIZED)
    messages = await _chat(agent, ctx, "hi")
    assert [type(m) for m in messages] == [ResponseMessage]


async def test_overflow_from_tool_results_gets_a_readable_error(turn):
    """Many medium results in one turn: each is below the size agent_core will
    stub, and one turn cannot be split, so the total cannot be reduced."""
    agent, ctx = turn
    agent.tool_executor.run = AsyncMock(return_value="y" * 16_000)
    agent.inference.complete = AsyncMock(return_value=CompletionResult(
        type="tool_calls",
        tool_calls=[ToolCall(id=f"c{i}", name="cat", arguments={}) for i in range(10)],
    ))
    _assert_readable_overflow(await _chat(agent, ctx, "read ten articles"))


async def test_chat_reply_cap_matches_the_budgeted_reply_size(turn):
    agent, ctx = turn
    agent.config.max_response_tokens = 2_000
    await _chat(agent, ctx, "hi")
    assert agent.inference.complete.await_args.kwargs["max_tokens"] == 2_000


async def test_learn_stays_inside_the_context_window(turn):
    agent, ctx = turn
    agent.inference.complete = AsyncMock(
        return_value=CompletionResult(type="text", content="NONE"),
    )
    for i in range(20):
        ctx.conversation.add_user(f"question {i} " + "q" * 6_000)
        ctx.conversation.add_assistant(f"answer {i} " + "a" * 6_000)

    out = [m async for m in Learn().run("", ctx)]

    assert [type(m) for m in out] == [ResponseMessage]
    call = agent.inference.complete.await_args
    sent = call.args[0]
    assert estimate_messages(sent) + call.kwargs["max_tokens"] <= WINDOW
    assert "answer 19" in sent[-1]["content"], "the newest exchange must survive"


async def test_learn_reports_an_oversized_conversation(turn):
    agent, ctx = turn
    ctx.conversation.add_user(OVERSIZED)
    _assert_readable_overflow([m async for m in Learn().run("", ctx)])
    agent.inference.complete.assert_not_awaited()

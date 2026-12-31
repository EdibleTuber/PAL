"""A reply that is empty or cut off is never passed off as an answer.

Observed live: the model spent its whole reply limit thinking after a research
run, and the user got no answer.
"""
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from agent_core.agent import HandlerContext
from agent_core.conversation import Conversation
from agent_core.inference import CompletionResult, StreamEnd, ToolCall, Usage
from agent_core.protocol import ChatMessage, ErrorMessage, ResponseMessage, decode_message
from pal.agent import CUT_OFF, NO_ANSWER
from pal.config import Config

from tests.conftest import make_pal_agent


class _Writer:
    def __init__(self):
        self.written = []

    def write(self, data):
        self.written.append(data)

    async def drain(self):
        pass


@pytest.fixture()
def agent(tmp_path: Path):
    agent = make_pal_agent(Config(
        socket_path=tmp_path / "pal.sock", vault_path=tmp_path / "vault",
    ))
    agent.system_prompt = lambda ctx: "SYS"
    agent.scanner.maybe_scan = AsyncMock()
    agent.inference.default_model = "m"
    return agent


def _usage(tokens):
    return Usage(prompt_tokens=10, completion_tokens=tokens, total_tokens=10 + tokens, model="m")


def _text(content, tokens=5, reasoning=None):
    return CompletionResult(type="text", content=content, reasoning=reasoning, usage=_usage(tokens))


CALL = ToolCall(id="c1", name="ls", arguments={"path": "."})


def _calls():
    return CompletionResult(type="tool_calls", tool_calls=[CALL], usage=_usage(5))


async def _chat(agent, where, replies):
    """Send one message whose reply under test comes first, streamed, or after a
    tool call. Returns (response messages, conversation, the model calls)."""
    agent.decide_mode = lambda conv: "auto" if where == "streamed" else "on"
    first, *rest = replies

    async def stream(*args, **kwargs):
        if first.content:
            yield first.content
        yield StreamEnd(finish_reason="stop", chunks_yielded=1, usage=first.usage)

    agent.inference.stream = stream
    before = {"streamed": [], "first": [first], "after a tool": [_calls(), first]}[where]
    agent.inference.complete = AsyncMock(side_effect=before + rest)
    conv = Conversation(history_depth=50)
    ctx = HandlerContext(conversation=conv, channel_id="test", writer=_Writer(), agent=agent)
    out = [m async for m in agent.handle_chat(ChatMessage(text="hi"), ctx)]
    out += [decode_message(raw.rstrip(b"\n")) for raw in ctx.writer.written]
    calls = agent.inference.complete.await_args_list[len(before):]
    return [m for m in out if isinstance(m, (ResponseMessage, ErrorMessage))], conv, calls


everywhere = pytest.mark.parametrize("where", ["streamed", "first", "after a tool"])


@everywhere
@pytest.mark.parametrize("blank", ["", " \n", None])
async def test_an_empty_reply_is_retried_once_without_thinking(agent, where, blank):
    stuck = _text(blank, tokens=agent.config.max_response_tokens, reasoning="hmm " * 1000)
    [msg], conv, [retry] = await _chat(agent, where, [stuck, _text("Here it is.")])
    assert msg.text == conv.messages[-1]["content"] == "Here it is."
    assert not msg.reasoning  # the runaway thinking is not shown either
    assert retry.kwargs["reasoning"] == "off" and retry.kwargs["tools"]


@everywhere
async def test_two_empty_replies_are_admitted(agent, where):
    [msg], conv, calls = await _chat(agent, where, [_text(""), _text("")])
    assert msg.text == conv.messages[-1]["content"] == NO_ANSWER and len(calls) == 1


@everywhere
async def test_a_retry_may_call_tools(agent, where):
    [msg], conv, _ = await _chat(agent, where, [_text(""), _calls(), _text("Found it.")])
    assert msg.text == "Found it."
    assert conv.messages[-2]["role"] == "tool"


@everywhere
async def test_a_reply_that_was_cut_off_says_so(agent, where):
    limit = agent.config.max_response_tokens
    [msg], _, calls = await _chat(agent, where, [_text("The first half", tokens=limit)])
    assert msg.text == "The first half" + CUT_OFF and not calls


@everywhere
async def test_a_normal_reply_is_left_alone(agent, where):
    [msg], _, calls = await _chat(agent, where, [_text("Hello.", reasoning="greet")])
    assert msg.text == "Hello." and not calls

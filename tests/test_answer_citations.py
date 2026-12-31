"""An answer from vault files that cites none of them is revised once."""
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from agent_core.agent import HandlerContext
from agent_core.conversation import Conversation
from agent_core.inference import CompletionResult, ToolCall, Usage
from agent_core.protocol import ChatMessage
from pal.config import Config
from pal.prompts.system import CHECK_ANSWER

from tests.conftest import make_pal_agent

UNCITED = "Run frida-pm update. " * 40
CITED = "Run frida-pm install (sources/pm.md:12-14)."


def _text(content, tokens=10):
    return CompletionResult(
        type="text", content=content,
        usage=Usage(prompt_tokens=1, completion_tokens=tokens, total_tokens=1 + tokens))


async def _turn(tmp_path: Path, *replies, tool="cat"):
    """Run a turn with one tool call; return (shown text, history, model calls, tools shown)."""
    agent = make_pal_agent(Config(
        socket_path=tmp_path / "pal.sock", vault_path=tmp_path / "vault"))
    agent.scanner.maybe_scan = AsyncMock()
    agent.tool_executor.run = AsyncMock(return_value="12: frida-pm install")
    agent.decide_mode = lambda conv: "on"
    call = CompletionResult(type="tool_calls", tool_calls=[ToolCall(id="1", name=tool, arguments={})])
    agent.inference.complete = AsyncMock(side_effect=[call, *replies])
    sent = []

    class Writer:
        def write(self, data):
            sent.append(json.loads(data))

        async def drain(self):
            pass

    conversation = Conversation(history_depth=500)
    ctx = HandlerContext(
        conversation=conversation, channel_id="test", writer=Writer(), agent=agent, emit=AsyncMock())
    async for message in agent.handle_chat(ChatMessage(text="go"), ctx):
        raise AssertionError(message)
    history = [m["content"] for m in conversation.get_messages_for_api(system_prompt="")]
    return (
        [m["text"] for m in sent if m.get("type") == "response"], history,
        agent.inference.complete.await_args_list, [m["tool"] for m in sent if "tool" in m],
    )


async def test_an_uncited_answer_is_revised_before_it_is_shown(tmp_path):
    shown, history, calls, tools = await _turn(tmp_path, _text(UNCITED), _text(CITED))
    assert shown == [CITED]
    assert calls[-1].args[0][-2:] == [
        {"role": "assistant", "content": UNCITED}, {"role": "user", "content": CHECK_ANSWER}]
    assert tools == ["cat", "check_answer"]
    # Neither the first try nor the request to check it stays in the conversation.
    assert history[-1] == CITED
    assert UNCITED not in history and CHECK_ANSWER not in history


@pytest.mark.parametrize("reply, tool", [
    pytest.param(UNCITED + CITED, "cat", id="already cites"),
    pytest.param("Nothing in the vault covers that.", "search_vault", id="short"),
    pytest.param(UNCITED, "ls", id="read nothing"),
])
async def test_other_answers_are_left_alone(tmp_path, reply, tool):
    shown, _, calls, _ = await _turn(tmp_path, _text(reply), tool=tool)
    assert shown == [reply]
    assert len(calls) == 2


@pytest.mark.parametrize("second", [
    pytest.param(RuntimeError("server gone"), id="failed"),
    pytest.param(_text(UNCITED + "again"), id="still uncited"),
    pytest.param(_text(""), id="empty"),
    pytest.param(_text(CITED, tokens=10**9), id="cut off"),
    pytest.param(CompletionResult(type="tool_calls", tool_calls=[]), id="more tools"),
])
async def test_the_first_answer_stands_when_the_check_does_not_help(tmp_path, second):
    shown, _, calls, _ = await _turn(tmp_path, _text(UNCITED), second)
    assert shown == [UNCITED]
    assert len(calls) == 3

"""The answer after a tool-using turn must reach the user.

The daemon streams only the first model call. If that call says something and
then calls tools, the streamed text is a preamble and the answer arrives only in
ResponseMessage. Both clients used to treat any streamed text as the answer.
"""
import io
from contextlib import nullcontext
from unittest.mock import MagicMock

import pytest
from rich.console import Console

import pal.cli as cli
from agent_core.protocol import ResponseMessage, StreamChunkMessage, ToolProgressMessage
from pal.discord_interactions import DiscordStreamProcessor

PREAMBLE = "Let me check the vault first."
ANSWER = "What would you like to do instead?"

TOOL_TURN = [
    StreamChunkMessage(token="Let me check "),
    StreamChunkMessage(token="the vault first."),
    ToolProgressMessage(tool="search_vault", arguments={"query": "q"}),
    ResponseMessage(text=ANSWER, reasoning="thinking"),
]
PLAIN_TURN = [
    StreamChunkMessage(token="What would you like "),
    StreamChunkMessage(token="to do instead?"),
    ResponseMessage(text=ANSWER),
]


async def _stream(messages):
    for m in messages:
        yield m


async def _discord(messages) -> str:
    processor = DiscordStreamProcessor(
        channel=MagicMock(), triggerer_id="u", bot=MagicMock(), client=MagicMock(),
    )
    _, text = await processor.run(_stream(messages))
    return text


async def _cli(messages, monkeypatch) -> str:
    out = io.StringIO()
    inputs = ["hello"]

    class _Client:
        async def connect(self):
            pass

        async def close(self):
            pass

        def chat(self, text, channel_id=None):
            return _stream(messages)

    class _Session:
        async def prompt_async(self, _prompt):
            if not inputs:
                raise EOFError
            return inputs.pop(0)

    monkeypatch.setattr(cli, "load_config", lambda: MagicMock(socket_path="/unused"))
    monkeypatch.setattr(cli, "PalClient", lambda path: _Client())
    monkeypatch.setattr(cli, "PromptSession", _Session)
    monkeypatch.setattr(cli, "Console", lambda *a, **k: Console(file=out, width=120))
    monkeypatch.setattr(cli, "patch_stdout", lambda: nullcontext())
    await cli.run_repl()
    return out.getvalue()


async def test_discord_shows_the_answer_not_the_preamble():
    text = await _discord(TOOL_TURN)
    assert text.endswith(ANSWER)
    assert PREAMBLE not in text


async def test_discord_shows_a_plain_streamed_answer_once():
    assert await _discord(PLAIN_TURN) == ANSWER


async def test_cli_shows_the_answer_after_the_preamble(monkeypatch):
    out = await _cli(TOOL_TURN, monkeypatch)
    assert out.count(PREAMBLE) == 1
    assert out.count(ANSWER) == 1
    assert out.index(PREAMBLE) < out.index(ANSWER)


async def test_cli_shows_a_plain_streamed_answer_once(monkeypatch):
    out = await _cli(PLAIN_TURN, monkeypatch)
    assert out.count(ANSWER) == 1

"""Tool lines from before a proposal must appear above it, not below."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent_core.protocol import ResponseMessage, ToolProgressMessage
from pal.discord_interactions import DiscordStreamProcessor
from pal.protocol import BatchFallbackProposal, ResearchProposalMessage

SEARCH = ToolProgressMessage(tool="search_vault", arguments={"query": "qlora"})
RESEARCH = ResearchProposalMessage(proposal_id="p", topic="t", depth=3, rationale="r")
FALLBACK = BatchFallbackProposal(proposal_id="b", caller="categorizer", context="c", original_request={})


async def _run(proposal, fail_text=False):
    """Returns (what the channel received in order, leftover progress, text)."""
    sent: list[str] = []

    async def send(content=None, *, embed=None, view=None):
        if embed is not None:
            sent.append("PROPOSAL")
        elif fail_text:
            raise RuntimeError("discord unavailable")
        else:
            sent.append(content)
        return MagicMock(id=1)

    bot = MagicMock(active_proposals={})
    processor = DiscordStreamProcessor(
        channel=MagicMock(send=send, id=2), triggerer_id="u", bot=bot,
        client=MagicMock(send=AsyncMock()),
    )

    async def stream():
        yield SEARCH
        yield proposal
        yield ResponseMessage(text="answer")

    progress, text = await processor.run(stream())
    return sent, progress, text


@pytest.mark.parametrize("proposal", [RESEARCH, FALLBACK], ids=["research", "batch_fallback"])
async def test_earlier_tool_lines_are_posted_above_the_proposal(proposal):
    sent, progress, text = await _run(proposal)
    assert len(sent) == 2
    assert "qlora" in sent[0] and sent[1] == "PROPOSAL"
    assert progress == [], "already posted, so the reply must not repeat them"
    assert text == "answer"


async def test_failing_to_post_tool_lines_does_not_block_the_proposal():
    sent, progress, text = await _run(RESEARCH, fail_text=True)
    assert sent == ["PROPOSAL"]
    assert progress == [SEARCH], "unposted lines still go out with the reply"
    assert text == "answer"

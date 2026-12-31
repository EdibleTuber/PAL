"""PAL research tools — propose-then-execute with user approval gating."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from agent_core.tools.base import Tool

if TYPE_CHECKING:
    from agent_core.agent import HandlerContext


_REFUSED_INSTRUCTION = (
    "Do not propose more research in this turn. Ask the user what they want "
    "to do instead."
)


_SEARCH_DOWN_INSTRUCTION = (
    "Web search is not working. Do not propose more research in this turn, and "
    "do not write from general knowledge instead. Tell the user what failed."
)


_READ_FIRST_INSTRUCTION = (
    "Next, read the sources on this topic, both the new ones and those already in "
    "the vault. Then decide for yourself whether they cover what the user needs. "
    "If they do, say so and carry on with the request. Only if something that "
    "matters is missing, propose research on exactly that."
)

READING_TOOLS = frozenset(
    {"cat", "grep", "search_vault", "read_lines", "head", "tail", "lookup_name"})


def note_tool_use(tool_name: str, ctx) -> None:
    """Remember that PAL has looked at the vault since its last research run."""
    if tool_name in READING_TOOLS:
        ctx.research_unread = 0


def research_stopped(ctx) -> str:
    """What to tell the user once the model proposes research again after a
    refusal or a failed search, or keeps doing so without reading what the last
    run saved. Empty while it has not.

    The state lives on ctx because the daemon builds one per message: it resets
    with the user's next message and cannot reach another channel's turn.
    """
    reason = getattr(ctx, "research_stopped", "")
    return reason if isinstance(reason, str) else ""


def refusal_note(tool_name: str, ctx) -> str:
    """The refusal instruction, for PAL to put outside the untrusted boundary."""
    if tool_name == "propose_research" and getattr(ctx, "research_refused", False) is True:
        return f"\n\n{_REFUSED_INSTRUCTION}"
    if getattr(ctx, "search_down", False) is True and tool_name in (
        "propose_research", "research_topic",
    ):
        return f"\n\n{_SEARCH_DOWN_INSTRUCTION}"
    if _unread(ctx) and tool_name in ("propose_research", "research_topic"):
        return f"\n\n{_READ_FIRST_INSTRUCTION}"
    return ""


def _unread(ctx) -> int:
    """0 once PAL has read since the last run, else 1 plus its early proposals."""
    count = getattr(ctx, "research_unread", 0)
    return count if isinstance(count, int) else 0


_SAVED = {
    "new": "new", "updated": "text changed, saved again", "unchanged": "already in the vault",
}


def _format_research_report(report) -> str:
    """Format a ResearchReport for the LLM."""
    lines = [
        f"Research finished: {report.total_saved} new or changed pages saved, "
        f"{report.total_known} already in the vault, "
        f"{report.total_failed} could not be read."
    ]
    if report.total_failed:
        lines.append("Some sites refuse automated readers. That is normal, not a fault.")
    for result in report.results:
        lines.append(f"\nTopic: {result.topic}")
        for question in result.questions:
            lines.append(f"  looked for: {question}")
        if result.search_error:
            lines.append(f"  ! search failed: {result.search_error}")
        elif result.flagged:
            lines.append("  ! nothing that fits the topic could be saved")
        if result.rejected:
            lines.append(f"  {result.rejected} pages found were left out as less relevant")
        for source in result.sources:
            marker = "+" if source.status == "ok" else "x"
            lines.append(f"  {marker} {source.title}")
            lines.append(f"    {source.url}")
            if source.path:
                if len(source.files) > 1:
                    lines.append(
                        f"    saved by chapter ({_SAVED[source.saved]}); read the chapters that fit:")
                    lines += [f"      source: {f}" for f in source.files]
                else:
                    lines.append(f"    source: {source.path} ({_SAVED[source.saved]})")
            if source.notes.updated:
                lines.append(
                    "    line numbers corrected in: " + ", ".join(source.notes.updated))
            if source.notes.stale:
                lines.append(
                    "    lines cited in these notes have changed or are gone; tell the user: "
                    + ", ".join(source.notes.stale))
            if source.error:
                lines.append(f"    error: {source.error}")
        if not result.indexed:
            lines.append(
                "  search_vault may not find the new pages yet; open them by path.")
    return "\n".join(lines)


logger = logging.getLogger(__name__)


class ProposeResearch(Tool):
    name = "propose_research"
    description = (
        "Propose a web research run. Provide either `topic` (single string) "
        "for one topic, or `topics` (array of strings) for a batch with "
        "cross-topic URL deduplication. Exactly one is required. Emits a "
        "proposal to the user and blocks until they approve, decline, or "
        "edit it. Returns a JSON object with the final status and proposal_id. "
        "Use research_topic to execute an approved proposal."
    )
    parameters = {
        "type": "object",
        "properties": {
            "topic": {
                "type": "string",
                "description": "Single topic string. Use this OR `topics`, not both.",
            },
            "topics": {
                "type": "array",
                "items": {"type": "string"},
                "description": "List of topics for batch research with cross-topic URL dedup. Use this OR `topic`, not both.",
            },
            "depth": {
                "type": "integer",
                "description": "Most new sources to save per topic (1-10, default 3).",
            },
            "rationale": {
                "type": "string",
                "description": (
                    "Shown to the user, in one or two sentences: what the vault "
                    "already has on this, and what is missing."
                ),
            },
        },
        "required": ["rationale"],
    }
    requires = ("approval_registry",)

    async def run(self, args: dict, ctx: "HandlerContext") -> str:
        from pal.protocol import ResearchProposalMessage

        if ctx.agent.approval_registry is None:
            return "Error: research proposals are not available in this session."

        rationale = args.get("rationale", "").strip()
        if not rationale:
            return "Error: 'rationale' parameter is required."

        raw_topic = args.get("topic", "")
        topic = raw_topic.strip() if isinstance(raw_topic, str) else ""
        raw_topics = args.get("topics")
        topics: list[str] = []
        if isinstance(raw_topics, list):
            topics = [t.strip() for t in raw_topics if isinstance(t, str) and t.strip()]

        if not topic and not topics:
            return "Error: provide exactly one of 'topic' or 'topics'."
        if topic and topics:
            return "Error: provide exactly one of 'topic' or 'topics'."
        if raw_topics is not None and isinstance(raw_topics, list) and not topics:
            return "Error: 'topics' must be a non-empty list of non-empty strings."

        depth = int(args.get("depth", 3))
        depth = max(1, min(depth, 10))

        if getattr(ctx, "research_refused", False) is True:
            ctx.research_stopped = (
                "The research wasn't approved, so I've stopped. "
                "What would you like me to do instead?"
            )
            return "Error: the user did not approve research in this turn."
        if getattr(ctx, "search_down", False) is True:
            ctx.research_stopped = (
                "Web search isn't working right now, so I've stopped. "
                "Nothing new was saved."
            )
            return "Error: web search is not working."
        if unread := _unread(ctx):
            if unread > 1:
                ctx.research_stopped = (
                    "The research is done and its pages are saved. I tried to search "
                    "again before reading them, so I've stopped. Ask me to read them, "
                    "or tell me what to look for next."
                )
            ctx.research_unread = unread + 1
            return "Error: the pages from the last research run have not been read yet."

        ar = ctx.agent.approval_registry

        if topics:
            # Multi-topic mode: build human-readable summary and store list.
            if len(topics) <= 3:
                summary = f"{len(topics)} topics: " + ", ".join(topics)
            else:
                first_three = ", ".join(topics[:3])
                summary = f"{len(topics)} topics: {first_three}, ..."
            proposal_id = ar.create_proposal(
                topic=summary, depth=depth, rationale=rationale, topics=topics,
            )
        else:
            # Single-topic mode (unchanged).
            proposal_id = ar.create_proposal(
                topic=topic, depth=depth, rationale=rationale,
            )

        proposal = ar.get(proposal_id)
        await ctx.emit(ResearchProposalMessage(
            proposal_id=proposal_id,
            topic=proposal.topic,
            depth=depth,
            rationale=rationale,
            topics=topics if topics else None,
        ))
        # Block until the user signals a terminal status (or expiry).
        remaining = (proposal.expires_at - datetime.now(timezone.utc)).total_seconds()
        try:
            await asyncio.wait_for(proposal.event.wait(), timeout=max(0.1, remaining))
        except asyncio.TimeoutError:
            ar.expire_stale()

        final = ar.get(proposal_id)
        result = {"proposal_id": proposal_id, "status": final.status}
        if final.status == "declined":
            edited = ar.get_successor(proposal_id)
            if edited is not None:
                result = {
                    "proposal_id": edited.proposal_id,
                    "status": "approved",
                    "topic": edited.topic,
                    "depth": edited.depth,
                }
                if edited.topics:
                    result["topics"] = list(edited.topics)
        elif final.status == "approved":
            result["topic"] = final.topic
            result["depth"] = final.depth
            if final.topics:
                result["topics"] = list(final.topics)
        if result["status"] != "approved":
            ctx.research_refused = True
        return json.dumps(result)


class ResearchTopic(Tool):
    name = "research_topic"
    description = (
        "Execute a research run previously approved via "
        "propose_research. Searches the web for the topic and saves the full "
        "text of the pages that fit under sources/. Takes a minute or more. Requires "
        "a proposal_id from an approved (unused, unexpired) "
        "proposal. Returns a structured report."
    )
    parameters = {
        "type": "object",
        "properties": {
            "proposal_id": {
                "type": "string",
                "description": "proposal_id returned by propose_research.",
            },
        },
        "required": ["proposal_id"],
    }
    requires = ("approval_registry", "researcher")

    async def run(self, args: dict, ctx: "HandlerContext") -> str:
        proposal_id = args.get("proposal_id", "").strip()
        if not proposal_id:
            return "Error: 'proposal_id' parameter is required."
        if ctx.agent.approval_registry is None or ctx.agent.researcher is None:
            return "Error: research execution is not available in this session."

        ar = ctx.agent.approval_registry
        proposal = ar.get(proposal_id)
        if proposal is None:
            return f"Error: unknown proposal_id: {proposal_id}"
        if proposal.status == "pending":
            return "Error: proposal is not approved yet."
        if proposal.status == "declined":
            return "Error: proposal was declined."
        if proposal.status == "expired":
            return "Error: proposal expired; ask the user to propose again."
        if proposal.status == "consumed":
            return "Error: proposal was already used. Each proposal is single-use."
        if proposal.status != "approved":
            return f"Error: proposal in unexpected state: {proposal.status}"

        # Consume first so even an exception during run() prevents reuse.
        ar.consume(proposal_id)

        try:
            topics = proposal.topics if proposal.topics else [proposal.topic]
            report = await ctx.agent.researcher.research_topics(
                topics, depth=proposal.depth,
            )
        except Exception as exc:
            return f"Research error: {exc}"

        if report.results and all(r.search_error for r in report.results):
            ctx.search_down = True
        elif report.total_saved or report.total_known:
            ctx.research_unread = 1

        # The vault's history then holds every version of a page that changed.
        wiki = getattr(ctx.agent, "wiki", None)
        if wiki is not None:
            try:
                wiki.git_commit(f"research: {', '.join(topics)}")
            except Exception as exc:
                logger.warning("git commit failed after research: %s", exc)

        return _format_research_report(report)

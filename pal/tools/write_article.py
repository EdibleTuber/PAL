"""PAL article tool: write or update an article from saved sources."""
from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_core.tools.base import Tool

if TYPE_CHECKING:
    from agent_core.agent import HandlerContext


class WriteArticle(Tool):
    name = "write_article"
    description = (
        "Write one article from the full text of saved sources, with a citation "
        "for each claim. If an article already covers the topic, that article is "
        "rewritten from its old sources plus these. Takes a minute or more. "
        "Pass every source on the topic in one call. Returns JSON: status is "
        "created, updated, insufficient (the sources do not cover the topic) or "
        "error."
    )
    parameters = {
        "type": "object",
        "properties": {
            "topic": {
                "type": "string",
                "description": "What the article is about, as specific as the sources allow.",
            },
            "source_paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Paths under sources/, from research_topic, search_vault or ls. "
                    "Do not guess them."
                ),
            },
        },
        "required": ["topic", "source_paths"],
    }
    requires = ("articles",)

    async def run(self, args: dict, ctx: "HandlerContext") -> str:
        topic = str(args.get("topic") or "").strip()
        paths = args.get("source_paths")
        if not topic:
            return "Error: 'topic' parameter is required."
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
            return "Error: 'source_paths' must be a non-empty list of paths."
        return json.dumps(await ctx.agent.articles.write(topic, paths))

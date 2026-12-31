"""Plan web research: what to find out, and what to search for.

Web queries leave this machine, so the call that writes them sees only the topic
the user approved, never vault text, which can include private notes. Whether
the vault already covers something is PAL's call, before it proposes research.
"""
import json
import logging
import re
from dataclasses import dataclass
from datetime import date

from agent_core.boundary import SANITIZATION_SYSTEM_PROMPT

logger = logging.getLogger(__name__)

MAX_QUESTIONS = 4
_MAX_LINE = 300


@dataclass(frozen=True)
class Question:
    text: str
    query: str


async def plan(topic: str, inference) -> list[Question]:
    """Questions that cover the topic, each with a first web query.

    Falls back to the topic itself, so research still runs without a plan.
    """
    reply = await _ask(inference, (
        f"Today is {date.today():%d %B %Y}. Plan web research on this topic:\n{topic}\n\n"
        f"Write 2 to {MAX_QUESTIONS} questions that together cover what someone needs to "
        "know about it. Stay on this exact topic. Each question must stand on its own "
        "and be answerable from one good web page. For each, write one web search "
        "query: a few key words that such a page would contain, including the "
        "topic's own name. Make the queries differ from each other. Where you are not "
        "sure of a name, setting or number, ask for it instead of stating one.\n\n"
        'Reply with only JSON: [{"question": "...", "query": "..."}]'
    ))
    questions = [
        Question(_line(item.get("question")), _line(item.get("query")))
        for item in _json_list(reply) if isinstance(item, dict)
    ]
    questions = [q for q in questions if q.text and q.query][:MAX_QUESTIONS]
    if not questions:
        logger.warning("Research plan unusable, searching for the topic: %.200r", reply)
        return [Question(topic, topic)]
    return questions


async def _ask(inference, user: str) -> str:
    try:
        result = await inference.complete([
            {"role": "system", "content": SANITIZATION_SYSTEM_PROMPT},
            {"role": "user", "content": user},
        ], reasoning="off", max_tokens=1_000)
    except Exception as exc:
        logger.warning("Research planning call failed: %s", exc)
        return ""
    return result.content if isinstance(result.content, str) else ""


def _json_list(reply: str) -> list:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", reply.strip())
    try:
        value = json.loads(text)
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def _line(value) -> str:
    return " ".join(value.split())[:_MAX_LINE] if isinstance(value, str) else ""

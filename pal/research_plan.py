"""Plan web research: what to find out, what to search for, what is covered.

Web queries leave this machine, so the calls that write them see only the topic
the user approved and what those calls wrote themselves. Vault text, which can
include private notes, goes only to `answered`, and all that comes back from it
is question numbers.
"""
import json
import logging
import re
from dataclasses import dataclass
from datetime import date

from agent_core.boundary import SANITIZATION_SYSTEM_PROMPT, generate_guid, wrap_untrusted
from agent_core.utils.sanitizer import sanitize
from pal.source_picker import parse_numbers

logger = logging.getLogger(__name__)

MAX_QUESTIONS = 4
_MAX_LINE = 300
_MAX_PASSAGE = 1_600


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


async def new_queries(
    topic: str, open_questions: list[str], tried: list[str], inference,
) -> list[str]:
    """One different query for each question the first searches left open."""
    listing = "\n".join(f"{n}. {q}" for n, q in enumerate(open_questions, 1))
    reply = await _ask(inference, (
        f"These questions about \"{topic}\" are still open after some web searches:\n"
        f"{listing}\n\nQueries already tried:\n" + "\n".join(f"- {q}" for q in tried)
        + "\n\nWrite one new web search query for each question, in order. Use other "
        "words than the queries already tried: another name for the thing, a more "
        "specific term, or the kind of page that would answer it.\n\n"
        'Reply with only a JSON list of strings: ["...", "..."]'
    ))
    seen = {q.lower() for q in tried}
    queries = []
    for query in map(_line, _json_list(reply)):
        if query and query.lower() not in seen:
            seen.add(query.lower())
            queries.append(query)
    return queries[:len(open_questions)]


async def answered(question: str, passages: list[str], inference) -> bool:
    """Whether the passages answer the question. False if that is unclear."""
    if not passages:
        return False
    guid = generate_guid()
    listing = "\n\n".join(
        f"Passage {n}:\n{_clean(p, guid)}" for n, p in enumerate(passages, 1)
    )
    reply = await _ask(inference, (
        f"Question: {question}\n\n"
        "Could someone answer the main point of this question from the passages "
        "below, taken together? They need not cover every detail. Passages that "
        "only mention the subject, or are about a different product, version or "
        "subject, do not count.\n\n"
        "If so, reply with only a JSON list of the passages that answer it, such "
        "as [2, 3]. If not, reply [].\n\n"
        + wrap_untrusted(listing, guid)
    ))
    return bool(parse_numbers(reply, len(passages)))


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


def _clean(text: str, guid: str) -> str:
    cleaned = sanitize(text, guid=guid, min_chars=0).text[:_MAX_PASSAGE]
    # sanitize() works in one pass, so a nested token could survive it.
    return cleaned.replace("<", "(").replace(">", ")")

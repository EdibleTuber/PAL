"""Write an article from full sources, with every section tied to its sources.

The model cites as [S1:12-14]: source number and file lines. Code checks each
citation against the real file and rewrites it as [1:12-14], and ends each
section with the paths behind its numbers. A search returns part of an article,
so the paths have to travel with the section; written out in every citation they
would crowd out the text being searched.

A second call then compares each claim with the lines it cites, and code removes
the claims those lines do not support.

A source too long for one call is read in sections. Each section yields cited
notes, and the article is written from the notes.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from agent_core.boundary import (
    SANITIZATION_SYSTEM_PROMPT, generate_guid, wrap_untrusted,
)
from agent_core.utils.sanitizer import sanitize
from pal.sources import Source
from pal.title_cleanup import parse_title_and_body

logger = logging.getLogger(__name__)

# Material up to this size, about 20k tokens, goes to the writer whole.
DIRECT_CHARS = 80_000
# Longer material is read in sections of this size, each giving notes.
SECTION_CHARS = 30_000
MIN_SECTION_CHARS = 2_000
MAX_NOTES_TOKENS = 4_000
MAX_ARTICLE_TOKENS = 6_000
MAX_CHECK_TOKENS = 4_000
CLAIMS_PER_CHECK = 40

_CITE_RULES = (
    "Source lines look like `12| text`, where 12 is the line number. Cite as "
    "[S1:12] or [S1:12-14]: the source label, then only the lines that state "
    "the fact. For two sources write [S1:12; S2:40-41].\n"
)

_NOTES_PROMPT = SANITIZATION_SYSTEM_PROMPT + """
Your task: take notes on one part of a source for an article on the topic the user gives.

- One fact per bullet, each ending with its citation.
- Keep names, numbers, versions, commands and code exactly as written.
- Skip menus, adverts, cookie notices and anything not about the topic.
- If nothing in this part is about the topic, reply with exactly: NONE

""" + _CITE_RULES

_ARTICLE_PROMPT = SANITIZATION_SYSTEM_PROMPT + """
Your task: write a reference article on the topic the user gives, for a knowledge base that is searched one passage at a time.

- Use ONLY facts from the material. Add nothing from your own knowledge.
- End every paragraph and every bullet with its citation, the overview included. Text without a citation is deleted.
- Where sources disagree, say so and cite both.
- Keep names, numbers, versions, commands and code exactly as written.
- Leave out anything that is not about the topic.
- If the material does not cover the topic, reply with exactly: INSUFFICIENT: <one sentence why>

Format: the first line is `TITLE: <title, at most 80 characters>`. Then `## Overview`, then more `##` sections. Name each section after what it covers, so the heading makes sense alone: "Choosing a LoRA rank", not "Key concepts".

""" + _CITE_RULES

_CHECK_PROMPT = SANITIZATION_SYSTEM_PROMPT + """
Your task: check claims against the source lines they cite. For each claim you get the claim, then the lines.

A claim is WRONG if the lines contradict it, reverse it, or do not say it. Rewording and leaving out detail are fine.

Reply with exactly one line per claim, in order, and nothing else. For a supported claim: `C3: OK`. For a wrong one: `C3: WRONG: <what the lines say instead>`.
"""


class WriteError(RuntimeError):
    """No usable article came back. The message says why."""


@dataclass
class Draft:
    title: str
    body: str
    cited: list[str]  # source paths, in order of first use
    bad_citations: int = 0  # pointed at a source or line that does not exist
    dropped_sections: list[str] = field(default_factory=list)  # had no citation
    removed_claims: list[str] = field(default_factory=list)  # not in the cited lines
    cut_short: bool = False  # the article hit the length limit


class ArticleWriter:
    def __init__(
        self, inference, *, direct_chars: int = DIRECT_CHARS,
        section_chars: int = SECTION_CHARS, max_body_chars: int = 150_000,
    ) -> None:
        self.inference = inference
        self.max_body_chars = max_body_chars
        self.direct_chars = min(direct_chars, max_body_chars)
        self.section_chars = min(section_chars, max_body_chars)

    async def write(self, topic: str, sources: list[Source]) -> Draft:
        """Write one article from all of `sources`. Raises WriteError."""
        if not sources:
            raise WriteError("no sources given")
        guid = generate_guid()
        numbered = {f"S{n}": _numbered(s, guid) for n, s in enumerate(sources, 1)}
        material = {label: "\n".join(lines) for label, lines in numbered.items()}
        if sum(map(len, material.values())) > self.direct_chars:
            material = {}
            for label, lines in numbered.items():
                notes = [
                    await self._notes(topic, label, part, guid)
                    for part in _sections(lines, self.section_chars)
                ]
                if any(notes):
                    material[label] = "\n".join(filter(None, notes))
            if not material:
                raise WriteError("the sources do not cover the topic")
            size = sum(map(len, material.values()))
            if size > self.max_body_chars:
                raise WriteError(
                    f"too much material for one article ({size} characters of "
                    "notes); use fewer sources"
                )
        reply, cut = await self._ask(
            _ARTICLE_PROMPT,
            f"Topic: {topic}\n\nMaterial:\n\n" + "\n\n".join(
                f"{label}:\n{wrap_untrusted(text, guid)}"
                for label, text in material.items()
            ),
            MAX_ARTICLE_TOKENS,
        )
        # Usually the first line, but it can follow an "article" that only says
        # the topic is missing.
        refusal = re.search(r"^\W*INSUFFICIENT:\s*(.*)", reply, re.M)
        if refusal:
            raise WriteError(refusal.group(1).strip() or "the sources do not cover the topic")
        title, body = parse_title_and_body(reply)
        body, bad = _resolve(body, sources)
        wrong = await self._check(body, sources, guid)
        draft = _finish((title or topic).strip()[:120], body, bad, wrong, sources)
        draft.cut_short = cut
        return draft

    async def _check(self, body: str, sources: list[Source], guid: str) -> list[_Claim]:
        """The claims in `body` that their cited lines do not support."""
        claims = _claims(body, sources)
        # The model overlooks small changes to numbers and names; code does not.
        wrong = _invented(claims, sources)
        texts = [
            f"C{n}: {c.text}\nLines:\n{_clean(c.evidence, guid)}"
            for n, c in enumerate(claims, 1)
        ]
        while texts:
            batch, size = [], 0
            while texts and len(batch) < CLAIMS_PER_CHECK and (
                not batch or size + len(texts[0]) <= self.section_chars
            ):
                size += len(texts[0])
                batch.append(texts.pop(0))
            reply, _ = await self._ask(
                _CHECK_PROMPT, wrap_untrusted("\n\n".join(batch), guid), MAX_CHECK_TOKENS,
            )
            for found in re.finditer(r"^\W*C(\d+)\W+WRONG\b", reply, re.M):
                n = int(found.group(1))
                if 1 <= n <= len(claims) and claims[n - 1] not in wrong:
                    wrong.append(claims[n - 1])
        return wrong

    async def _notes(self, topic: str, label: str, part: str, guid: str) -> str:
        reply, cut = await self._ask(
            _NOTES_PROMPT,
            f"Topic: {topic}\n\nPart of {label}:\n" + wrap_untrusted(part, guid),
            MAX_NOTES_TOKENS,
        )
        if cut and len(part) >= MIN_SECTION_CHARS:
            # More facts than fit in one reply: read the part again in halves.
            halves = _sections(part.split("\n"), len(part) // 2 + 1)
            notes = [await self._notes(topic, label, half, guid) for half in halves]
            return "\n".join(filter(None, notes))
        return "" if reply.strip(" .`").upper() == "NONE" else reply

    async def _ask(self, system: str, user: str, max_tokens: int) -> tuple[str, bool]:
        """The reply, and whether it was cut off at the token limit."""
        result = await self.inference.complete(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            reasoning="off", max_tokens=max_tokens,
        )
        text = _strip_boundary(result.content or "").strip()
        if not text:
            raise WriteError("the model returned nothing")
        used = getattr(result.usage, "completion_tokens", None)
        cut = isinstance(used, int) and used >= max_tokens
        if cut:
            # It stops mid-sentence, so drop the unfinished last line.
            logger.warning("Reply hit the %d token limit", max_tokens)
            text = text.rpartition("\n")[0].strip() or text
        return text, cut


def _clean(text: str, guid: str) -> str:
    """Sanitize until nothing changes: removing one token can form another."""
    while True:
        cleaned = sanitize(text, guid, min_chars=0, max_tokens=len(text) + 1).text
        if cleaned == text:
            return text
        text = cleaned


def _numbered(source: Source, guid: str) -> list[str]:
    title = " ".join(source.title.split())
    out = [f"Title: {title}"] if title else []
    # Clean the text as a whole: line breaks survive, so numbers still match.
    lines = _clean("\n".join(source.lines), guid).split("\n")
    out += [
        f"{n}| {line}" for n, line in enumerate(lines, source.first_line)
        if line.strip()
    ]
    out[0] = _clean(out[0], guid)
    return out


def _sections(lines: list[str], limit: int) -> list[str]:
    """Group whole lines up to `limit`. A longer line is cut, keeping its number."""
    out: list[str] = []
    group: list[str] = []
    size = 0
    for line in lines:
        prefix = line[: line.find("| ") + 2] if re.match(r"\d+\| ", line) else ""
        while line:
            piece, line = line[:limit], line[limit:]
            if line and prefix:
                line = prefix + line
            if group and size + len(piece) + 1 > limit:
                out.append("\n".join(group))
                group, size = [], 0
            group.append(piece)
            size += len(piece) + 1
    if group:
        out.append("\n".join(group))
    return out


def _strip_boundary(text: str) -> str:
    return re.sub(r"</?untrusted-content[^>\n]*>", "", text)


_BRACKET = re.compile(r"\[(S\d+\b[^\[\]\n]*)\](?!\()")
_ITEM = re.compile(
    r"(?:S(?P<s>\d+)\s*:?\s*)?(?:(?:L|lines?\s*)?(?P<a>\d+)(?:\s*[-\u2013]\s*L?(?P<b>\d+))?)?",
    re.I,
)


# After _resolve: [S1:12, 14-15; S2:3], and every reference exists.
_RESOLVED = re.compile(r"\[(S\d+:[\dS:;, -]+)\]")


def _resolve(body: str, sources: list[Source]) -> tuple[str, int]:
    """Put citations in one form, without those that point at nothing."""
    bad = 0

    def one(match: re.Match) -> str:
        nonlocal bad
        spans: dict[int, list[str]] = {}
        current = 0
        for raw in re.split(r"[;,]", match.group(1)):
            item = _ITEM.fullmatch(raw.strip())
            if item is None or not raw.strip():
                return match.group(0)  # not a citation, e.g. "[S3 bucket]"
            if item["s"]:
                current = int(item["s"])
            known = 1 <= current <= len(sources)
            first = int(item["a"] or 0)
            last = int(item["b"] or first)
            if not known or not (
                sources[current - 1].first_line <= first <= last
                <= sources[current - 1].last_line
            ):
                bad += 1
                continue
            span = f"{first}" if first == last else f"{first}-{last}"
            if span not in spans.setdefault(current, []):
                spans[current].append(span)
        refs = "; ".join(f"S{n}:{', '.join(x)}" for n, x in spans.items())
        return f"[{refs}]" if refs else ""

    return _BRACKET.sub(one, body), bad


def _refs(citation: str) -> list[tuple[int, list[tuple[int, int]]]]:
    out = []
    for ref in citation.split("; "):
        n, _, spans = ref[1:].partition(":")
        pairs = [span.partition("-") for span in spans.split(", ")]
        out.append((int(n), [(int(a), int(b or a)) for a, _, b in pairs]))
    return out


@dataclass(frozen=True)
class _Claim:
    start: int  # where the claim and its citation sit in the body
    end: int
    text: str
    evidence: str


def _claims(body: str, sources: list[Source]) -> list[_Claim]:
    """Each citation with the text before it, back to the last one or line start."""
    out = []
    previous = 0
    for match in _RESOLVED.finditer(body):
        start = max(previous, body.rfind("\n", 0, match.start()) + 1)
        start += re.match(r"[\s.,;:]*(?:[-*]\s+|\d+\.\s+)?", body[start:match.start()]).end()
        previous = match.end()
        evidence = []
        for n, spans in _refs(match.group(1)):
            source = sources[n - 1]
            for first, last in spans:
                evidence += source.lines[first - source.first_line:last - source.first_line + 1]
        text = body[start:match.start()].strip()
        if text:
            shown = "\n".join(line for line in evidence if line.strip())
            out.append(_Claim(start, match.end(), text, shown))
    return out


# A word with a digit in it: 32,768 / v0.4.6 / Q4_K_M / bf16 / 96.72
_FIGURE = re.compile(r"[^\W_][\w.,]*")
_UNIT = re.compile(r"([\d.]+)(?:[kmbtx]|[kmgt]i?b|ms|s)")  # "3.6B" is "3.6 billion"


def _figures(text: str) -> set[str]:
    found = (w.replace(",", "").rstrip("._").lower() for w in _FIGURE.findall(text))
    found = (m.group(1) if (m := _UNIT.fullmatch(w)) else w for w in found)
    # Single digits are left to the model: "two" and "2" are the same claim.
    return {w for w in found if len(w) > 1 and re.search(r"\d", w)}


def _invented(claims: list[_Claim], sources: list[Source]) -> list[_Claim]:
    """Claims with a figure or versioned name that no source contains."""
    known = _figures("\n".join(
        line for s in sources for line in (s.title, s.url, *s.lines)
    ))
    return [c for c in claims if _figures(c.text) - known]


def _finish(
    title: str, body: str, bad: int, wrong: list[_Claim], sources: list[Source],
) -> Draft:
    """Remove unsupported text, number the sources, and list them per section."""
    for claim in sorted(wrong, key=lambda c: c.start, reverse=True):
        body = body[:claim.start] + body[claim.end:].lstrip(".")
    # A bullet or numbered item can be left with nothing in it.
    body = re.sub(r"(?m)^\s*(?:[-*]|\d+\.)?[ .,;]*$\n?", lambda m: "" if m.group().strip() else m.group(), body)

    order: list[int] = []

    def number(match: re.Match) -> str:
        parts = []
        for ref in match.group(1).split("; "):
            n, _, spans = ref[1:].partition(":")
            if int(n) not in order:
                order.append(int(n))
            here.add(int(n))
            parts.append(f"{order.index(int(n)) + 1}:{spans}")
        return f"[{'; '.join(parts)}]"

    kept, dropped = [], []
    for section in re.split(r"(?m)^(?=## )", body):
        if not section.strip():
            continue
        here: set[int] = set()
        text = _RESOLVED.sub(number, section).strip()
        if here:
            listed = ", ".join(
                f"[{i}] {sources[n - 1].path}" for i, n in enumerate(order, 1) if n in here
            )
            kept.append(f"{text}\n\nSources: {listed}")
        else:
            dropped.append(text.split("\n")[0].lstrip("# ").strip())
    if not kept:
        raise WriteError("nothing the model wrote was supported by the lines it cited")
    return Draft(
        title=title, body="\n\n".join(kept) + "\n",
        cited=[sources[n - 1].path for n in order], bad_citations=bad,
        dropped_sections=dropped, removed_claims=[c.text for c in wrong],
    )

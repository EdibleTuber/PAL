"""Keep the line numbers in notes right when a source is replaced.

A note cites a source as `path.md:12-14`. When the page is fetched again its lines
move. Both texts are at hand at that moment, so the new numbers can be worked out.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path

logger = logging.getLogger(__name__)

NOTES_DIR = "notes"

_RANGE = r"\d+(?:-\d+)?"
_CHANGED = ", source changed "


@dataclass(frozen=True)
class NoteChanges:
    updated: tuple[str, ...] = ()  # notes whose line numbers were moved
    stale: tuple[str, ...] = ()    # notes citing lines the source no longer has

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.updated + self.stale))

    def __add__(self, other: "NoteChanges") -> "NoteChanges":
        return NoteChanges(
            tuple(dict.fromkeys(self.updated + other.updated)),
            tuple(dict.fromkeys(self.stale + other.stale)),
        )


def update_citations(vault_path: Path, source: str, old: str, new: str) -> NoteChanges:
    """Correct every note that cites `source`, whose file went from `old` to `new`.

    Lines that moved get their new numbers. If any cited line is gone, the numbers
    stay and the citation is marked with the date: they fit the earlier version,
    which is in the vault's history. Nothing else in a note is touched.
    """
    # More ranges may follow a comma, but only up to a closing bracket: in
    # "see foo.md:12, 3 times" the 3 is not a line.
    citation = re.compile(
        rf"(?<![\w/-]){re.escape(source)}:({_RANGE}(?:(?:, ?{_RANGE})+(?=\)))?)"
        rf"(?!\d|{re.escape(_CHANGED)})"
    )
    move = None
    updated, stale = [], []
    for note in sorted((vault_path / NOTES_DIR).rglob("*.md")):
        if note.is_symlink():
            continue
        rel = str(note.relative_to(vault_path))
        try:
            text = note.read_bytes().decode()
            if not citation.search(text):
                continue
            move = move or _line_mover(old, new)
            kinds = set()

            def correct(match: re.Match) -> str:
                ranges = [move(*_ends(r)) for r in re.split(", ?", match[1])]
                if None in ranges:
                    kinds.add("stale")
                    today = datetime.now(timezone.utc).date().isoformat()
                    return f"{match[0]}{_CHANGED}{today}"
                numbers = ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in ranges)
                if [_ends(r) for r in re.split(", ?", match[1])] == ranges:
                    return match[0]
                kinds.add("updated")
                return f"{source}:{numbers}"

            corrected = citation.sub(correct, text)
            if corrected == text:
                continue
            tmp = note.with_name(f".{note.name}.tmp")
            tmp.write_bytes(corrected.encode())
            shutil.copymode(note, tmp)
            os.replace(tmp, note)
        except (OSError, UnicodeDecodeError) as exc:
            # The source is saved already; one odd note must not undo that.
            logger.warning("Could not update the citations in %s: %s", rel, exc)
            continue
        if "updated" in kinds:
            updated.append(rel)
        if "stale" in kinds:
            stale.append(rel)
    return NoteChanges(tuple(updated), tuple(stale))


def _ends(lines: str) -> tuple[int, int]:
    first, _, last = lines.partition("-")
    return int(first), int(last or first)


def _line_mover(old: str, new: str):
    """A function from a line range in `old` to the same text in `new`, or None."""
    before = [line.rstrip() for line in old.split("\n")]
    after = [line.rstrip() for line in new.split("\n")]
    moved = {}
    matcher = SequenceMatcher(None, before, after, autojunk=False)
    for block in matcher.get_matching_blocks():
        for i in range(block.size):
            moved[block.a + i + 1] = block.b + i + 1

    def move(first: int, last: int) -> tuple[int, int] | None:
        if not 1 <= first <= last <= len(before):
            return first, last  # never was right; not this change's doing
        kept = [n for n in range(first, last + 1) if before[n - 1]] or [first]
        if any(n not in moved for n in kept):
            return None
        # Blank lines at the ends of the range go along with their neighbours.
        start = max(1, first + moved[kept[0]] - kept[0])
        end = min(len(after), last + moved[kept[-1]] - kept[-1])
        if end - start > 2 * (last - first) + 10:
            return None  # its lines are now spread over the page
        return start, end

    return move

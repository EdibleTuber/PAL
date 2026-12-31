"""Notes keep pointing at the right lines when a cited page changes."""
import re

import pytest

from pal.sources import load_source, save_source, source_path

URL = "https://example.com/guide"
SRC = source_path(URL)
OLD = ["Intro.", "", "Call open() like this:", "```", "open(path)", "```", "", "Never call shut()."]


def _save(vault, lines):
    return save_source(vault, url=URL, title="Guide", text="\n".join(lines))


def _line(vault, text):
    source = load_source(vault, SRC)
    return source.first_line + source.lines.index(text)


def _note(vault, text, name="n.md"):
    path = vault / "notes" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())
    return path


@pytest.fixture()
def vault(tmp_path):
    _save(tmp_path, OLD)
    return tmp_path


def _cited(vault, note):
    """The source text each citation in the note points at now."""
    lines = (vault / SRC).read_text().split("\n")
    return [
        "\n".join(lines[int(a) - 1:int(b or a)])
        for a, b in re.findall(r"\.md:(\d+)(?:-(\d+))?", note.read_text())
    ]


def test_moved_lines_get_their_new_numbers(vault):
    first, last, one = _line(vault, "Call open() like this:"), _line(vault, "open(path)") + 1, _line(vault, OLD[-1])
    note = _note(vault, f"A ({SRC}:{first}-{last}), b ({SRC}:{one}).\r\nMy words: 1-2, foo.md:3.\r\n")
    before = _cited(vault, note)
    saved = _save(vault, ["Intro.", "", "New part.", "More.", *OLD[2:7], "Also new.", OLD[7]])
    assert _cited(vault, note) == before
    assert note.read_bytes().decode() == (
        f"A ({SRC}:{first + 2}-{last + 2}), b ({SRC}:{one + 3}).\r\nMy words: 1-2, foo.md:3.\r\n")
    assert saved.notes.updated == ("notes/n.md",) and saved.notes.stale == ()


def test_text_added_inside_the_cited_lines_is_included(vault):
    first, last = _line(vault, "Call open() like this:"), _line(vault, "open(path)")
    note = _note(vault, f"({SRC}:{first}-{last})")
    _save(vault, [*OLD[:4], "// a comment", *OLD[4:]])
    assert f"{SRC}:{first}-{last + 1})" in note.read_text()


@pytest.mark.parametrize("new", [
    [*OLD[:7], "You may call shut() now."],
    OLD[:7],
])
def test_a_citation_of_lost_lines_is_marked_and_then_left_alone(vault, new):
    one = _line(vault, OLD[-1])
    note = _note(vault, f"So ({SRC}:{one}).")
    saved = _save(vault, new)
    marked = note.read_text()
    assert re.fullmatch(rf"So \({re.escape(SRC)}:{one}, source changed \d{{4}}-\d\d-\d\d\)\.", marked)
    assert saved.notes.stale == ("notes/n.md",)
    # The numbers fit an old version now, so a later change must not move them.
    assert _save(vault, ["Top.", *new]).notes.paths == ()
    assert note.read_text() == marked


def test_losing_one_of_the_cited_lines_is_enough_to_mark_it(vault):
    first, last = _line(vault, "Call open() like this:"), _line(vault, "open(path)")
    note = _note(vault, f"({SRC}:{first}-{last})")
    _save(vault, [*OLD[:4], "open(path, mode)", *OLD[5:]])
    assert f"{SRC}:{first}-{last}, source changed" in note.read_text()


def test_lines_scattered_over_the_page_count_as_lost(vault):
    first, last = _line(vault, "Call open() like this:"), _line(vault, "open(path)")
    note = _note(vault, f"({SRC}:{first}-{last})")
    _save(vault, [*OLD[:4], *(f"filler {i}" for i in range(40)), *OLD[4:]])
    assert "source changed" in note.read_text()


def test_several_ranges_in_one_citation(vault):
    a, b = _line(vault, "Intro."), _line(vault, "open(path)")
    note = _note(vault, f"({SRC}:{a}, {b}) and {SRC}:{b}, {a} times")
    _save(vault, ["Top.", *OLD])
    assert note.read_text() == f"({SRC}:{a + 1}, {b + 1}) and {SRC}:{b + 1}, {a} times"


@pytest.mark.parametrize("text", [
    "no citation", f"other/{SRC}:9", f"x{SRC}:9", f"{SRC} line 9", f"{SRC}:9999", f"{SRC}:0",
])
def test_other_text_is_left_alone(vault, text):
    note = _note(vault, text)
    assert _save(vault, ["Top.", "Top 2.", *OLD]).notes.paths == ()
    assert note.read_text() == text


def test_a_citation_whose_lines_did_not_move_is_not_rewritten(vault):
    note = _note(vault, f"({SRC}:{_line(vault, 'Intro.')})")
    stamp = note.stat().st_mtime_ns
    assert _save(vault, [*OLD, "New end."]).notes.paths == ()
    assert note.stat().st_mtime_ns == stamp


def test_a_note_that_cannot_be_read_does_not_stop_the_rest(vault):
    n = _line(vault, "Intro.")
    (vault / "notes").mkdir()
    (vault / "notes" / "a.md").write_bytes(b"\xff\xfe" + f"({SRC}:{n})".encode())
    good = _note(vault, f"({SRC}:{n})", "sub/b.md")
    saved = _save(vault, ["Top.", *OLD])
    assert saved.status == "updated" and saved.notes.updated == ("notes/sub/b.md",)
    assert good.read_text() == f"({SRC}:{n + 1})"
    assert sorted(p.name for p in (vault / "notes").rglob("*") if p.is_file()) == ["a.md", "b.md"]


def test_the_report_names_the_notes():
    from pal.citations import NoteChanges
    from pal.researcher import ResearchReport, ResearchResult, SourceResult
    from pal.tools.research import _format_research_report
    source = SourceResult(
        url=URL, title="Guide", path=SRC, saved="updated",
        notes=NoteChanges(updated=("notes/a.md",), stale=("notes/b.md",)))
    text = _format_research_report(ResearchReport(results=[ResearchResult(topic="t", sources=[source])]))
    assert "corrected in: notes/a.md" in text and "tell the user: notes/b.md" in text

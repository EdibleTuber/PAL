"""A page is saved once, kept unchanged, and its line numbers can be trusted."""
import pytest

from pal.sources import SourceError, canonical_url, load_source, save_source, source_path

URL = "https://example.com/guide"


def _save(vault, text="First.\n\nSecond.", url=URL, **kw):
    return save_source(vault, url=url, title=kw.pop("title", "Guide"), text=text, **kw)


@pytest.mark.parametrize("other", [
    "https://EXAMPLE.com/guide/", "https://example.com/guide#part-2",
    "https://example.com/guide?utm_source=x&fbclid=1", "http://www.example.com:80/guide",
])
def test_spellings_of_one_page_share_a_file(other):
    assert source_path(other) == source_path(URL)


@pytest.mark.parametrize("other", [
    "https://example.com/guide?id=2", "https://example.com/Guide",
    "https://example.com:8443/guide", "https://docs.example.com/guide",
])
def test_different_pages_get_different_files(other):
    assert source_path(other) != source_path(URL)


def test_canonical_url_keeps_what_selects_the_page():
    assert canonical_url("https://a.com/x?id=1&utm_medium=y&b=") == "https://a.com/x?id=1&b="


def test_unchanged_page_is_not_rewritten(tmp_path):
    first = _save(tmp_path, topic="one")
    before = (tmp_path / first.path).read_bytes()
    again = _save(tmp_path, topic="two")
    assert (first.status, again.status) == ("new", "unchanged")
    assert (tmp_path / first.path).read_bytes() == before


def test_changed_page_replaces_the_old_text(tmp_path):
    first = _save(tmp_path)
    again = _save(tmp_path, text="Third.")
    assert again.status == "updated" and again.path == first.path
    assert "Third." in load_source(tmp_path, again.path).lines
    assert len(list((tmp_path / "sources").iterdir())) == 1


@pytest.mark.parametrize("title", ["Guide", "a: b", "x\n---\nurl: evil", "long " * 60])
def test_line_numbers_are_those_of_the_file(tmp_path, title):
    saved = _save(tmp_path, text="First.\n\n---\n\nSecond.", title=title)
    source = load_source(tmp_path, saved.path)
    in_file = (tmp_path / saved.path).read_text().split("\n")
    for n, line in enumerate(source.lines, source.first_line):
        assert in_file[n - 1] == line or n == source.first_line
    assert "Second." in source.lines and source.url == URL
    assert source.last_line == len(in_file)


def test_a_page_without_text_is_refused(tmp_path):
    with pytest.raises(SourceError):
        _save(tmp_path, text=" \n\n")
    assert not (tmp_path / "sources").exists()


@pytest.mark.parametrize("path", [
    "../outside.md", "/etc/passwd", "notes/private.md", "sources/../notes/private.md",
    "sources/link.md", "sources/missing.md", "sources",
])
def test_only_real_sources_load(tmp_path, path):
    vault = tmp_path / "vault"
    (vault / "sources").mkdir(parents=True)
    (vault / "notes").mkdir()
    (vault / "notes/private.md").write_text("private")
    (tmp_path / "outside.md").write_text("outside")
    (vault / "sources/link.md").symlink_to(vault / "notes/private.md")
    with pytest.raises(SourceError):
        load_source(vault, path)


def _chapters(*texts):
    from pal.pdf_structure import Chapter
    return [Chapter(f"Part {n}", n * 10, n * 10 + 9, t) for n, t in enumerate(texts, 1)]


def test_a_long_pdf_is_one_folder_with_a_source_per_chapter(tmp_path):
    from pal.sources import save_chapters
    url = "https://site.example/r.pdf"
    saved = save_chapters(tmp_path, url=url, title="R", chapters=_chapters("one", "two"))
    assert saved.status == "new" and saved.changed == saved.files
    source = load_source(tmp_path, saved.files[1])
    assert (source.title, source.url) == ("R: Part 2", f"{url}#page=21")
    assert "two" in source.lines


def test_a_changed_pdf_reports_what_is_new_and_keeps_the_rest(tmp_path):
    from pal.sources import save_chapters
    url = "https://site.example/r.pdf"
    old = save_chapters(tmp_path, url=url, title="R", chapters=_chapters("one", "two", "three"))
    same = save_chapters(tmp_path, url=url, title="R", chapters=_chapters("one", "two", "three"))
    assert same.status == "unchanged" and not same.changed
    new = save_chapters(tmp_path, url=url, title="R", chapters=_chapters("one", "TWO"))
    assert new.status == "updated" and new.changed == (old.files[1],)
    fewer = save_chapters(tmp_path, url=url, title="R", chapters=_chapters("one"))
    assert fewer.status == "updated" and not fewer.changed
    assert (tmp_path / old.files[2]).exists()

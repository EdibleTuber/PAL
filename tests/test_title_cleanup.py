"""Tests for reading the title line of a model reply."""
from pal.title_cleanup import parse_title_and_body


def test_parse_title_and_body_extracts_both():
    response = "TITLE: Clean Title\n\nThis is the body.\nSecond line."
    title, body = parse_title_and_body(response)
    assert title == "Clean Title"
    assert body == "This is the body.\nSecond line."


def test_parse_title_and_body_handles_trailing_whitespace():
    response = "TITLE:   Clean Title   \n\nBody here.\n"
    title, body = parse_title_and_body(response)
    assert title == "Clean Title"
    assert body == "Body here."


def test_parse_title_and_body_returns_none_when_missing_prefix():
    response = "Just a body without a title prefix.\nSecond line."
    title, body = parse_title_and_body(response)
    assert title is None
    assert body == "Just a body without a title prefix.\nSecond line."


def test_parse_title_and_body_handles_quoted_title():
    response = 'TITLE: "Quoted Title"\n\nBody.'
    title, body = parse_title_and_body(response)
    assert title == "Quoted Title"


def test_parse_title_and_body_handles_empty_title_value():
    response = "TITLE:\n\nBody here."
    title, body = parse_title_and_body(response)
    # Parser returns empty string; callers are responsible for treating
    # empty as "missing".
    assert title == ""
    assert body == "Body here."

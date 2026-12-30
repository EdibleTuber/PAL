"""Read the title line from a model reply."""


def parse_title_and_body(response: str) -> tuple[str | None, str]:
    """Parse a model response that should start with `TITLE: <title>`.

    Returns (title, body). If the response does not start with `TITLE:`,
    title is None and body is the full response unchanged.

    The body is everything after the title line's trailing newline(s),
    stripped of leading/trailing whitespace.
    """
    stripped = response.lstrip()
    if not stripped.startswith("TITLE:"):
        return None, response.strip()

    # Split on first newline after the TITLE line.
    first_newline = stripped.find("\n")
    if first_newline == -1:
        title_line = stripped
        body = ""
    else:
        title_line = stripped[:first_newline]
        body = stripped[first_newline + 1 :].strip()

    title = title_line[len("TITLE:") :].strip()
    # Strip surrounding quotes if present.
    if len(title) >= 2 and title[0] == title[-1] and title[0] in ("'", '"'):
        title = title[1:-1].strip()

    return title, body

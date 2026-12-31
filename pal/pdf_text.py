"""Read one PDF. Run as a script in its own process, never imported; see pal/pdf.py.

The parser is native code and the PDF may be hostile or broken, so it must not
take the daemon down or see its memory. pal/pdf.py sets the time limit and an
empty environment; the memory limit is set here.

Usage: pdf_text.py outline <in.pdf> <out.json>
       pdf_text.py convert <in.pdf> <out.json> <JSON list of [first, last] pages>
"""
import json
import resource
import sys
from dataclasses import asdict
from pathlib import Path

# Address space, not memory in use: the layout model reserves over 5 GB and uses
# well under 1. Set too low, conversion fails or hangs instead of being capped.
_MAX_MEMORY = 12 * 1024**3
_THREADS = 4  # the default is one per core: far more CPU for no speed
_MAX_OUTPUT = 50 * 1024**2


def _limit_threads() -> None:
    """The layout model takes no thread setting, so set it where it is loaded."""
    import onnxruntime

    session = onnxruntime.InferenceSession

    def limited(path, sess_options=None, *args, **kwargs):
        options = sess_options or onnxruntime.SessionOptions()
        options.intra_op_num_threads = _THREADS
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        return session(path, options, *args, **kwargs)

    onnxruntime.InferenceSession = limited


def outline(doc) -> dict:
    # This file's own PAL, not another installed copy. Only on the path for this
    # import, so nothing else in the folder can stand in for a library.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from pal.pdf_structure import read_outline
    del sys.path[0]

    if doc.needs_pass:
        return {"error": "the PDF is password-protected"}
    return {**asdict(read_outline(doc)), "title": (doc.metadata or {}).get("title") or ""}


def convert(doc, ranges: list[list[int]]) -> dict:
    _limit_threads()
    import pymupdf4llm

    return {"texts": [
        pymupdf4llm.to_markdown(doc, pages=list(range(first, last + 1)))
        for first, last in ranges
    ]}


if __name__ == "__main__":
    resource.setrlimit(resource.RLIMIT_AS, (_MAX_MEMORY, _MAX_MEMORY))
    resource.setrlimit(resource.RLIMIT_FSIZE, (_MAX_OUTPUT, _MAX_OUTPUT))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    import pymupdf

    mode, pdf, out = sys.argv[1:4]
    with pymupdf.open(pdf, filetype="pdf") as doc:
        result = outline(doc) if mode == "outline" else convert(doc, json.loads(sys.argv[4]))
    with open(out, "w", encoding="utf-8", errors="replace") as f:
        json.dump(result, f)

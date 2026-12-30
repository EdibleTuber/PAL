"""Turn one PDF into markdown. Run as a script in its own process, never imported.

The PDF comes from the web and the parser is native code, so a hostile or broken
file must not take the daemon down or see its memory. PageFetcher starts this
with a time limit and an empty environment; the memory limit is set here.

Usage: pdf_text.py <in.pdf> <out.json> <max pages>
"""
import json
import resource
import sys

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


def main(pdf: str, out: str, max_pages: int) -> dict:
    _limit_threads()
    import pymupdf
    import pymupdf4llm

    with pymupdf.open(pdf, filetype="pdf") as doc:
        if doc.needs_pass:
            return {"error": "the PDF is password-protected"}
        if len(doc) > max_pages:
            return {"error": (
                f"the PDF has {len(doc)} pages, over the limit of {max_pages}; "
                "download it and use /import"
            )}
        title = (doc.metadata or {}).get("title") or ""
        return {"title": title, "text": pymupdf4llm.to_markdown(doc)}


if __name__ == "__main__":
    resource.setrlimit(resource.RLIMIT_AS, (_MAX_MEMORY, _MAX_MEMORY))
    resource.setrlimit(resource.RLIMIT_FSIZE, (_MAX_OUTPUT, _MAX_OUTPUT))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    result = main(sys.argv[1], sys.argv[2], int(sys.argv[3]))
    with open(sys.argv[2], "w", encoding="utf-8", errors="replace") as f:
        json.dump(result, f)

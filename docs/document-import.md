# Document Import

PAL can ingest local documents into the vault as sources.

## Supported Formats

PDF, DOCX, XLSX, PPTX, HTML, EPUB, CSV, and plain markdown.

## Workflow

1. Place the file in `_inbox/` in your vault.
2. Run `/import filename.pdf` (or whatever the file type).
3. PAL:
   - Converts the document to markdown (via `markitdown` + `pymupdf4llm` for PDFs)
   - For PDFs: detects chapter boundaries using a three-tier fallback (embedded TOC → typography → LLM-based TOC detection)
   - Saves the full text of each chapter or section under `sources/<document>/`, where it is searchable
   - Moves the original file to `_inbox/done/`
4. To get an article, ask PAL to write one from the imported sources.

## Chapter Detection (PDFs)

For structured PDFs, the detector uses three tiers in order:

1. **Embedded TOC** (tier 1) — pull chapter boundaries from the PDF's own outline if present. Fastest; no inference.
2. **Typography-based detection** (tier 2) — analyze font sizes and styles to infer heading structure. No inference.
3. **LLM-based TOC detection** (tier 3) — only fires when tiers 1 and 2 fail. Extracts a compact sample from the PDF and asks an LLM to identify chapter boundaries. With `PAL_BATCH_ENABLED=true` this call routes to the batch slot; otherwise it uses the main model.

Tier 3 is the rare case — most well-structured PDFs never need it.

## Output

Each chapter becomes one file in `sources/<document>/`. Articles can cite it like any other source (see [article-format.md](article-format.md)).

## PDFs found by research

Research reads PDFs it finds on the web without `/import`. Each is saved as one file in `sources/`, like a web page. The PDF is converted in a separate process with time and memory limits, because it is untrusted. PDFs over the size and page limits in `pal/page_fetcher.py` are skipped with a reason: download those and `/import` them, which splits them into chapters.

## Limitations

- **No OCR pass**: scanned PDFs without embedded text produce empty sources. Run OCR externally first.
- **Table-heavy documents**: tables convert to markdown but complex layouts may lose structure.
- **Very large documents**: the pipeline handles book-length PDFs, but expect minutes-per-chapter throughput depending on the model.

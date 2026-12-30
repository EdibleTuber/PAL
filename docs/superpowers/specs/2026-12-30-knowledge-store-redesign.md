# Knowledge store redesign

**Date:** 2026-12-30
**Status:** Approved. Phase 1 is live; phases 2 and 3 are built and wait for phase 4.
**Repos:** inference-server (index), agent_core (search tool, client), PAL (vault, compile, research), PARE (reader)

## Purpose

The vault is a knowledge store that PAL and PARE search. Chat answers are a
by-product. Every choice below is judged by one question: can either agent find
the right passage, and can it be traced to a source?

## What is wrong today

| Problem | Where |
|---|---|
| One vector per document, made from its first paragraph (at most 200 words) | inference-server `manager/collections.py` `extract_summary`, `index_collection` |
| Every `*.md` is indexed, including `raw/archived` and `_channels` | same file, `scan_collection` |
| Meaning-only search; exact names and CVE ids get no help | `manager/vectordb.py` `search` |
| Articles are compiled from a short summary, not from the page | `pal/compiler.py` `compile_one` |
| Pages over `max_inference_body_chars` are fetched, then fail | `pal/summarizer.py` |
| First N search results are taken with no relevance check | `pal/researcher.py` (fixed on `feat/search-result-picking`) |
| PAL's main model reads vault text with no untrusted boundary | `pal/agent.py` tool loop; PARE wraps at `pare/agent.py` |

## Vault layout

    sources/<slug>.md            full cleaned text of one page or document chapter
    articles/<topic>/<slug>.md   written from sources, with citations
    notes/<slug>.md              written by the user, or by PAL at the user's request
    _*/                          system state, never indexed

Rules:

1. A source is saved once per canonical URL. Researching it again updates it.
2. A source is never rewritten by a model. Frontmatter holds URL, title, fetch
   time, content hash, and the topic that led to it.
3. There is no summaries or archived folder. Compiling an article leaves its
   sources in place.
4. Every article lists the source paths it used.

## Phase 1: index (inference-server, agent_core)

Branch from inference-server's `main`, not from whatever its shared checkout
has checked out.

**Behaviour**

- Split each document into passages on headings, then on size, with a small
  overlap. Code blocks are not split unless one alone exceeds the limit. A
  passage must fit the embedding server's `--ctx-size`.
- Each passage is embedded together with its document title and heading path.
- The embedding model expects different prefixes for documents and queries
  (`search_document:` / `search_query:`). Confirm on the model card first.
- Search runs vector and SQLite FTS5 queries, and merges them by rank.
- Limit the passages returned per document so one long page cannot fill the
  results.
- `collections.json` entries gain optional `include` paths. Without it, a
  collection behaves as it does now. The vault uses articles, sources, notes.

**Search result contract.** Existing fields stay. Added: `passage` (text),
`heading`, `lines` (start and end in the file). `agent_core`'s `SearchVault`
must return the passage; today it cuts `summary` to 200 characters.

**Invariants**

- A document's passages, vectors and FTS rows change in one transaction. A
  failed embed leaves the previous version searchable.
- Deleting or excluding a document removes all three.
- Path-scoped reindexing applies the same `include` rules as a full scan.
- The schema change backs up the database first, following the v0 to v1
  migration. The previous manager version refuses a newer schema, so rolling
  back means restoring that backup.
- The `skills` collection returns the same documents as before.

**Tests must show:** a fact found only near the end of a long document is
returned (fails today); an exact identifier is returned; excluded folders never
appear by either indexing path; a crash mid-update leaves the old passages.

## Phase 2: vault and articles (PAL, PARE)

- New layout above, for imports, notes, research and every tool with a
  hard-coded `raw/` path (`grep -rn '"raw"\|raw/' pal`).
- Articles are written from full sources. A source too long for one call is
  read in sections; each section yields notes that quote or cite their lines,
  and the article is written from those notes.
- A claim in an article cites its source path.
- PAL wraps all tool results in the untrusted boundary, once, in the tool loop.
  Its own instructions to the model stay outside the boundary, as in PARE.
- Compile and consolidate wrap source text the same way; a source is now a
  whole web page.
- PARE's `read_vault_doc` stops at 20,000 characters. It needs to read a line
  range, so it can open the area around a passage.

**Tests must show:** text planted in a source cannot end the boundary, in each
place a source reaches a model; a source over the old limit compiles.

## Phase 3: research (PAL)

A run is approved once by the user and then works within fixed limits.

1. Search the vault for what is already covered. State the gaps.
2. Write several different queries for the gaps.
3. Search, remove duplicates, keep only relevant results
   (`pal/source_picker.py`).
4. Fetch, save as sources, index.
5. Check whether the gaps are filled. If not, repeat from step 2.
6. Report: saved, rejected, failed, and gaps still open.

**Invariants**

- Limits on searches, pages and rounds are enforced in code, not by the prompt.
- Only URLs returned by the search service are fetched.
- The steps that write web queries see the topic, and questions and queries
  they wrote themselves. They never see vault text, titles or chat history.
  Queries leave this machine. The step that does read vault text only answers
  whether a question is covered.
- The research steps have no vault write or delete tools. Code does the saving.
- If nothing relevant is found, nothing is saved and the report says so.

Tried on real topics with the local model before building: queries stay on
topic, and the coverage check errs towards "still open", which costs a search
rather than an answer.

## Phase 4: fresh start

Happens last, and only after the user confirms at that moment.

1. Check that the vault is clean and its latest commit is on the remote. Tag it.
2. Move `raw/notes` to `notes/`. Keep `_learning`, `_wisdom`, `_config`,
   `_profile` and `_channels` as they are. Channel history is not in git.
3. Remove everything else, in one commit.
4. Reindex. Confirm old paths no longer come back in search from PAL or PARE.
5. Research a few real topics and check them from both agents.

The old vault stays in git history under the tag.

## Not included

Scheduled research, links between articles, and scrubbing git history.

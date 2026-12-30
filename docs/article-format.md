# PAL Article Format

An article is written from saved sources, and every claim cites the lines it came from.

```markdown
---
title: Qwen3-4B Model
created: '2026-12-30T21:05:59+00:00'
updated: '2026-12-30T21:06:55+00:00'
sources:
- path: sources/huggingface-co-qwen-qwen3-4b-53926774.md
  hash: <hash of the source text this article was written from>
---

## Overview
Qwen3-4B has 36 layers [1:51] and a native context of 32,768 tokens [1:53; 2:27].

Sources: [1] sources/huggingface-co-qwen-qwen3-4b-53926774.md, [2] sources/...
```

- `[1:12-14]` means lines 12 to 14 of source 1. Line numbers count from the top of the source file, header included.
- Each `##` section ends with its own `Sources:` line, so a search result that holds one section still says where its claims come from.
- The files are in `articles/<topic>/`. The topic folder is chosen when the article is first written.

## Updates

New material on a topic that already has an article rewrites that article from all of its sources, old and new. The previous text is not an input, so hand edits do not carry over; they stay in the vault's git history.

If a source is missing, the update stops rather than drop its facts. A cited source cannot be edited, moved or deleted with PAL's tools. When a web page is fetched again and its text has changed, the research report and `/lint` name the articles that cite the old text.

## Articles from notes

A note filed as an article with `propose_promote_synthesis` has no sources. It starts with a line that says it came from a chat, and it is never used as an update target.

# PAL Architecture Flows

## Ingestion Pipeline

Content enters the vault as notes, researched web pages, or imported documents. Every path ends with a git commit and a reindex of the changed files.

```
Notes
  User asks for a note --> create_file --> notes/{name}.md


Web research
  PAL reads what the vault has (search_vault, grep) and decides what is missing
    |
    v
  propose_research(topic or topics) --> [Approve / Decline / Edit]
    |
    v (on approve)
  research_topic(proposal_id)
    |
    v
  Plan: up to 4 questions, each with a web query. This step sees only the topic
    |
    v
  SearxNG search per question --> the model picks the results that fit
    |
    v
  PageFetcher.fetch() (web pages and PDFs) --> save_source() --> sources/{url-slug}-{hash8}.md (full text)
  At most `depth` new pages per topic. Pages the vault has are checked for
  changes and do not count. If one changed, notes that cite it get the new line
  numbers, or a "source changed" mark where the cited lines are gone.
    |
    v
  Index, then report: what was looked for, what was saved or already there,
  what could not be read. If search is down, the turn stops there.
    |
    v
  PAL reads the sources and decides whether anything that matters is missing.
  If so, it proposes research on that. It cannot propose again before reading.
  Otherwise it answers from the sources, citing file and lines.
```

The inference server owns the search index. It re-embeds the files PAL names after a change, and checks the whole collection at startup.

## Retrieval Paths

When PAL's agent needs information from the vault, it has two paths. The agent chooses based on the query type.

```
User asks a question
  |
  v
Agent decides which tool to call
  |
  +---> search_vault (semantic)        search_content (keyword)
  |       |                               |
  |       v                               v
  |     RetrievalClient.search()        vault_path.rglob("*.md")
  |       |                               |
  |       | HTTP POST                     | filesystem scan
  |       v                               v
  |     Manager :11434                  line-by-line text match
  |       /collections/{id}/search        |
  |       |                               v
  |       v                             Up to 20 matching lines
  |     SQLite-vec cosine similarity      with file:line snippets
  |       (nomic-embed-text embeddings)
  |       |
  |       v
  |     Ranked results (score, name, summary)
  |       |
  |       +---> Agent reads a summary, wants full content
  |               |
  |               v
  |             get_document (by ID)
  |               |
  |               | HTTP GET
  |               v
  |             Manager :11434
  |               /collections/{id}/docs/{doc_id}
  |               |
  |               v
  |             Full document content
  |
  +---> read_file (direct)             list_directory
  |       |                               |
  |       v                               v
  |     Path.read_text()               Path.iterdir()
  |       (up to 32KB)                   (sorted, filtered)
  |
  +---> edit_file / create_file
          |
          v
        WikiManager.write_article()
          |
          v
        git commit
```

## Vault Layout

```
~/vault/
  _index.md              Auto-maintained list of notes (WikiManager.rebuild_index)
  _profile/              User profile -- injected into every system prompt
    {username}.md
  _wisdom/               Promoted learnings -- injected into every system prompt
    *.md
  _learning/             Extracted learnings from conversations
    *.md
    ratings.md           Append-only rating log
  _config/
    allowlist.md         Domain allowlist for web fetches (research_topic)
  _inbox/                Files waiting for /import; originals end up in done/
  sources/               Full text of web pages and imported documents, never edited
  notes/                 The user's notes
```

Underscore-prefixed directories are system-managed. They are hidden from the agent's `list_directory` and `search_content` tools but are read by the daemon for system prompt injection (profile, wisdom) and internal operations (learning, allowlist).

## Data Access Summary

| Operation | Access method | Path |
|---|---|---|
| Semantic search | HTTP to manager | /collections/{id}/search |
| Full doc by ID | HTTP to manager | /collections/{id}/docs/{id} |
| Keyword search | Filesystem rglob | vault_path/**/*.md |
| Read file | Filesystem read | vault_path/{path} |
| Write/edit file | Filesystem write | vault_path/{path} |
| List directory | Filesystem iterdir | vault_path/{dir} |
| Profile/wisdom injection | Filesystem read | _profile/, _wisdom/ |
| Learning management | Filesystem read/write | _learning/ |
| Index rebuild | Filesystem scan + write | _index.md |
| Embedding + indexing | Manager-side (not PAL) | SQLite-vec in manager process |

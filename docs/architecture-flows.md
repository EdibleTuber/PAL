# PAL Architecture Flows

How text gets into the vault, how PAL finds it again, and how an answer is made from it. The [README](../README.md) covers setup and the full list of tools; [security.md](security.md) covers the protections.

The files in the vault are the original. The search index on the inference server is a copy, and can be rebuilt from them.

## A chat turn

```mermaid
flowchart TD
    U["message (CLI or Discord)"] --> CTX["system prompt: PAL's rules, profile,<br/>wisdom, channel scratchpad, commands"]
    CTX --> M["model"]
    M -->|"tool call"| T["run the tool"]
    T --> W["wrap the result as untrusted content"]
    W --> N["after a read: add PAL's reminder to cite"]
    N --> M
    M -->|"answer"| C{"read the vault, and a longer<br/>answer cites nothing?"}
    C -->|"no"| A["show the answer"]
    C -->|"yes, once"| R["ask the model to check it<br/>against the files it read"]
    R --> A
    A --> L["look for a learning (see Learning)"]
```

- Text from files and web pages reaches the model between tags with an id that is new each turn, so nothing in the text can close them. Notes from PAL itself go after the closing tag.
- If the check fails or still brings no citation, the first answer is shown. The check looks for a citation, not whether it is the right one.
- An answer the model gives without calling a tool in that turn is not checked.

The code is in `PALAgent.handle_chat` in `pal/agent.py`.

## Finding things in the vault

PAL picks the tool that fits the question. Every path ends in a file and line numbers, which is what it cites.

```mermaid
flowchart LR
    Q{"what is known?"}
    Q -->|"a topic or question"| SV["search_vault"]
    Q -->|"an exact name: API call,<br/>command, version"| LN["lookup_name"]
    Q -->|"a string or pattern"| G["grep"]
    Q -->|"a long file"| O["outline"]
    SV --> P["passage + lines"]
    LN --> PL["places + lines"]
    G --> GL["matching lines"]
    O --> SL["sections + lines"]
    P --> RL["read_lines"]
    PL --> RL
    GL --> RL
    SL --> RL
    RL --> ANS["answer with (path.md:12-14)"]
```

| Tool | Where it runs | What it returns |
|---|---|---|
| `search_vault` | Inference server | The passages that fit best, with heading and lines |
| `lookup_name` | Inference server | Every place the name appears, in four groups |
| `outline` | Inference server | The headings of a file with the lines of each section |
| `grep`, `find`, `ls` | Vault files | Matching lines, or file names |
| `cat`, `head`, `tail`, `read_lines` | Vault files | The text with line numbers, cut off at a size limit |

If the inference server cannot be reached, the tools that read vault files still work.

### Search

The index holds each file in passages: runs of whole lines that keep their heading and line range.

```mermaid
flowchart LR
    Q["query"] --> E["embed it"] --> V["rank by meaning<br/>(vector distance)"]
    Q --> F["rank by words<br/>(full-text index)"]
    V --> M["merge the two rankings"]
    F --> M
    M --> R["best passages, only a few per file"]
```

A passage that does well in both rankings comes first. The `score` in the result measures only similarity of meaning, so the order of the results counts, not the score.

### Lookup

Search finds what is *about* a topic. That can miss the one line saying that a call was removed. Lookup finds every place an exact name appears and sorts them by what the text says:

| Group | Meaning |
|---|---|
| `changed` | It was removed, replaced, deprecated or introduced |
| `documented` | A reference entry |
| `used` | It appears in code |
| `mentioned` | Anything else |

PAL is told to look up a call or command before recommending it, and that a place under `changed` outranks an older page that still uses it.

## Getting text into the vault

### Web research

```mermaid
flowchart TD
    R["PAL reads what the vault has<br/>and decides what is missing"] --> P["propose_research"]
    P --> A{"you approve?"}
    A -->|"declined or expired"| STOP["no more proposals this turn"]
    A -->|"approved"| PL["plan: a few questions,<br/>each with a web query"]
    PL --> S["SearxNG search per question"]
    S --> PK["the model picks the results that fit"]
    PK --> F["fetch pages and PDFs"]
    F --> SV["save the full text in sources/"]
    SV --> I["index and commit"]
    I --> REP["report: saved, already there, could not be read"]
    REP --> RD["PAL reads the sources"]
    RD -->|"something that matters is missing"| P
    RD -->|"enough"| ANS["answer, citing file and lines"]
```

- Planning sees only the topic. Search results are shortened and marked as untrusted before the model picks from them.
- The depth of a run limits the *new* pages per topic. Pages the vault already has are fetched again to see whether they changed, and do not count.
- PAL has to read something before it can propose again. If the web search itself fails, it stops there for the turn.
- A web PDF is saved like a page; a long one is saved by chapter. PDFs over the limits in `pal/page_fetcher.py` are left for `/import`.

The code is in `pal/researcher.py`, `pal/research_plan.py` and `pal/source_picker.py`.

### When a saved page has changed

A source's file name comes from its URL, so the same page always goes to the same file. It is rewritten only if its text has changed. Its lines then move, so notes that cite it are corrected at the same moment, by comparing the old and new text:

```mermaid
flowchart LR
    N["page fetched again"] --> H{"same text?"}
    H -->|"yes"| K["leave the file alone"]
    H -->|"no"| W["replace the file"]
    W --> D["compare old and new lines"]
    D --> L{"cited lines still there?"}
    L -->|"yes"| U["new line numbers in the note"]
    L -->|"no"| M["mark the citation:<br/>source changed, with the date"]
```

A marked citation keeps its old numbers, which fit the earlier version in the vault's git history. The research report names the notes that were corrected or marked. The code is in `pal/citations.py`.

This covers sources that are fetched again. It does not cover a note that cites another *note*, or answers in an old chat.

### Imported documents

`/import` converts a file from `_inbox/` and saves it in sections under `sources/<document>/`, then moves the original to `_inbox/done/`. It does not overwrite a document that was imported before. See [document-import.md](document-import.md).

### Notes and other changes

| Tool | What happens |
|---|---|
| `create_file` | Writes a new note under `notes/`, when you ask for one |
| `edit_file`, `replace_in_file` | Change a note. Sources are refused |
| `move_file` | Moves one file. Sources are refused |
| `propose_reorg`, `reorg` | Move several files after you approve, and update links to them |
| `delete_file` | Deletes a file; git keeps the earlier version |

## After a write: commit and index

```mermaid
flowchart LR
    W["a tool writes files"] --> G["git commit"]
    W --> J["tell the inference server which files"]
    J --> Q["reindex job"]
    Q --> H{"content changed?"}
    H -->|"no"| S["skip"]
    H -->|"yes"| E["split into passages,<br/>embed, store"]
    Q --> D["drop files that no longer exist"]
```

- The inference server owns the index. It also checks the whole vault when it starts, so changes made by hand are picked up then.
- Only the folders listed for the collection on the inference server are searchable. For the vault that should be `sources/` and `notes/`.
- Write tools do not wait for the index. `wait_for_reindex` is there for the rare case where PAL has to search for something it has just written. A research run does wait, up to a limit, and says so if search may not find the new pages yet.
- If the inference server cannot be reached, the write still succeeds and its result says `reindex: null`.

## Learning

```mermaid
flowchart LR
    M["your message"] --> S{"sounds like a correction,<br/>a confirmation or a preference?"}
    S -->|"yes"| X["the model extracts a lesson"]
    X --> A{"you approve?"}
    A -->|"yes"| L[("_learning/")]
    LC["/learn"] --> L
    L -->|"/promote, or propose_promote<br/>with your approval"| W[("_wisdom/")]
    W --> SP["system prompt, every turn"]
    PR[("_profile/")] --> SP
```

## Vault layout

```
~/vault/
  sources/               Full text of web pages and imported documents, never edited by hand or by PAL
  notes/                 Your notes, and notes you asked PAL to write
  _inbox/                Files waiting for /import; originals end up in done/
  _index.md              List of the vault's notes, kept by PAL
  _profile/              Who you are; in every system prompt
  _wisdom/               Promoted learnings; in every system prompt
  _learning/             Learnings from conversations, and ratings
  _channels/pal/<id>/    One folder per channel: history.jsonl (not in git), scratch.md
  _config/pal/           allowlist.md, for agent_core's fetch_url, which PAL turns off
```

Folders and files that start with an underscore belong to the system. PAL's file tools refuse them; the daemon and slash commands read and write them.

## Requests to the inference server

All of them go to the manager at `PAL_INFERENCE_URL`, with `PAL_MANAGER_TOKEN` if it is set.

| Request | Used for |
|---|---|
| `POST /v1/chat/completions` | Chat, planning and picking sources, learnings |
| `POST /collections/{id}/search` | `search_vault` |
| `POST /collections/{id}/lookup` | `lookup_name` |
| `GET /collections/{id}/outline/{doc_id}` | `outline` |
| `POST /collections/{id}/reindex` | After a write |
| `GET /collections/{id}/reindex/{job_id}` | `wait_for_reindex`, and the wait after research |

`PAL_COLLECTION_ID` names the collection. Background work goes to `PAL_BATCH_INFERENCE_URL` instead when `PAL_BATCH_ENABLED` is on.

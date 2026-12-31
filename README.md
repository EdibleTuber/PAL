# PAL - Personal Agentic Librarian

A personal AI librarian for a vault of markdown files, running on your own models. PAL researches a topic on the web, saves the full text of the pages it reads, and answers from them with the file and lines each claim came from. It also keeps your notes, and learns from your conversations. You talk to it in a terminal or on Discord.

## How It Works

PAL runs as a daemon that connects to a local LLM inference server. During a conversation it searches the vault, reads what it needs, and writes or edits notes when you ask, without explicit commands.

```
you> Will Module.findExportByName("libc.so", "open") still run on Frida 17?
  [looking up Module.findExportByName...]
  [reading sources/frida-17-0-0-released.md...]

No, it was removed in Frida 17 (sources/frida-17-0-0-released.md:110-119).
Look up the module first, then call the method on it: ...

you> My quantum computing note is a wall of text. Can you restructure it with headings?
  [reading notes/quantum.md...]
  [editing notes/quantum.md...]

Done. I've reorganized the note with sections for...
```

Every write is git-committed automatically, so you can always review or revert changes.

During a turn, the model loops over tools until it has an answer. Vault reads feed
straight back; vault writes are git-committed (and trigger a reindex); web research,
batch moves and promoting a learning are **consent-gated**: PAL proposes and waits for
your approval.

```mermaid
flowchart TD
    U["you (CLI / Discord)"] --> D["daemon → handle_chat"]
    D --> M["model"]
    M --> Q{"tool call?"}
    Q -->|"no"| ANS["answer with file:lines"] --> U
    Q -->|"vault read"| R["search_vault · lookup_name<br/>outline · read_lines · grep"] --> M
    Q -->|"vault write"| W["edit_file · create_file · move_file"] --> GC["git commit + reindex"] --> M
    Q -->|"research / batch move"| P["propose_* (consent-gated)"] --> AP{"you approve?"}
    AP -->|"yes"| EX["execute → git commit + reindex"] --> M
    AP -->|"no"| M
```

## Quickstart

A 5-minute path from zero to a working PAL CLI. Assumes you have Python 3.12+ and git.

**1. Get an inference server running.** PAL talks to any OpenAI-compatible endpoint. The simplest option is [Ollama](https://ollama.com):

```bash
# Install and start Ollama (defaults to localhost:11434)
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen2.5:32b     # or any model you want as your chat default
```

Already running a llama.cpp server, vLLM, LM Studio, or a remote manager? Skip this step and use its URL below.

Searching the vault (`search_vault`, `lookup_name`, `outline`) needs the collection endpoints of [`inference-server`](https://github.com/EdibleTuber/inference-server). With another server PAL still chats, reads files and uses `grep`. Web research needs a SearxNG instance: see [docs/searxng-setup.md](docs/searxng-setup.md).

**2. Clone and install PAL.**

```bash
git clone https://github.com/EdibleTuber/PAL.git
cd PAL
pip install -e .
```

**3. Create your vault.** PAL's vault is just a directory of markdown files. PAL will `git init` it on first write so your changes are tracked automatically:

```bash
mkdir -p ~/vault
```

**4. Point PAL at your inference server.** Set env vars (or put them in your shell rc):

```bash
export PAL_INFERENCE_URL=http://localhost:11434
export PAL_MODEL=qwen2.5:32b       # whatever you pulled in step 1
export PAL_VAULT_PATH=~/vault
```

**5. Start the daemon and CLI.** Two terminals:

```bash
# Terminal 1
pal-daemon

# Terminal 2
pal
```

You should see a prompt. Try:

```
you> make a note: the test phone runs Android 14, and its mitmproxy
     certificate is in the system store
  [creating notes/test-phone.md...]

Saved to notes/test-phone.md.

you> what's in my vault?
  [listing vault...]

notes/test-phone.md
```

That's it. From here, explore `/help` for commands, or just chat with PAL. Ask it to research a topic, or edit a note -- it'll use tools as needed and ask for approval before searching the web.

**Discord (optional).** If you want mobile access, install with `pip install -e ".[discord]"`, set `PAL_DISCORD_TOKEN` and `PAL_DISCORD_ALLOWED_USERS`, and run `pal-discord` in a third terminal. Each Discord channel keeps its own conversation and scratchpad — see [Per-Channel Context](#per-channel-context) below.

## Architecture

```
CLI (pal)  ----unix socket---->  Daemon (pal-daemon)  ----HTTP---->  Inference Server
                                      |                              (Ollama-compatible)
Discord (pal-discord)  --unix socket--+
                                      |
                                      v
                                  ~/vault (markdown, git-tracked)
```

- **CLI**: thin REPL client with streaming markdown rendering
- **Discord**: bot that bridges Discord DMs and mentions to the daemon for mobile access
- **Daemon**: always-on process that manages conversations, tools, and the vault
- **Inference Server**: any OpenAI-compatible local LLM. Model choice is configurable via `PAL_MODEL` or switched at runtime with `/model`.

The same topology, including retrieval and the git safety net:

```mermaid
flowchart LR
    CLI["pal — CLI REPL"] -->|"unix socket"| D["pal-daemon"]
    DISC["pal-discord — bot"] -->|"unix socket"| D
    D -->|"HTTP / OpenAI-compatible"| INF["inference server"]
    D -->|"search · lookup · reindex"| RAG[("retrieval index")]
    D <-->|"read / write"| V[("~/vault — markdown")]
    V -->|"auto git commit on every write"| GIT[("git history")]
```

PAL is built on [`agent_core`](https://github.com/EdibleTuber/agent_core), the
shared library that provides the daemon runtime, inference/retrieval clients,
tool/command registries, and worker layer (PARE is the second consumer).

How a chat turn, search, research and indexing work step by step is in
[docs/architecture-flows.md](docs/architecture-flows.md).

## Security

PAL is an agentic system that processes untrusted content and executes LLM-directed tool calls. Defense layers include your approval before any web research, marking everything read from files and pages as untrusted data, refusing private network addresses and redirects when fetching, vault-scoped path traversal checks on every file operation, Unix-socket filesystem ACLs, an explicit Discord user allowlist, channel ID validation before any filesystem use, and automatic git-commits on every vault write as a safety net.

Full breakdown in [docs/security.md](docs/security.md).

## Setup

### Requirements

- Python 3.12+
- An OpenAI-compatible inference server (Ollama, llama.cpp, vLLM, etc.)
- Git (for vault version control)

### Install

```bash
pip install -e .
```

### Configure

All settings use environment variables with a `PAL_` prefix. Defaults assume a local inference server and `~/vault` as the vault path. Where the Default column names `agent_core/config.py`, the default is defined in that file in the deployed agent_core package — the code is the source of truth.

**Core:**

| Variable | Default | Description |
|----------|---------|-------------|
| `PAL_INFERENCE_URL` | `agent_core/config.py` | Inference server URL |
| `PAL_MANAGER_TOKEN` | - | Bearer token the manager requires on every request |
| `PAL_MODEL` | `Qwen3.5-35B-A3B-Q4_K_M` | Model name |
| `PAL_VAULT_PATH` | `~/vault` | Path to the vault |
| `PAL_SOCKET_PATH` | `$XDG_RUNTIME_DIR/pal.sock` | Unix socket path |
| `PAL_CONTEXT_WINDOW_TOKENS` | `32768` | Context window PAL budgets for. Older messages are compacted to stay inside it. Set it no higher than the model's own context size |
| `PAL_MAX_RESPONSE_TOKENS` | `4096` | Longest reply, reserved out of the context window |
| `PAL_COLLECTION_ID` | `vault` | Retrieval collection ID on the inference server |
| `PAL_USERNAME` | `user` | Profile username |

**Web research:**

| Variable | Default | Description |
|----------|---------|-------------|
| `PAL_SEARXNG_URL` | `http://192.168.1.14:8080` | SearxNG instance for web search |
| `PAL_FETCH_MAX_BYTES` | `2000000` | Max bytes when fetching web pages (PDFs have their own limit, in `pal/page_fetcher.py`) |
| `PAL_FETCH_TIMEOUT` | `30` | Fetch timeout in seconds |

**Per-channel context:**

| Variable | Default | Description |
|----------|---------|-------------|
| `PAL_SCRATCHPAD_MAX_BYTES` | `2048` | Size cap for per-channel scratchpad |

**Batch inference:**

| Variable | Default | Description |
|----------|---------|-------------|
| `PAL_BATCH_ENABLED` | `false` | Enable batch slot for background workloads |
| `PAL_BATCH_INFERENCE_URL` | `agent_core/config.py` | Manager URL for the batch slot (usually same as main) |
| `PAL_BATCH_MODEL` | `agent_core/config.py` | Default model for the batch slot |

**Discord:**

| Variable | Default | Description |
|----------|---------|-------------|
| `PAL_DISCORD_TOKEN` | - | Discord bot token (required for Discord) |
| `PAL_DISCORD_ALLOWED_USERS` | - | Comma-separated Discord user IDs |

### Run

```bash
# Start the daemon (in one terminal or via systemd)
pal-daemon

# Connect with the CLI
pal
```

Systemd service files are included in `systemd/` for running as background services.

### Discord

PAL can also be accessed through Discord for mobile use. The Discord bot connects to the same daemon over a Unix socket.

```bash
# Start the Discord bot (requires PAL_DISCORD_TOKEN)
python -m pal.discord_main
```

- Responds to DMs and @mentions in channels
- Supports slash commands via `!command` syntax (e.g. `!scratch`, `!status`)
- Shows tool progress as the daemon works
- Access is restricted to user IDs listed in `PAL_DISCORD_ALLOWED_USERS`
- **Per-channel isolation**: each Discord channel keeps its own conversation history and scratchpad. Talking to PAL in `#gdb-mcp` doesn't leak into `#general` or your DMs. See [Per-Channel Context](#per-channel-context) below.
- A systemd service (`pal-discord.service`) is included, configured to start after the daemon

## Usage

### Chat

Type naturally. PAL streams responses with live markdown rendering and uses tools to read, search, edit, and write your vault.

**Answers from the vault** cite the file and lines inline, like `(sources/page.md:12-14)`, so you can open the file and check. If a longer answer cites nothing, PAL revises it once before you see it. The check does not judge whether a citation is right, so look before relying on one. Anything PAL adds from its own knowledge should be marked as such.

**Web research and batch moves** go through a consent-gated proposal flow. When PAL wants to research a topic, it sends an approval prompt; you review and click approve, decline, or edit.

```
you> research the topics in notes/queue.md
  [reading notes/queue.md ...]
  [proposes research with 5 topics]

[Approve] [Decline] [Edit]

you> approve
  [Saved: example.com/page-1 ...]
  ...
  [5 pages saved in sources/]

you> what did you find on the first topic?
  [searching vault for ...]
```

The full set of tools PAL has during a chat turn is in [Chat Tools](#chat-tools) below.

### Slash Commands

| Command | Description |
|---------|-------------|
| `/scratch <text>` | Append a timestamped note to this channel's scratchpad (see [Per-Channel Context](#per-channel-context)) |
| `/import <file>` | Import a document from `_inbox/` (see [Document Import](#document-import)) |
| `/clear` | Reset this channel's conversation |
| `/learn` | Extract learnings from the conversation |
| `/learnings` | List captured learnings |
| `/promote <slug>` | Promote a learning to active wisdom |
| `/rate <rating> [comment]` | Add a rating of the session to the learning log, e.g. `good` or `5/5` |
| `/profile [set <text>]` | View or replace your profile |
| `/wisdom` | List, add, or remove wisdom entries |
| `/lint` | Run a vault health check |
| `/model [list\|default\|[--target <slot>] <name>]` | Show, switch, list, or reset the active model. A change applies to every subsequent inference call (chat, background tasks). |
| `/think [on\|off\|auto\|show\|hide]` | Control reasoning output for the current session |
| `/context` | Show context budget: last-turn tokens + component byte sizes |
| `/status` | Show active model, config default, server, and vault info |
| `/help` | Show all commands |
| `/quit` | End the session |

### Chat Tools

These are used automatically by the LLM during conversation. You don't invoke them directly.

**Vault reads:**

| Tool | Description |
|------|-------------|
| `search_vault` | Search by meaning and by exact words; returns the matching passage and its lines |
| `lookup_name` | Every place an exact name appears, grouped into changed, documented, used and mentioned |
| `outline` | The headings of a file with the lines of each section |
| `grep` | Every line that matches a string or regex |
| `cat`, `head`, `tail`, `read_lines` | Read a file or part of it, with line numbers |
| `ls`, `find` | List a directory, or find files by name |

**Vault writes:**

| Tool | Description |
|------|-------------|
| `edit_file` | Rewrite a note's body (preserves frontmatter) |
| `replace_in_file` | Replace one piece of text in a note |
| `create_file` | Create a note under `notes/` |
| `move_file` | Move or rename a single file |
| `delete_file` | Delete a file; git keeps the earlier version |

**Batch moves:**

| Tool | Description |
|------|-------------|
| `propose_reorg` | Propose moving several files; blocks on user approval |
| `reorg` | Execute an approved reorg batch |

**Web research (consent-gated):**

| Tool | Description |
|------|-------------|
| `propose_research` | Propose a full research run; blocks on user approval |
| `research_topic` | Execute an approved research run |

**Channel-scoped state:**

| Tool | Description |
|------|-------------|
| `update_scratch` | Replace the scratchpad for the current channel (<= 2 KB, auto-injected into system prompt) |

**Reindex:**

| Tool | Description |
|------|-------------|
| `wait_for_reindex` | Poll a reindex job until done or timeout (use only when freshness matters mid-turn) |

**Learning:**

| Tool | Description |
|------|-------------|
| `add_learning` | Save a durable lesson extracted from conversation |
| `propose_promote` | Propose promoting a learning to active wisdom |

Write tools are restricted to non-system directories and every write is git-committed. They automatically trigger an incremental reindex on the inference server after success. The tool result includes a `reindex` field with a `job_id` and current status; the new content is typically searchable within a second or two without any further action. For mid-turn cases that require certainty, `wait_for_reindex` polls until the job completes.

#### Research pipeline

The signature consent-gated flow: PAL proposes a research run, and only after you
approve does it touch the network. The full text of each page is saved, and
reaches the model only as marked, untrusted data.

A page that is already saved is fetched again, and replaced if its text has changed.
Notes that cite it get the new line numbers. Where the cited lines are gone, the
citation is marked `source changed` with the date, and the old text is in the vault's
git history.

```mermaid
flowchart LR
    PR["propose_research"] --> AP{"you approve?"}
    AP -->|"no"| X["dropped"]
    AP -->|"yes"| RT["research_topic"]
    RT --> SW["search (SearxNG)<br/>the model picks what fits"]
    SW --> FE["fetch pages and PDFs"]
    FE --> Q[("sources/ — full text")]
    Q --> GC["git commit + reindex"]
```

## Vault Structure

```
~/vault/
  _index.md            # Auto-maintained list of notes
  _profile/            # User profile (injected into system prompt)
  _wisdom/             # Active wisdom entries (injected into system prompt)
  _learning/           # Extracted learnings from conversations
  _config/             # Configuration
  _channels/           # Per-channel state (<agent>/<channel_id>/: history.jsonl, scratch.md)
  _inbox/              # Files waiting for /import; done/ holds the originals
  sources/             # Full text of fetched pages and imported documents, never edited by hand or by PAL
  notes/               # Your notes
```

- **Underscore-prefixed directories** are system-managed. They are hidden from chat tools and managed through slash commands.
- **All files** are markdown with YAML frontmatter (title, created, updated, tags).
- **Git-tracked** with automatic commits on every change.

## Learning System

PAL learns from conversations over time:

1. **Learnings** are extracted from conversations via `/learn` and stored in `_learning/`.
2. **Wisdom** entries are promoted from learnings via `/promote` and stored in `_wisdom/`. Active wisdom is injected into the system prompt on every chat turn.
3. **Profile** facts about the user are stored in `_profile/` and also injected into every prompt.
4. **Ratings** of a session, given with `/rate`, are kept in a log beside the learnings.

```mermaid
flowchart LR
    C["conversation"] --> SC["post-turn scanner · /learn"]
    SC --> L[("_learning/ — extracted lessons")]
    L --> PM["/promote"]
    PM --> W[("_wisdom/ — active")]
    PROF[("_profile/ — user facts")] --> SP["system prompt<br/>(injected every turn)"]
    W --> SP
```

## Per-Channel Context

PAL scopes conversation history and a per-channel scratchpad by Discord channel (or a `cli-default` sentinel for the CLI), so different channels stay isolated and context survives daemon restarts.

**Conversation history.** Each channel's turns are appended to a JSONL log at `<vault>/_channels/pal/<channel_id>/history.jsonl`. On the first message to a channel after a daemon restart, the log is replayed to rebuild in-memory state. The on-disk log grows unbounded; what the model sees is compacted to fit `PAL_CONTEXT_WINDOW_TOKENS`. History is not git-tracked (mechanical state, not knowledge).

**Scratchpad.** Each channel has a free-form markdown file at `<vault>/_channels/pal/<channel_id>/scratch.md`, git-tracked, auto-injected into PAL's system prompt for every turn in that channel. Two update paths:

- `update_scratch` tool: PAL replaces the scratchpad wholesale when it decides something is worth recording ("current phase: 2", "we chose FastMCP", etc.).
- `/scratch <text>` slash command: you append a timestamped line yourself.

The scratchpad is capped at `PAL_SCRATCHPAD_MAX_BYTES` (default 2 KB) to keep it as working state, not a second set of notes. Oversized writes fail cleanly; PAL prunes and retries.

**CLI behavior.** The CLI always uses channel_id `cli-default`. Your CLI conversation persists across daemon restarts. To start fresh, use `/clear`.

**Discord behavior.** `on_message` forwards `message.channel.id`; each channel gets its own conversation and scratchpad on first use.

## Batch Inference

PAL can route latency-tolerant background workloads (picking sources, learning scanner, PDF TOC detection) to a second inference slot, keeping the chat GPU undisturbed.

**How it works.** The inference server exposes several slots behind one endpoint and routes each request to the slot that has the requested model loaded. PAL sends background work to `PAL_BATCH_MODEL`; load that model on a slot other than the chat model's.

**Enabling.** Set `PAL_BATCH_ENABLED=true` and restart the daemon. With the flag off, everything runs on the chat model. `PAL_BATCH_MODEL` picks the batch model name; `PAL_BATCH_INFERENCE_URL` overrides the batch manager URL (usually the same as main).

**Outage behavior.** If the batch slot returns `batch_unavailable`, PDF TOC detection surfaces a `BatchFallbackProposal` with retry / run-on-main / skip options. Background callers (learning scanner) log and skip silently.

**Model management.** `/model --target batch <name>` swaps the batch slot without disturbing main. `/model` shows both slots' currently loaded models.

## Document Import

Drop a file (PDF, DOCX, XLSX, PPTX, HTML, EPUB, CSV) into `_inbox/` in your vault and run `/import filename.pdf`. PAL converts it and saves each section under `sources/<document>/`, ready to search. For PDFs, a three-tier chapter detector (embedded TOC → typography → LLM-based) finds boundaries.

Details and limitations in [docs/document-import.md](docs/document-import.md).

## Development

```bash
# Install with dev dependencies
pip install -e ".[dev]"

# Run tests
pytest -v
```

## Lineage

PAL draws from:

- **PAI** (danielmiessler/Personal_AI_Infrastructure) for the algorithm, TELOS, and learning loop methodology
- **Mother** (pi-mono) for the learning system implementation (ratings, learnings, wisdom, relationships)
- **Karpathy's LLM knowledge base pattern** for keeping raw sources as the basis of what the model knows

## License

PAL's code is MIT. See [`LICENSE`](LICENSE).

PDF support uses [PyMuPDF](https://pymupdf.readthedocs.io/) through `pymupdf4llm`.
PyMuPDF is under the AGPL-3.0 or a commercial license, not MIT. If you distribute
PAL together with it, its license terms apply too.

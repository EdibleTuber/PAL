# Prompt S3 — ordering walks (audit plan step 3)

Hand this to opencode as-is. This is the last open **investigation** step; steps 5 and 6
are done (findings in `docs/audit/findings.md` sections D, S, I and W).

This is an audit pass, **not a fix round.** Produce findings. Do not change `pal/**`.
If you find something that needs fixing, write it into `findings.md` and stop.

## Base

Analyse repo `main` — verify the SHA at the moment you start:

```
git -C /mnt/secondary/projects/PAL fetch origin
git -C /mnt/secondary/projects/PAL rev-parse origin/main
```

**Do not analyse `/mnt/secondary/PAL`.** That is the deployed checkout and it lags main
(finding S1). Line numbers from it are wrong. `agent_core` is a dependency: the
authoritative copy is
`/mnt/secondary/PAL/.venv/lib/python3.12/site-packages/agent_core/` (1.13.0). Two other
divergent copies exist on disk; do not cite them and do not edit the venv.

## What an ordering walk is

Not "read the file and look for bugs." For each target: enumerate the **shared mutable
state**, find **every writer and every reader** of each piece, then walk the
**interleavings** that the event loop actually permits. A single-threaded asyncio program
reorders only at `await` points, so the question for each piece of state is always the
same:

> Is there a read-modify-write on this state with an `await` between the read and the
> write, such that another coroutine can run in that gap?

A sequence is a finding only if you can write it down as concrete numbered steps against
cited `path:line` — "task A reaches `:214` and awaits; task B enters at `:198` and
writes `self.x`; task A resumes and overwrites with its stale copy." If you cannot write
the sequence, it is not a finding; record it under Ruled out with the reason.

Report each target's state inventory even where it is clean — a walk that found nothing
is a result, and the point of this step is that sections O and I stop being empty for
the wrong reason.

## Target 1 — `pal/agent.py`

Shared state to inventory (not exhaustive; derive the rest yourself): the per-channel
history store, the scratchpad, `self.inference.default_model`, the approval registry, and
any fire-and-forget task created with `asyncio.create_task`.

Specific things to settle:

- **`turn_model`** (`pal/agent.py:482`, read at `:496`, `:524`, `:588`) was introduced by
  audit finding A3 precisely because `inference.default_model` is mutated outside the
  turn — the writer is now the framework builtin at
  `agent_core/commands/_builtin_impls.py:371`. Walk whether the snapshot actually covers
  every in-turn send, and whether anything *else* reads `default_model` mid-turn.
- **The four `maybe_scan` tasks** (`:518`, `:554`, `:611`, `:629`) are fire-and-forget
  with a done-callback (A4). Two tasks for the same channel can now be in flight at
  once. Walk what `LearningScanner.maybe_scan` touches and whether two concurrent scans
  on one channel can interleave on it.
- **History append vs replay.** On the first message to a channel after a restart the
  JSONL log is replayed to rebuild in-memory state. Walk a message arriving *during*
  replay.

## Target 2 — `pal/discord_interactions.py` (`DiscordStreamProcessor`)

This is the one I most want walked. A stream processor accumulates state across
callbacks, and Discord drives it from the gateway event loop.

- Inventory everything the processor accumulates across chunks, and identify which
  Discord API calls sit between accumulation steps.
- Walk two streams interleaving: same channel, two messages in flight; and the same
  message edited while a stream is open.
- Walk the `View` lifecycle: button callbacks (`_on_retry`, `_on_main`, `_on_skip`) now
  route through `_send_and_confirm` (finding A1). Walk a second click arriving while the
  first is awaiting, and a click arriving after the view's timeout has fired. Note that
  nothing overrides `on_timeout`, so no component is disabled on expiry — establish what
  that means for a late click.
- Walk a gateway disconnect mid-stream.

## Target 3 — the batch-fallback proposal flow

The slot-state analogue of the other audit's walk.

- Inventory the proposal lifecycle state: `create_proposal` → `event.wait()` →
  `approve` / `decline` / `expire_stale`, plus `consume` and the single-use invariant.
- There is **no background sweeper**; expiry is lazy. Walk approve-racing-expire, and a
  proposal expiring between the propose-time validation (`pal/tools/reorg.py:90`) and the
  execute-time re-validation (`:293`).
- A2 replaced an unbounded `event.wait()` with a bounded
  `asyncio.wait_for(..., timeout=max(0.1, remaining))` in `pal/commands/domain.py` and
  `pal/categorizer.py`. Walk the case where `remaining` is already negative on entry, and
  the case where the proposal is approved in the gap between the timeout firing and
  `expire_stale()` running.
- `BatchUnavailableError` is raised only when `self.is_batch`
  (`agent_core/inference.py:178-179`, `:223-224`), so a main-client failure returns
  `None` instead (`pal/pdf_structure.py:285-287`). Walk what the batch-fallback decision
  does with `None` versus the exception.

## Output

Write findings into `docs/audit/findings.md`:

- **O — ordering** for genuine ordering/interleaving defects.
- **I — observed live** only for things you reproduce against a running system; say how.
- **Ruled out** for each walked piece of state that is clean, one line with the reason.

Both sections are currently empty tables. Fill them or state explicitly that the walks
found nothing — do not leave them ambiguous.

Severity honestly: PAL is single-user, so "two users race" is not a real sequence.
"The same user double-clicks a button", "a message arrives during replay" and "a gateway
reconnect lands mid-stream" are real.

For each finding: `path:line`, the numbered interleaving, the observable consequence, and
whether it is reachable in the current code or only after a plausible change.

## Then close the ledger

After the walks, the audit's open items are done. In the same round:

- Retitle `findings.md` off "working file — synthesis in progress" and drop
  "provisional until the final dedup pass" from Status, or run that dedup pass.
- Replace `## Not yet covered` → `(pending final pass)` with what genuinely was not
  covered.
- Fix the stale line at `findings.md:162` — "the pin and the deployed runtime disagree
  (see D)" is no longer true; `pyproject.toml` pins `@v1.13.0` and the deployed venv
  reports `1.13.0`.
- Mark steps 3, 5 and 6 done in `docs/audit/notes.md`.

End commit messages with:

```
Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>
```

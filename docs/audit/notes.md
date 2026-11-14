# PAL audit — working ledger

Mirrors the inference-server audit (`/mnt/secondary/inference-server/docs/audit/`).
This file is the handoff state for a fresh session.

## Scope and inputs

- Audited code: this repo, branch `main` @ `e938761` (record the exact HEAD at
  synthesis time; also record `git status` — the two untracked
  `systemd/searxng-restart.{service,timer}` files are part of the p6 surface).
- Deployed tree: `/mnt/secondary/PAL` @ `1be5516` (2 commits ahead: agent_core
  1.13 bump, inference-server phase 6 Task 7 / Q18). Repo-vs-deployed drift is
  an input to the findings, not noise.
- Inventory: Qwen passes p1–p5 over the 33 substantive `pal/**/*.py` files
  (37 .py files, stubs <10 lines skipped) + p6 config surface (pal/config.py,
  agent_core config from the deployed venv, repo systemd units, /etc/pal/discord.env,
  host pal-*/searxng-* units). 167 pass outputs total (p6 ran as two subsets,
  see Run log).
- Inventory model: `Qwen3.6-35B-A3B-UD-IQ4_NL_XL` on the egpu slot (chosen over
  Qwen3.8-27B on main to keep the orchestrating session responsive; probes on
  2026-11-09 showed 6s/34s runtimes and 0 rejected quotes).

## Run log

- 2026-11-09: tooling landed (docs/audit/qwen/, commit a680d7e), run started
  in background at 00:04 (166 passes, est. 40–90 min).
  Log: `/tmp/opencode/pal-audit-run.log` (kept/rejected lines are the
  `name: N kept, M rejected` lines). Output: `docs/audit/qwen/out/`.
- ~01:05:54: original runner process died mid-p6 (hard kill, no kernel or
  manager log entries; died around a session idle/resume cycle — suspected
  session process-group cleanup). 164 of 165 per-file passes had completed;
  `p5_claims__pal_prompts_system` had FAILED earlier (finish_reason=length at
  the 16k cap — system.py is claim-dense).
  NOTE for future status checks: `pgrep -f run_inventory` self-matches the
  probing shell; check the log mtime or `ps -o etime -p <pid>` instead.
- 01:21: re-run launched, detached from the session (setsid nohup stdbuf),
  appending to the same log. Finished 03:32: p5_claims__pal_prompts_system
  OK (30 kept, 5 rejected at the 32k cap); p6_config_surface FAILED AGAIN —
  finish_reason=length at 32k (93,231 chars). The full 10-file config
  surface simply exceeds any sane output cap.
- Fix (commit bee5231): runner gained `--p6-files` / `--p6-name` so p6 can
  run in subsets. Launched 04:11, detached: p6a_code (pal/config.py +
  agent_core config from the deployed venv) then p6b_units_env (4 repo
  units + /etc/pal/discord.env + 3 host units), both at 32k cap. Per-subset
  summaries; merge them by hand at synthesis (noted in findings.md). The
  log ends with a `P6 SPLIT RUNS COMPLETE` line when both are done.
- 04:14: p6 split finished (p6a_code 96 kept / 21 rejected; p6b_units_env
  12 kept / 0 rejected). Inventory phase COMPLETE — no `.FAILED` files.
- Fragment recovery (same day): 20 passes had 0 kept rows because the model
  emitted field-per-line JSON fragments (all lines rejected as not_json),
  incl. 17 p5 passes and p4 for archive/discord_main/config.
  `recover_fragments.py` rejoins the rejects, re-parses the object sequence,
  and re-runs each object through the same gate (runner refactored to expose
  `check_object`; verify() behavior unchanged). Result: 418 objects parsed,
  388 recovered (30 failed the quote gate and stay rejects-only).
  p6a's 20 rejected lines were malformed model summaries
  (`{"key": "summary_key": ...}`) — not recoverable as occurrences;
  `derive_summaries.py` deterministically rebuilt per-key summaries into
  `p6a_code.summaries.jsonl` (38 keys) and `p6b_units_env.summaries.jsonl`
  (4 keys; p6b's 4 model summaries were valid and are in the .jsonl too).
- Final tally: 167 pass outputs, 1403 kept (incl. 388 recovered), 3871 raw
  stream rejects (3783 not_json fragments, 88 quote_mismatch) — rejects kept
  on disk as evidence.

## Inventory quality (carry into findings.md "Inventory quality")

- Field-per-line fragments: 20 passes recovered as above; the 30 recovered
  objects that failed the quote gate are dropped (their raw fragments remain
  in the rejects files).
- `p5_claims__pal_tools_promote_synthesis`: 0 kept, all 8 claims rejected —
  the model cited multi-line docstrings as single sentences (file
  `pal/tools/promote_synthesis.py` has docstring text split across physical
  lines, so no single line contains the quote). Not a re-run fix; the 8
  claims survive in the rejects file — verify them by hand in step 2 and say
  so in findings.md.
- p6 ran in two subsets (p6a_code / p6b_units_env) because the full 10-file
  surface exceeded the 32k output cap (93,231 chars at cap). Summaries are
  per-subset; merge by hand. p6a's key list contains both bare pattern names
  (MODEL, VAULT_PATH, ...) and PAL_-prefixed forms of the same fields —
  merge them. PAL_INFERENCE_URL is absent from p6a keys although the killed
  full run had started streaming it — confirm in agent_core source.
- p6b: `/etc/pal/discord.env` holds only 2 keys (PAL_DISCORD_TOKEN,
  PAL_DISCORD_ALLOWED_USERS) — the host relies on agent_core BaseConfig
  defaults for everything else.
- `p5_claims__pal_prompts_system` needed a 32k cap (16k was hit at 66k chars).

## Synthesis steps (for the fresh session)

1. Inventory is complete (see Run log + Inventory quality). No re-runs
   needed. Record the repo HEAD and `git status` here before writing
   findings.md.
   - DONE 2026-11-09 (synthesis session): repo HEAD `6531f32`
     (6531f32bef0d37e2fa939587f662698f663690e2) on `main`; branch
     unchanged since `e938761` + audit-tooling commits (a680d7e..6531f32).
     `git status`: clean except the two untracked
     `systemd/searxng-restart.{service,timer}` files (p6 surface).
   - Mechanical quote check (scratch script, /tmp/opencode/pal-audit/):
     1333/1341 kept leads have their quote on the exact cited line, 0
     line-drift. 8 missing, all p5: 6 in p5_claims__pal_summarizer
     (docstring sentences cited as one joined line + extra leading
     whitespace) and 2 in p5_claims__pal_prompts_system (list items
     cited with 4-space indent vs 3 in file). All 8 verified present in
     source — citation artifacts, same class as promote_synthesis.
2. Read every lead in the jsonl in source and verify it (this is where
   inventory quality is enforced). Group into the findings.md categories:
   A async/concurrency, O ordering, Q QoL/stability, D config+docs drift,
   S startup/deploy/host, W docs-vs-code, X security, plus I (observed) if
   anything surfaces live.
3. Ordering walks: `pal/agent.py`, `pal/discord_interactions.py`
   (DiscordStreamProcessor), and the batch-fallback proposal flow are the
   candidates for a state-writer/reader walk, as the slot-state walk was in
   the other audit.
   - DONE 2026-11-14: walks done in-session (not parallel subagents — GPU
     contention). O1 filed [Low] (scanner emit rebind, cross-connection
     misroute); Q7 (300 s view timeout vs 15-min registry window — no
     "expired" edit on the batch-fallback path) and Q8 (silent single-file
     LLM-TOC degradation; unreachable interactive proposal in the live
     config) filed; Target-1/2/3 blocks + state inventories in findings.md
     Ruled-out. Step-3 rows cite the current tree `2b0fac5`, not the audit
     base (see findings.md Status note).
4. Tests section: run the suite in the deployed venv
   (`/mnt/secondary/PAL/.venv/bin/python -m pytest`) — note PAL's repo has no
   .venv; coverage with branches; hermeticity (real ports, 127.0.0.1:11434
   probes from tests?).
5. Drift checks: repo `main` vs deployed `1be5516` (diff the two trees);
   repo systemd units vs `/etc/systemd/system` copies (byte-compare);
   `/etc/pal/discord.env` vs what the code expects (PAL_* keys, PAL_MODEL —
   the repo unit says `Qwen3.5-35B-A3B-Q4_K_M`, check what the host has and
   what is actually loaded per `/v1/models`); agent_core 1.4.0 pin (repo) vs
   1.13 (deployed venv) — config-surface implications.
   - DONE 2026-11-13: findings D1–D3 (repo-vs-live unit drift, README
     PAL_MODEL literal, four undocumented config fields) and S1–S3 (deployed
     tree 21 commits behind main — resolved same day 21:52 by ff-pull +
     restart; daemon is a user unit; searxng units live but untracked).
6. Docs-vs-code: README claims, docs/*.md (security.md, architecture-flows.md,
   agent_ecosystem_direction.md), systemd unit comments.
   - DONE 2026-11-13: findings W1–W8 (MoveFile docstring vs code,
     CLI-specific prompt wording, stale pal/client.py cites ×2, stale
     PR-provenance docstring, README env-table defaults, PAL_CHANNELS_DIR
     no-op, five excluded test files).
7. Write `docs/audit/findings.md` in the same format as
   `/mnt/secondary/inference-server/docs/audit/findings.md` (Status header,
   verified tables by category, Ruled out, Inventory quality, Not yet covered,
   Tests). Commit.
8. Out of scope here (later sessions): design review + phased fix plans.

## Fix rounds log

- 2026-11-13: **R6c DONE** — amended PR #24 body per
  `docs/audit/prompt_r6c_amend_pr24_body.md` (written via
  `gh api --method PATCH repos/EdibleTuber/PAL/pulls/24 --input <json>`;
  `gh pr edit` is broken on this repo). Three edits, verified by reading
  the body back from the API (byte-identical to the edited file):
  (1) round-table X1 row now leads with the resolve-based containment
  rewrite of `move_single` (`pal/reorg.py:38-47` as merged: both paths
  resolved, `is_relative_to` the root — four escape vectors + symlink
  escapes on both sides), OSError catch kept as second sentence;
  (2) Rebase sentence now says "two conflicts (`tests/test_config.py`
  and `README.md`), plus two files that merged cleanly and are worth
  noting", matching the four bullets; (3) Known residuals gained the
  batch symlink-escape bullet (`_path_inside_vault` string check at
  merge; approved-proposal-only; `docs/security.md:22` code gap
  distinct from F1's `:24` doc overstatement; missed due to a fix-brief
  defect, not an implementer miss). DEVIATION from the prompt's quoted
  text, made deliberately: the prompt said "still open on main", but
  R6b (PR #25) merged 2026-11-13 and closed it — the record now says
  "open at this PR's merge, closed by R6b", verified against
  `origin/main` (`_path_inside_vault` resolve-based at `pal/reorg.py:142`;
  security.md Path Traversal section rewritten).
- Cleanup (same day): deleted local branches `fix-audit-rounds`
  (c18d7cb) and `fix-audit-rounds-pr` (c27686c) — pre-rebase copies of
  merged PR #24; every unique commit verified ON MAIN by subject before
  `-D`. Removed merged worktree `.worktrees/r6b-batch-containment`
  (was clean); branch `fix-r6b-batch-containment` kept (not in the
  deletion list; tracks origin).

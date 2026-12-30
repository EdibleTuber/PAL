"""PAL vault write Tool subclasses.

Write-side vault mutation tools (EditFile, CreateFile, MoveFile,
DeleteFile, ReplaceInFile). Read-side tools (ReadFile, ListDirectory,
SearchContent) were dropped in favor of agent_core builtins (cat, ls,
grep), which cover the same functionality with broader capability.

All path operations use _resolve_safe to prevent vault escapes. System
directories (_-prefixed) are blocked on write operations.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from agent_core.tools.base import Tool
from agent_core.utils.frontmatter import parse_frontmatter, serialize_frontmatter
from agent_core.tools._shell_helpers import format_not_found_with_suggestions
from pal.articles import NOTES_DIR, articles_citing
from pal.sources import in_sources

if TYPE_CHECKING:
    from agent_core.agent import HandlerContext

logger = logging.getLogger(__name__)


async def _maybe_reindex(retrieval, paths: list[str]) -> dict | None:
    """Trigger reindex for the given absolute paths.

    Returns the inference server's response dict on success
    (`{job_id, status, paths}`), or None on any failure (no retrieval
    client, server unreachable, exception). Logs failures at WARN.

    Used by the 5 vault write tools to propagate `wait_for_reindex`-ready
    job_ids into their canonical {status, path, reindex} envelope.
    """
    if retrieval is None:
        return None
    try:
        return await retrieval.trigger_reindex(paths=paths)
    except Exception as exc:
        logger.warning("reindex trigger failed: %s", exc)
        return None


def _resolve_safe(vault: Path, path: str) -> Path | None:
    """Resolve a vault-relative path; return None if it escapes the vault."""
    full = (vault / path).resolve()
    if not full.is_relative_to(vault):
        return None
    return full


def _is_system_path(path: str) -> bool:
    """Return True if any component of path is _-prefixed (system dir)."""
    return any(part.startswith("_") for part in Path(path).parts)


def _source_error(vault: Path, path: str) -> str | None:
    """Articles cite sources by line, so no tool may change one."""
    if not in_sources(vault, path):
        return None
    return json.dumps({
        "status": "error",
        "path": path,
        "reason": f"sources are kept exactly as fetched and cannot be edited: {path}",
    })


# ---------------------------------------------------------------------------
# EditFile
# ---------------------------------------------------------------------------

class EditFile(Tool):
    """Rewrite the body of an existing vault file. Preserves frontmatter."""

    name = "edit_file"
    description = (
        "Rewrite the entire body of an existing vault file. Preserves frontmatter "
        "(title, tags). Use ONLY for structural overhauls where most of the body is "
        "being replaced (e.g., reorganizing sections, swapping a draft for a final "
        "version). For targeted changes (typo fix, link update, single-line edit, "
        "adding a paragraph), use replace_in_file instead. The cost difference is "
        "significant: edit_file requires retransmitting the entire body; "
        "replace_in_file only the changed strings."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    "Vault-relative path to existing file (e.g. 'Research/quantum.md'). "
                    "Call search_vault first if the exact path is uncertain."
                ),
            },
            "content": {
                "type": "string",
                "description": "New body content for the file (markdown, without frontmatter).",
            },
        },
        "required": ["path", "content"],
    }
    requires = ("config",)

    async def run(self, args: dict, ctx: "HandlerContext") -> str:
        path = args.get("path", "")
        content = args.get("content", "")

        if not path:
            return json.dumps({"status": "error", "path": "", "reason": "'path' parameter is required."})
        if not content:
            return json.dumps({"status": "error", "path": path, "reason": "'content' parameter is required."})

        if _is_system_path(path):
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": f"writing to system directories is not allowed: {path}",
            })

        vault = ctx.agent.config.vault_path.resolve()
        resolved = _resolve_safe(vault, path)
        if resolved is None:
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": f"path escapes outside vault: {path}",
            })
        if (error := _source_error(vault, path)) is not None:
            return error
        if not resolved.exists():
            base = f"file does not exist: {path} (use create_file for new files)"
            reason = format_not_found_with_suggestions(ctx.agent.config.vault_path, path, base)
            return json.dumps({"status": "error", "path": path, "reason": reason})

        wiki = getattr(ctx.agent, "wiki", None)
        if wiki is None:
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": "write operations are not available (no wiki manager).",
            })

        # Every field stays: an article's `sources` is what it is updated from.
        meta, _ = wiki.read_article(path)
        meta.setdefault("title", Path(path).stem)
        meta["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        resolved.write_text(serialize_frontmatter(meta, content), encoding="utf-8")
        wiki.rebuild_index()
        wiki.git_commit(f"Edit {path} via chat")

        reindex = await _maybe_reindex(getattr(ctx.agent, "retrieval", None), [str(resolved)])
        return json.dumps({"status": "updated", "path": path, "reindex": reindex})


# ---------------------------------------------------------------------------
# CreateFile
# ---------------------------------------------------------------------------

class CreateFile(Tool):
    """Create a new note under notes/. Refuses to overwrite. Triggers reindex on success."""

    name = "create_file"
    description = (
        "Create a new note under notes/. Articles are written only by "
        "write_article or consolidate, from sources, never by create_file. If the "
        "user asks for a new article, use write_article on saved sources, or "
        "propose research if there are none."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    "Vault-relative path under notes/ (e.g. 'notes/my-note.md'). "
                    "Must not already exist."
                ),
            },
            "title": {
                "type": "string",
                "description": "Article title for frontmatter.",
            },
            "content": {
                "type": "string",
                "description": "Body content for the file (markdown, without frontmatter).",
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional tags for frontmatter.",
            },
        },
        "required": ["path", "title", "content"],
    }
    requires = ("config",)

    async def run(self, args: dict, ctx: "HandlerContext") -> str:
        path = args.get("path", "")
        title = args.get("title", "")
        content = args.get("content", "")
        tags = args.get("tags")

        if not path:
            return json.dumps({"status": "error", "path": "", "reason": "'path' parameter is required."})
        if not title:
            return json.dumps({"status": "error", "path": path, "reason": "'title' parameter is required."})
        if not content:
            return json.dumps({"status": "error", "path": path, "reason": "'content' parameter is required."})

        if _is_system_path(path):
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": f"writing to system directories is not allowed: {path}",
            })

        vault = ctx.agent.config.vault_path.resolve()
        resolved = _resolve_safe(vault, path)
        if resolved is None:
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": f"path escapes outside vault: {path}",
            })
        if resolved.exists():
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": f"file already exists: {path} (use edit_file to modify)",
            })

        wiki = getattr(ctx.agent, "wiki", None)
        if wiki is None:
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": "write operations are not available (no wiki manager).",
            })

        if not resolved.is_relative_to(vault / NOTES_DIR) or resolved.suffix != ".md":
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": (
                    f"create_file only writes .md files under notes/ (got: {path}). "
                    "Use write_article for articles."
                ),
            })

        wiki.write_article(path, title, content, tags=tags)
        wiki.git_commit(f"Create {path} via chat")

        reindex = await _maybe_reindex(getattr(ctx.agent, "retrieval", None), [str(resolved)])
        return json.dumps({"status": "created", "path": path, "reindex": reindex})


# ---------------------------------------------------------------------------
# MoveFile
# ---------------------------------------------------------------------------

class MoveFile(Tool):
    """Move a single vault article from src to dst via Reorganizer. Triggers reindex on success."""

    name = "move_file"
    description = (
        "Move a single vault article from src to dst. Use for quick "
        "re-categorization (for example, moving a mis-categorized "
        "article from Security/ to IoT/). For batch moves or merges, "
        "use propose_reorg instead. Triggers reindex. Rejects paths "
        "inside sources/ or underscore-prefixed system directories."
    )
    parameters = {
        "type": "object",
        "properties": {
            "src": {
                "type": "string",
                "description": (
                    "Vault-relative path to existing file (e.g. 'Security/foo.md'). "
                    "Call search_vault first if the exact path is uncertain."
                ),
            },
            "dst": {
                "type": "string",
                "description": (
                    "Vault-relative destination path (e.g. 'IoT/foo.md'). Must not exist."
                ),
            },
        },
        "required": ["src", "dst"],
    }
    requires = ("config",)

    async def run(self, args: dict, ctx: "HandlerContext") -> str:
        src = (args.get("src") or "").strip()
        dst = (args.get("dst") or "").strip()
        if not src or not dst:
            return json.dumps({"status": "error", "path": "", "reason": "src and dst are required"})

        reorganizer = getattr(ctx.agent, "reorganizer", None)
        if reorganizer is None:
            return json.dumps({"status": "error", "path": src, "reason": "reorganizer not available"})

        vault = ctx.agent.config.vault_path.resolve()
        resolved_src = _resolve_safe(vault, src)
        if resolved_src is None:
            return json.dumps({
                "status": "error",
                "path": src,
                "reason": f"src path escapes outside vault: {src}",
            })
        if not resolved_src.exists():
            base = f"file does not exist: {src}"
            reason = format_not_found_with_suggestions(ctx.agent.config.vault_path, src, base)
            return json.dumps({"status": "error", "path": src, "reason": reason})

        resolved_dst = _resolve_safe(vault, dst)
        if resolved_dst is None:
            return json.dumps({
                "status": "error",
                "path": dst,
                "reason": f"dst path escapes outside vault: {dst}",
            })

        try:
            reorganizer.move_single(src, dst)
        except (FileNotFoundError, FileExistsError, ValueError, OSError) as exc:
            return json.dumps({"status": "error", "path": src, "reason": str(exc)})

        wiki = getattr(ctx.agent, "wiki", None)
        if wiki is not None:
            wiki.git_commit(f"move: {src} -> {dst}")

        absolute_dst = str((ctx.agent.config.vault_path / dst).resolve())
        reindex = await _maybe_reindex(getattr(ctx.agent, "retrieval", None), [absolute_dst])
        return json.dumps({
            "status": "moved",
            "path": src,
            "dst": dst,
            "reindex": reindex,
        })


# ---------------------------------------------------------------------------
# DeleteFile
# ---------------------------------------------------------------------------

class DeleteFile(Tool):
    """Delete a vault file. Atomic git rm. Reversible via git history."""

    name = "delete_file"
    description = (
        "Delete a vault file. Stages the removal atomically via git rm and commits. "
        "Recoverable from git history with `git revert`. Refuses paths in "
        "`_`-prefixed system directories. "
        "Triggers reindex to remove the file from the embedding store. Reports if "
        "reindex fails so the caller knows the embedding store is temporarily stale."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    "Vault-relative path to existing file (e.g. 'Hardware/old-article.md'). "
                    "Call search_vault first if the exact path is uncertain."
                ),
            },
        },
        "required": ["path"],
    }
    requires = ("config",)

    async def run(self, args: dict, ctx: "HandlerContext") -> str:
        path = args.get("path", "")
        if not path:
            return json.dumps({"status": "error", "path": "", "reason": "'path' parameter is required."})

        if _is_system_path(path):
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": f"writing to system directories is not allowed: {path}",
            })

        vault = ctx.agent.config.vault_path.resolve()
        resolved = _resolve_safe(vault, path)
        if resolved is None:
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": f"path escapes outside vault: {path}",
            })
        if not resolved.exists():
            base = f"file does not exist: {path}"
            reason = format_not_found_with_suggestions(ctx.agent.config.vault_path, path, base)
            return json.dumps({"status": "error", "path": path, "reason": reason})

        wiki = getattr(ctx.agent, "wiki", None)
        if wiki is None:
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": "write operations are not available (no wiki manager).",
            })

        rel = str(resolved.relative_to(vault))
        citing = articles_citing(vault, rel)
        if citing:
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": f"articles cite this source: {', '.join(citing)}",
            })

        try:
            wiki.git_rm(path)
        except Exception as exc:
            return json.dumps({"status": "error", "path": path, "reason": f"git rm failed: {exc}"})

        try:
            wiki.git_commit(f"Delete {path} via chat")
        except Exception as exc:
            return json.dumps({
                "status": "deleted_uncommitted",
                "path": path,
                "warning": f"git commit failed; staged removal in index, manual recovery required: {exc}",
            })

        reindex = await _maybe_reindex(getattr(ctx.agent, "retrieval", None), [str(resolved)])
        return json.dumps({"status": "deleted", "path": path, "reindex": reindex})


# ---------------------------------------------------------------------------
# ReplaceInFile
# ---------------------------------------------------------------------------

class ReplaceInFile(Tool):
    """Replace exact string match in body of a vault file. Frontmatter preserved."""

    name = "replace_in_file"
    description = (
        "Replace an exact string match in the body of an existing vault file. "
        "Frontmatter is parsed and reattached unchanged; this tool does not modify "
        "YAML metadata. Whitespace-sensitive. Requires old_string to be unique "
        "in the body unless replace_all is true. Useful for targeted edits without "
        "rewriting the whole body, including appending content (use the trailing "
        "portion of the body as old_string and the same trailing portion plus your "
        "new content as new_string)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    "Vault-relative path to existing file (e.g. 'Research/quantum.md'). "
                    "Call search_vault first if the exact path is uncertain."
                ),
            },
            "old_string": {
                "type": "string",
                "description": (
                    "Exact string to find in the body. Must appear in the body. Must "
                    "be unique unless replace_all is true. Whitespace-sensitive (preserve "
                    "indentation and newlines exactly). To make a non-unique match unique, "
                    "widen old_string to include surrounding lines."
                ),
            },
            "new_string": {
                "type": "string",
                "description": (
                    "Replacement string. Empty string deletes the matched content."
                ),
            },
            "replace_all": {
                "type": "boolean",
                "description": (
                    "If true, replace every occurrence of old_string in the body. If "
                    "false (default), require old_string to be unique and replace one "
                    "occurrence."
                ),
                "default": False,
            },
        },
        "required": ["path", "old_string", "new_string"],
    }
    requires = ("config",)

    async def run(self, args: dict, ctx: "HandlerContext") -> str:
        path = args.get("path", "")
        old_string = args.get("old_string", "")
        new_string = args.get("new_string")
        replace_all = bool(args.get("replace_all", False))

        if not path:
            return json.dumps({"status": "error", "path": "", "reason": "'path' parameter is required."})
        if not old_string:
            return json.dumps({"status": "error", "path": path, "reason": "'old_string' parameter is required."})
        if new_string is None:
            return json.dumps({"status": "error", "path": path, "reason": "'new_string' parameter is required."})

        if _is_system_path(path):
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": f"writing to system directories is not allowed: {path}",
            })

        vault = ctx.agent.config.vault_path.resolve()
        resolved = _resolve_safe(vault, path)
        if resolved is None:
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": f"path escapes outside vault: {path}",
            })
        if (error := _source_error(vault, path)) is not None:
            return error
        if not resolved.exists():
            base = f"file does not exist: {path}"
            reason = format_not_found_with_suggestions(ctx.agent.config.vault_path, path, base)
            return json.dumps({"status": "error", "path": path, "reason": reason})

        wiki = getattr(ctx.agent, "wiki", None)
        if wiki is None:
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": "write operations are not available (no wiki manager).",
            })

        original_text = resolved.read_text(encoding="utf-8")
        meta, body = parse_frontmatter(original_text)

        count = body.count(old_string)
        if count == 0:
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": f"old_string not found in body of {path}",
            })
        if count > 1 and not replace_all:
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": (
                    f"old_string appears {count} times in body of {path}; "
                    f"pass replace_all=true, or widen old_string to include surrounding "
                    f"lines until it is unique in the body."
                ),
            })

        if old_string == new_string:
            return json.dumps({
                "status": "no_change",
                "path": path,
                "occurrences": 0,
                "reindex": None,
                "note": "no-op (old_string equals new_string)",
            })

        if replace_all:
            new_body = body.replace(old_string, new_string)
            occurrences = count
        else:
            new_body = body.replace(old_string, new_string, 1)
            occurrences = 1

        resolved.write_text(serialize_frontmatter(meta, new_body), encoding="utf-8")

        try:
            wiki.git_commit(f"Edit {path} via chat (replace_in_file)")
        except Exception as exc:
            # Restore original content
            resolved.write_text(original_text, encoding="utf-8")
            return json.dumps({
                "status": "error",
                "path": path,
                "reason": f"git commit failed; original content restored: {exc}",
            })

        reindex = await _maybe_reindex(getattr(ctx.agent, "retrieval", None), [str(resolved)])
        return json.dumps({
            "status": "replaced",
            "path": path,
            "occurrences": occurrences,
            "reindex": reindex,
        })

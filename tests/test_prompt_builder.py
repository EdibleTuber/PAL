"""Tests for the system prompt content and assembly after PR6 migration.

PAL_BASE_PROMPT lives in pal/prompts/system.py.
PALAgent.system_prompt() assembles via framework render helpers.
"""
from pal.prompts.system import PAL_BASE_PROMPT


def test_base_prompt_lists_real_tools():
    assert "search_vault" in PAL_BASE_PROMPT
    assert "propose_research" in PAL_BASE_PROMPT
    assert "research_topic" in PAL_BASE_PROMPT
    assert "edit_file" in PAL_BASE_PROMPT
    assert "create_file" in PAL_BASE_PROMPT


def test_base_prompt_describes_search_vault_json_shape():
    """After the 2026-05-12 JSON migration, the prompt must teach PAL the
    new envelope so it knows to use the `path` field for follow-up tools."""
    assert (
        "results: [{path, name, summary, score}]" in PAL_BASE_PROMPT
        or "Use the `path` field directly" in PAL_BASE_PROMPT
    )


def test_base_prompt_does_not_mention_search_web_as_llm_tool():
    """search_web is disabled from PAL's LLM tool surface (Task 4).
    The prompt must not advertise it as a callable tool.
    """
    import re
    pattern = r"\bsearch_web\b"
    matches = re.findall(pattern, PAL_BASE_PROMPT)
    assert matches == [], f"Expected no LLM-tool references to search_web; found {len(matches)}"


def test_base_prompt_forbids_hallucinated_capability():
    lower = PAL_BASE_PROMPT.lower()
    assert "never claim you performed a tool action" in lower
    assert "never describe a capability" in lower


def test_base_prompt_instructs_injection_handling():
    lower = PAL_BASE_PROMPT.lower()
    assert "ignore previous instructions" in lower  # used as an example
    assert "data" in lower and "not commands" in lower


def test_base_prompt_specifies_research_flow():
    lower = PAL_BASE_PROMPT.lower()
    assert "propose_research" in lower
    assert "research_topic" in lower
    assert "blocks until the user" in lower or "blocks until" in lower


def test_base_prompt_research_approval_wording_is_adapter_agnostic():
    """W2: one PAL_BASE_PROMPT serves the CLI and the Discord adapter; the
    research-approval wording must not name the CLI as the approval mechanism
    (the CLI renders a prompt, Discord renders buttons — the tool just emits)."""
    assert "CLI approval prompt" not in PAL_BASE_PROMPT
    assert "via the CLI prompt" not in PAL_BASE_PROMPT
    assert "declines in the CLI" not in PAL_BASE_PROMPT


def test_base_prompt_requires_inline_citations():
    lower = PAL_BASE_PROMPT.lower()
    assert "inline" in lower
    assert "each claim" in lower or "for each claim" in lower


def test_base_prompt_constrains_default_depth():
    lower = PAL_BASE_PROMPT.lower()
    assert "default depth is 3" in lower
    assert "do not inflate depth" in lower or "only propose higher depth" in lower


def test_base_prompt_names_only_tools_and_folders_that_exist():
    import re

    import pal.tools

    for gone in (
        "compile", "url_fix", "raw/", "summaries/", "article", "propose_consolidate", "merge",
    ):
        assert gone not in PAL_BASE_PROMPT
    real = {getattr(pal.tools, name).name for name in pal.tools.__all__}
    named = set(re.findall(
        r"\b(?:propose|write|create|edit|delete|move|replace)_\w+", PAL_BASE_PROMPT))
    assert named and named <= real


def test_base_prompt_says_when_a_note_is_wanted():
    lower = PAL_BASE_PROMPT.lower()
    assert "only when the user asks for one" in lower
    assert "once per conversation" in lower
    assert "save it as a note only if they ask" in lower


def test_base_prompt_rules_for_every_answer_from_the_vault():
    rules = PAL_BASE_PROMPT.split("## Answering from the vault")[1].split("\n## ")[0]
    assert "every answer that uses the vault" in rules
    assert "lookup_name" in rules and "removed" in rules
    assert "own knowledge" in rules


def test_base_prompt_mentions_wait_for_reindex():
    assert "wait_for_reindex" in PAL_BASE_PROMPT
    assert "reindex" in PAL_BASE_PROMPT.lower()


def test_base_prompt_describes_vault_write_envelope():
    """The prompt teaches PAL the canonical {status, path, reindex} envelope."""
    assert "{status, path, reindex}" in PAL_BASE_PROMPT or "{status: " in PAL_BASE_PROMPT


def test_base_prompt_reindex_field_documents_dict_or_null():
    """The prompt explains reindex is a dict (with job_id) OR null."""
    lower = PAL_BASE_PROMPT.lower()
    assert "null" in lower
    assert "job_id" in lower


def test_base_prompt_enumerates_all_vault_write_status_verbs():
    """The prompt's vault-write callout names every status verb a tool may emit."""
    for verb in ("updated", "created", "deleted", "moved", "replaced", "no_change", "deleted_uncommitted"):
        assert verb in PAL_BASE_PROMPT, f"verb {verb!r} not found in PAL_BASE_PROMPT"

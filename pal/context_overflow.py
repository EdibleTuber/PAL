"""User-facing text for agent_core's ContextOverflowError.

agent_core raises it while assembling a request that does not fit the context
window even after older messages were compacted. Its own message lists config
keys and token estimates, which belong in the log.
"""
from __future__ import annotations

from pal.config import PALConfig


def overflow_message(config: PALConfig) -> str:
    return (
        "This is too large for my context window "
        f"({config.context_window_tokens:,} tokens), even without the older messages. "
        "Try a shorter message, or ask for less at once "
        "(for example, one article instead of several)."
    )

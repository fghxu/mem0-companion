"""On-demand trigger-phrase matcher (DESIGN §12.3).

The regex itself is built by ``config.Config.trigger_regex()`` (word-boundary,
case-insensitive, from ``on_demand_recall.phrases``). This module is the thin decision
layer the dispatcher uses: *should this prompt fire a recall search?* It encodes the
one rule the config regex cannot — the trigger only applies to **non-first** prompts
(the first prompt already searches on length, so a trigger phrase there must not cause
a second search).
"""
from __future__ import annotations

import re


def matches(prompt: str, cfg) -> bool:
    """True if the prompt contains a configured trigger phrase (word-boundary)."""
    rx = cfg.trigger_regex()
    return bool(rx and rx.search(prompt or ""))


def should_search(prompt: str, *, is_first: bool, cfg) -> bool:
    """Decide whether a user-prompt triggers a recall search (§12.3).

    - First prompt: search only if it meets ``min_query_chars`` (length rule; the
      trigger phrase is irrelevant here — no double-search, TC-OND-05).
    - Later prompts: search only on a trigger-phrase match.
    """
    if is_first:
        return len(prompt or "") >= max(cfg.min_query_chars, 1)
    return matches(prompt, cfg)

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

from mem0_adapter import entities, tags

_ACK_STRIP = re.compile(r"^[\s\W_]+|[\s\W_]+$")


def matches(prompt: str, cfg) -> bool:
    """True if the prompt contains a configured trigger phrase (word-boundary).

    Strictly config-regex driven (``on_demand_recall.phrases``) — no hardcoded
    English rules here, so a custom phrase list fully replaces the defaults
    (TC-OND-02).
    """
    rx = cfg.trigger_regex()
    return bool(rx and rx.search(prompt or ""))


def should_search(prompt: str, *, is_first: bool, cfg) -> bool:
    """Decide whether a user-prompt triggers a recall search (§12.3).

    - First prompt: search only if it meets ``min_query_chars`` (length rule; the
      trigger phrase is irrelevant here — no double-search, TC-OND-05).
    - Later prompts: search on a trigger-phrase match **or** an inline
      ``#hashtag`` (NEW-3), but only while ``on_demand_recall.enabled`` is true.
    """
    if is_first:
        return len(prompt or "") >= max(cfg.min_query_chars, 1)
    if not (getattr(cfg, "on_demand_recall", None) or {}).get("enabled", True):
        return False
    if matches(prompt, cfg):
        return True
    return bool(tags.extract_hashtags(prompt or ""))


def should_auto_recall(prompt: str, *, cfg, topic_keywords=()) -> bool:
    """Decide whether a non-first prompt should use automatic bridge recall."""
    rms = getattr(cfg, "recall_mid_session", None) or {}
    if not rms.get("enabled", True):
        return False
    text = (prompt or "").strip()
    normalized = _ACK_STRIP.sub("", text.lower())
    acknowledgements = {str(value).lower() for value in rms.get("ack_phrases") or ()}
    if not normalized or normalized in acknowledgements:
        return False
    if len(text) >= int(rms.get("min_prompt_chars", 25)):
        return True
    if entities.error_tokens(text):
        return True
    lowered = text.lower()
    return any(keyword and str(keyword).lower() in lowered for keyword in topic_keywords)

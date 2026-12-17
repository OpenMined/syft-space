"""Prompt caching markers for the providers that need them.

OpenAI, DeepSeek, Grok, Gemini and most others cache a repeated prompt prefix
by themselves: nothing is sent for it. Anthropic models cache only up to an
explicit ``cache_control`` marker on a content block; through OpenRouter the
marker goes on a text part of the message content. A marker is a 5-minute
entry: the write costs 1.25x the input price, a read 0.1x (0.05x on Claude
Opus 5.5), and OpenRouter's ``usage.cost`` already reflects both.

Only the content shape changes: the text the model reads is the same.
"""

from __future__ import annotations

from typing import Any

from syft_benchmark.config import Settings
from syft_benchmark.llm import catalog
from syft_benchmark.llm.providers import ProviderKind, kind_for_url

MARKER: dict[str, str] = {"type": "ephemeral"}

# Vendors whose models cache only at a marker.
_MARKED_VENDORS = frozenset({"anthropic"})


def takes_markers(model: str, url: str, conf: Settings) -> bool:
    """Whether a call to ``model`` at ``url`` needs explicit cache markers:
    an Anthropic model through OpenRouter."""
    if kind_for_url(url) is not ProviderKind.OPENROUTER:
        return False
    return catalog.load(conf).vendor_of(model) in _MARKED_VENDORS


def _part(text: str, *, marked: bool) -> dict[str, Any]:
    part: dict[str, Any] = {"type": "text", "text": text}
    if marked:
        part["cache_control"] = dict(MARKER)
    return part


def marked_messages(system: str, user: str, prefix: str = "") -> list[dict[str, Any]]:
    """A system/user pair with a marker at the end of the system prompt and,
    when ``user`` starts with a non-empty ``prefix``, at the end of that prefix.

    The parts join back into exactly ``system`` and ``user``.
    """
    messages: list[dict[str, Any]] = []
    if system:
        messages.append({"role": "system", "content": [_part(system, marked=True)]})
    rest = user
    parts: list[dict[str, Any]] = []
    if prefix and user.startswith(prefix) and len(prefix) < len(user):
        parts.append(_part(prefix, marked=True))
        rest = user[len(prefix) :]
    parts.append(_part(rest, marked=False))
    messages.append({"role": "user", "content": parts})
    return messages


def cache_usage(usage: dict[str, Any] | None) -> dict[str, Any]:
    """One call's input tokens, of them read from the cache and written to it,
    from the provider's usage (OpenRouter's ``prompt_tokens_details``); None —
    not reported."""
    usage = usage or {}
    details = usage.get("prompt_tokens_details")
    details = details if isinstance(details, dict) else {}
    return {
        "input_tokens": usage.get("prompt_tokens"),
        "cached_input_tokens": details.get("cached_tokens"),
        "cache_write_tokens": details.get("cache_write_tokens"),
    }

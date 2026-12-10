"""Context assembly with a token budget per layer.

The prompt's context is built from layers — what this user told us, recent session
summaries, shared knowledge, collaborators' memory, operational data — and each
layer gets its own token budget. Items are added in retrieval order until the
layer's budget is spent; the rest are dropped and counted. The returned report is
what the UI shows as "context layers used" and what the turn record stores.

Token counts use tiktoken when it's installed, otherwise ~4 characters per token;
either way they're estimates of the prompt's size, not the provider's billing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

try:
    import tiktoken

    _ENC = None

    def estimate_tokens(text: str) -> int:
        global _ENC
        if not text:
            return 0
        if _ENC is None:
            try:
                _ENC = tiktoken.get_encoding("o200k_base")
            except Exception as e:  # noqa: BLE001 - e.g. offline, encoding not cached
                logging.getLogger(__name__).info("tiktoken unavailable, estimating ~4 chars/token: %s", e)
                _ENC = False
        if _ENC:
            return len(_ENC.encode(text))
        return max(1, len(text) // 4)
except ImportError:  # pragma: no cover - optional dependency
    def estimate_tokens(text: str) -> int:
        return max(1, len(text) // 4) if text else 0


DEFAULT_BUDGETS = {"user_facts": 400, "summaries": 300, "knowledge": 500, "collaborators": 200,
                   "operational": 800}


@dataclass
class Layer:
    name: str                       # key used for budgets, e.g. "user_facts"
    heading: str                    # line that introduces the layer in the prompt
    items: list[dict] = field(default_factory=list)  # {"text", "label", "meta"}


def assemble(layers: list[Layer], budgets: Optional[dict] = None) -> tuple[list[str], list[dict]]:
    """Return (prompt lines, report). Report: one entry per layer with used items,
    tokens, budget and how many items didn't fit."""
    budgets = {**DEFAULT_BUDGETS, **(budgets or {})}
    lines: list[str] = []
    report: list[dict] = []
    for layer in layers:
        budget = int(budgets.get(layer.name, 10_000))
        used, tokens, dropped = [], 0, 0
        for item in layer.items:
            t = estimate_tokens(item["text"])
            if tokens + t > budget:
                dropped += 1
                continue
            used.append(item)
            tokens += t
        if used:
            lines.append(f"\n{layer.heading}")
            lines.extend(f"- {i['text']}" for i in used)
        report.append({"layer": layer.name, "items": [
            {"text": i["text"][:300], "raw": i.get("raw") or i["text"], "label": i.get("label", ""),
             "meta": i.get("meta", {})} for i in used],
            "tokens": tokens, "budget": budget, "dropped": dropped})
    return lines, report

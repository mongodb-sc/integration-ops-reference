"""Persisted token ledger: every LLM call and every turn, with cost, in MongoDB.

Two collections in the agent's database:

- ``token_ledger`` — one document per LLM call (input/output/cached tokens, model,
  step label, cost), written as soon as the call returns.
- ``turns`` — one document per ``chat()`` turn: the question, the cache decision,
  the context layers used, the turn's tokens and cost, and what a turn without the
  cache would have cost.

Because both are ordinary collections, cost questions are aggregations:
``cost_per_day()`` groups turns by UTC day — the "cost per day" figure.

Prices are public list prices in USD per 1M tokens and are illustrative; contract
rates differ. Unknown models are priced at ``DEFAULT_PRICE`` and flagged.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult
from pymongo import ASCENDING, DESCENDING

logger = logging.getLogger(__name__)

# model -> (input, output, cached input) USD per 1M tokens (list prices).
PRICES: dict[str, tuple[float, float, float]] = {
    "gpt-4o-mini": (0.15, 0.60, 0.075),
    "gpt-4o": (2.50, 10.00, 1.25),
    "gpt-4.1": (2.00, 8.00, 0.50),
    "gpt-4.1-mini": (0.40, 1.60, 0.10),
    "gpt-4.1-nano": (0.10, 0.40, 0.025),
    "gpt-5": (1.25, 10.00, 0.125),
    "gpt-5-mini": (0.25, 2.00, 0.025),
    "gpt-5-nano": (0.05, 0.40, 0.005),
}
DEFAULT_PRICE = (0.15, 0.60, 0.075)

LEDGER = "token_ledger"
TURNS = "turns"


def price_for(model: Optional[str]) -> tuple[tuple[float, float, float], bool]:
    """(prices, known) for a model name; tolerant of provider prefixes and dated suffixes."""
    name = (model or "").lower().split("/")[-1]
    if name in PRICES:
        return PRICES[name], True
    # Longest known name the model starts with, e.g. "gpt-4o-mini-2024-07-18".
    for known in sorted(PRICES, key=len, reverse=True):
        if name.startswith(known):
            return PRICES[known], True
    return DEFAULT_PRICE, False


def cost_usd(model: Optional[str], input_tokens: int, output_tokens: int, cached_input: int = 0) -> float:
    """List-price cost of one call. Cached input tokens are billed at the cached rate."""
    (p_in, p_out, p_cached), _ = price_for(model)
    fresh_in = max(0, int(input_tokens) - int(cached_input))
    return round((fresh_in * p_in + int(cached_input) * p_cached + int(output_tokens) * p_out) / 1e6, 8)


def extract_usage(response: LLMResult) -> dict:
    """Input/output/cached token counts and the model name from a LangChain LLMResult."""
    input_tokens = output_tokens = cached = 0
    model = None
    llm_output = getattr(response, "llm_output", None) or {}
    usage = llm_output.get("token_usage") or llm_output.get("usage") or {}
    model = llm_output.get("model_name") or llm_output.get("model")
    if usage:
        input_tokens = usage.get("prompt_tokens") or usage.get("input_tokens") or 0
        output_tokens = usage.get("completion_tokens") or usage.get("output_tokens") or 0
        details = usage.get("prompt_tokens_details") or {}
        cached = (details.get("cached_tokens") if isinstance(details, dict) else 0) or 0
    if not (input_tokens or output_tokens):
        try:
            for gen_list in response.generations:
                for gen in gen_list:
                    msg = getattr(gen, "message", None)
                    meta = getattr(msg, "usage_metadata", None) if msg else None
                    if meta:
                        input_tokens += meta.get("input_tokens", 0)
                        output_tokens += meta.get("output_tokens", 0)
                        cached += (meta.get("input_token_details") or {}).get("cache_read", 0) or 0
                    rmeta = getattr(msg, "response_metadata", None) if msg else None
                    if rmeta and not model:
                        model = rmeta.get("model_name") or rmeta.get("model")
        except Exception as e:  # noqa: BLE001 - usage is best effort
            logger.warning("couldn't read token usage from the LLM response: %s", e)
    return {"input": int(input_tokens or 0), "output": int(output_tokens or 0),
            "cached_input": int(cached or 0), "model": model}


class LedgerCallback(BaseCallbackHandler):
    """Collects the LLM calls of one turn. The agent sets ``label`` before each call
    ("answer", "fact extraction", "summary", "revalidate") and ``turn_id`` per turn."""

    def __init__(self, ledger: "Ledger", default_model: Optional[str] = None):
        self.ledger = ledger
        self.default_model = default_model
        self.turn_id: Optional[str] = None
        self.user_id: Optional[str] = None
        self.label = "llm call"
        self.calls: list[dict] = []

    def start_turn(self, turn_id: str, user_id: str) -> None:
        self.turn_id, self.user_id, self.calls = turn_id, user_id, []

    def on_llm_end(self, response: LLMResult, **kwargs) -> None:
        u = extract_usage(response)
        model = u["model"] or self.default_model
        call = {
            "turn_id": self.turn_id, "user_id": self.user_id, "call_index": len(self.calls),
            "label": self.label, "model": model, "input": u["input"], "output": u["output"],
            "cached_input": u["cached_input"], "total": u["input"] + u["output"],
            "cost_usd": cost_usd(model, u["input"], u["output"], u["cached_input"]),
            "list_cost_usd": cost_usd(model, u["input"], u["output"], 0),
            "price_known": price_for(model)[1],
        }
        self.calls.append(call)
        self.ledger.record_call(call)  # written immediately: a failed turn still shows its spend


class Ledger:
    """Writes and reads ``token_ledger`` and ``turns`` in the agent's database."""

    def __init__(self, db, agent_name: str):
        self.db = db
        self.agent = agent_name
        self.calls = db[LEDGER]
        self.turns = db[TURNS]

    def setup(self) -> None:
        self.calls.create_index([("turn_id", ASCENDING), ("call_index", ASCENDING)])
        self.calls.create_index([("created_at", DESCENDING)])
        self.turns.create_index([("day", ASCENDING), ("agent", ASCENDING)])
        self.turns.create_index([("user_id", ASCENDING), ("created_at", DESCENDING)])

    @staticmethod
    def new_turn_id() -> str:
        return uuid.uuid4().hex

    def record_call(self, call: dict) -> None:
        try:
            self.calls.insert_one({**call, "agent": self.agent, "created_at": datetime.now(timezone.utc)})
        except Exception as e:  # noqa: BLE001 - accounting must never break a turn
            logger.warning("couldn't write the LLM call to token_ledger: %s", e)

    def record_turn(self, turn: dict) -> None:
        now = datetime.now(timezone.utc)
        doc = {"agent": self.agent, "created_at": now, "day": now.strftime("%Y-%m-%d"), **turn}
        try:
            self.turns.replace_one({"_id": doc["_id"]}, doc, upsert=True)
        except Exception as e:  # noqa: BLE001 - accounting must never break a turn
            logger.warning("couldn't write the turn record: %s", e)

    # ------------------------------------------------------------- reporting
    def cost_per_day(self, days: int = 14, user_id: Optional[str] = None) -> list[dict]:
        """Per UTC day: turns, LLM calls, tokens, cost, cost without the cache, cache hits."""
        since = datetime.now(timezone.utc) - timedelta(days=days)
        match: dict = {"agent": self.agent, "created_at": {"$gte": since}}
        if user_id:
            match["user_id"] = user_id
        pipeline = [
            {"$match": match},
            {"$group": {
                "_id": "$day",
                "turns": {"$sum": 1},
                "llm_calls": {"$sum": "$llm_calls"},
                "tokens": {"$sum": "$tokens"},
                "cost_usd": {"$sum": "$cost_usd"},
                "baseline_cost_usd": {"$sum": "$baseline_cost_usd"},
                "cache_hits": {"$sum": {"$cond": [{"$eq": ["$cache.action", "reuse"]}, 1, 0]}},
            }},
            {"$sort": {"_id": 1}},
            {"$project": {"_id": 0, "day": "$_id", "turns": 1, "llm_calls": 1, "tokens": 1,
                          "cost_usd": {"$round": ["$cost_usd", 6]},
                          "baseline_cost_usd": {"$round": ["$baseline_cost_usd", 6]},
                          "cache_hits": 1}},
        ]
        return list(self.turns.aggregate(pipeline))

    def turn_calls(self, turn_id: str) -> list[dict]:
        return list(self.calls.find({"turn_id": turn_id}, {"_id": 0}).sort("call_index", 1))

    def recent_turns(self, user_id: Optional[str] = None, limit: int = 50) -> list[dict]:
        q = {"agent": self.agent, **({"user_id": user_id} if user_id else {})}
        return list(self.turns.find(q).sort("created_at", -1).limit(limit))

    def clear(self, user_id: Optional[str] = None) -> None:
        q = {"agent": self.agent, **({"user_id": user_id} if user_id else {})}
        self.turns.delete_many(q)
        self.calls.delete_many(q)

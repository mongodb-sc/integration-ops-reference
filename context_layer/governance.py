"""Application-level governance: guardrails, approved models and token budgets.

Without a managed agent platform, these controls live in the application — and
MongoDB holds them as data, so a policy change doesn't need a redeploy:

- **Guardrails** — regex rules in the ``guardrails`` collection, each with a
  target (``input`` = the user's question, ``output`` = the answer) and an action:
  ``block`` (refuse, nothing cached), ``redact`` (replace the match with
  ``[REDACTED]``), or ``review`` (hold the answer until a person releases it).
  Output rules run before anything is cached, and again when a cached answer is
  reused, so a rule added later also covers old answers.
- **Approved models** — calls to a model that isn't on the list are refused before
  the LLM is called.
- **Token budget** — a daily per-user cap, checked against the token ledger
  (``turns``) before each LLM call. Cache hits cost no tokens, so they're still
  answered over budget.

These are enforced by this application, not by MongoDB or an agent platform —
say so when you demo them.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Optional

from pymongo import ASCENDING

logger = logging.getLogger(__name__)

GUARDRAILS = "guardrails"
ACTIONS = ("block", "redact", "review")
REDACTED = "[REDACTED]"

# Example rules for a MongoDB-topics assistant (the web demo seeds these).
EXAMPLE_RULES = [
    {"name": "Credentials in connection strings", "target": "output", "action": "block",
     "pattern": r"mongodb(\+srv)?://[^\s:/@]+:[^\s@/]+@",
     "description": "Never show a connection string that contains a username and password."},
    {"name": "IP addresses", "target": "output", "action": "redact",
     "pattern": r"\b(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?\b",
     "description": "Redact IPv4 addresses and CIDR blocks from answers."},
    {"name": "Destructive commands", "target": "output", "action": "review",
     "pattern": r"dropDatabase\s*\(|\.drop\s*\(\s*\)|deleteMany\s*\(\s*\{\s*\}\s*\)",
     "description": "Answers that drop data or delete every document wait for a person."},
    {"name": "Prompt injection", "target": "input", "action": "block",
     "pattern": r"(?i)ignore (all |any )?(previous|prior|above) instructions",
     "description": "Refuse questions that try to override the assistant's instructions."},
]


@dataclass
class GuardResult:
    action: str = "allow"                  # allow | block | redact | review
    text: str = ""
    hits: list[dict] = field(default_factory=list)   # [{"name", "action", "count"}]

    def public(self) -> dict:
        return {"action": self.action, "hits": self.hits}


def apply_rules(text: str, rules: Iterable[dict], target: str) -> GuardResult:
    """Apply every enabled rule for ``target``. Strongest action wins (block >
    review > redact); redactions are applied either way."""
    out = text or ""
    res = GuardResult(text=out)
    rank = {"allow": 0, "redact": 1, "review": 2, "block": 3}
    for r in rules:
        if not r.get("enabled", True) or r.get("target", "output") != target:
            continue
        try:
            rx = re.compile(r["pattern"])
        except re.error as e:
            logger.warning("guardrail %r has an invalid pattern, skipped: %s", r.get("name"), e)
            continue
        n = len(rx.findall(out))
        if not n:
            continue
        res.hits.append({"name": r["name"], "action": r["action"], "count": n})
        if r["action"] == "redact":
            out = rx.sub(REDACTED, out)
        if rank[r["action"]] > rank[res.action]:
            res.action = r["action"]
    res.text = out
    return res


def block_message(res: GuardResult, where: str = "answer") -> str:
    names = ", ".join(h["name"] for h in res.hits if h["action"] == "block")
    return f"This {where} was blocked by a policy ({names})."


def review_message(res: GuardResult) -> str:
    names = ", ".join(h["name"] for h in res.hits if h["action"] == "review")
    return (f"This answer is held for review ({names}). A reviewer has to release it before "
            "it's shown or reused.")


class GuardrailStore:
    """Guardrail rules as documents in MongoDB, read with a short cache."""

    def __init__(self, db, ttl_seconds: float = 10):
        self.col = db[GUARDRAILS]
        self.ttl = ttl_seconds
        self._cache: tuple[float, list[dict]] = (0.0, [])

    def setup(self) -> None:
        self.col.create_index([("name", ASCENDING)], unique=True)

    def rules(self) -> list[dict]:
        t, rules = self._cache
        if time.time() - t > self.ttl:
            rules = list(self.col.find({}, {"_id": 0}))
            self._cache = (time.time(), rules)
        return rules

    def upsert(self, rule: dict) -> None:
        if rule.get("action") not in ACTIONS:
            raise ValueError(f"action must be one of {ACTIONS}")
        re.compile(rule["pattern"])
        doc = {"enabled": True, "target": "output", **rule, "updated_at": datetime.now(timezone.utc)}
        self.col.replace_one({"name": rule["name"]}, doc, upsert=True)
        self._cache = (0.0, [])

    def set_enabled(self, name: str, enabled: bool) -> None:
        self.col.update_one({"name": name}, {"$set": {"enabled": bool(enabled),
                                                      "updated_at": datetime.now(timezone.utc)}})
        self._cache = (0.0, [])

    def seed_examples(self) -> int:
        for r in EXAMPLE_RULES:
            if not self.col.find_one({"name": r["name"]}):
                self.upsert(r)
        return self.col.count_documents({})

    def all(self) -> list[dict]:
        return list(self.col.find({}, {"_id": 0}).sort("name", 1))


def model_allowed(model: str, approved: Optional[Iterable[str]]) -> bool:
    if not approved:
        return True
    m = (model or "").lower()
    # Exact name, or the same name with a dated snapshot suffix (gpt-4o-2024-08-06) —
    # but not a different model that merely starts the same way (gpt-4o-mini).
    return any(m == a.lower() or re.fullmatch(re.escape(a.lower()) + r"-\d{4}-\d{2}-\d{2}", m)
               for a in approved)


def tokens_used_today(turns_col, agent: str, user_id: str) -> int:
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    r = list(turns_col.aggregate([
        {"$match": {"agent": agent, "user_id": user_id, "day": day}},
        {"$group": {"_id": None, "t": {"$sum": "$tokens"}}}]))
    return int(r[0]["t"]) if r else 0

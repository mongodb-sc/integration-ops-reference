"""Answer-cache policy (cache v2): guards, scope, freshness and confidence routing.

Pure functions, no database access, so they're unit-testable and reusable by any
vertical. The memory store calls them during ``cache_lookup``.

Terms
-----
- **Guards** stop a *wrong* cache hit on look-alike questions. Two questions can be
  95% the same text and still ask for different things: "under $500k" vs "over
  $500k", error 401 vs 403, "with" vs "without", inbound vs outbound. A guard token
  must match exactly, or it's a miss. Built-in guards: anything with a digit (IDs,
  codes, amounts, dates), comparison words, negations. A vertical adds its own
  vocabulary (``extra_guard_words``) or structured fields (``guard_fields``).
- **Scope**: answers are never shared across users, agents, models or personas
  (an answer is only as good as the prompt and model that produced it).
- **Status**: a new answer is a ``candidate``; a person (or an evaluation) can mark
  it ``validated``. A deployment can require validated answers for reuse.
- **Freshness**: an answer older than ``max_age_days``, or produced from a source
  that has since changed, isn't reused as is — it's *revalidated*: the LLM gets the
  old answer as context and confirms or updates it (cheaper and more consistent than
  starting from scratch).
- **Confidence routing**: a strong match is reused; a weaker but plausible match
  (between the revalidate and hit thresholds) is revalidated; anything else misses.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

_STOPWORDS = {
    "a", "an", "the", "is", "are", "am", "do", "does", "did", "i", "you", "me", "my",
    "we", "to", "of", "in", "on", "for", "and", "or", "with", "what", "which", "how",
    "should", "can", "could", "would", "about", "that", "this", "it", "be", "as", "at",
    "by", "from", "so", "if", "then", "please", "tell", "explain", "give", "show",
}
# Words that change what a question asks for even when everything else matches.
COMPARISON_WORDS = {
    "under", "over", "below", "above", "less", "more", "fewer", "least", "most",
    "max", "maximum", "min", "minimum", "cheaper", "cheapest", "higher", "highest",
    "lower", "lowest", "bigger", "biggest", "smaller", "smallest", "larger", "largest",
    "before", "after", "between", "within", "exactly", "first", "last", "latest",
    "oldest", "newest", "today", "yesterday", "tomorrow",
}
NEGATION_WORDS = {"no", "not", "without", "never", "none", "except", "excluding", "nor"}
_NUMBER_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten".split())}


def normalize(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip().lower())
    return t.rstrip(".!?").strip()


def guard_tokens(text: str, extra_words: Iterable[str] = ()) -> frozenset[str]:
    """Tokens that must be identical for two questions to share an answer."""
    extra = {w.lower() for w in extra_words}
    t = re.sub(r"n['’]t\b", " not", normalize(text))
    words = [_NUMBER_WORDS.get(w, w) for w in re.findall(r"[a-z0-9$+._-]+", t)]
    return frozenset(
        w for w in words
        if any(c.isdigit() for c in w) or w in COMPARISON_WORDS or w in NEGATION_WORDS or w in extra
    )


def guards_match(a: str, b: str, extra_words: Iterable[str] = ()) -> bool:
    return guard_tokens(a, extra_words) == guard_tokens(b, extra_words)


def scope_key(user_id: str, agent: str = "", model: str = "", persona: str = "") -> str:
    """Cache scope: user|agent|model|persona-hash."""
    p = hashlib.sha1(persona.encode()).hexdigest()[:8] if persona else "default"
    return f"{user_id}|{agent}|{model}|{p}"


def fields_match(cached: Optional[dict], current: Optional[dict]) -> bool:
    """Structured guard fields (e.g. integration, direction, error_code, run_date) must
    be equal for every key the current question specifies."""
    current = current or {}
    cached = cached or {}
    return all(cached.get(k) == v for k, v in current.items() if v not in (None, ""))


def age_days(created: Optional[datetime], now: Optional[datetime] = None) -> Optional[float]:
    if not isinstance(created, datetime):
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return (now - created).total_seconds() / 86400


@dataclass
class CachePolicy:
    """Knobs for cache v2. Defaults reproduce the original cache behaviour."""
    guards: bool = False
    extra_guard_words: tuple[str, ...] = ()
    reuse_statuses: tuple[str, ...] = ("candidate", "validated")
    max_age_days: Optional[float] = None       # None = no age limit
    revalidate_threshold: Optional[float] = None  # None = no revalidate band
    hit_threshold_semantic: float = 0.84
    horizon_days: Optional[float] = None        # older answers aren't candidates at all

    def horizon(self) -> Optional[float]:
        """Days after which an answer is not even a candidate (filtered in the query)."""
        if self.horizon_days is not None:
            return self.horizon_days
        if self.max_age_days is None:
            return None
        return self.max_age_days * (2 if self.revalidate_threshold is not None else 1)


@dataclass
class CacheDecision:
    action: str = "miss"            # reuse | revalidate | miss
    kind: Optional[str] = None      # exact | semantic
    score: Optional[float] = None
    reason: str = ""
    doc: Optional[dict] = None
    age_days: Optional[float] = None
    status: Optional[str] = None
    checks: dict[str, Any] = field(default_factory=dict)

    def public(self) -> dict:
        """Serializable summary for turn records and the UI (no cached document)."""
        return {"action": self.action, "kind": self.kind,
                "score": None if self.score is None else round(float(self.score), 4),
                "reason": self.reason, "status": self.status,
                "age_days": None if self.age_days is None else round(self.age_days, 2),
                "checks": self.checks}


def decide(kind: str, score: float, doc: dict, question: str, policy: CachePolicy,
           now: Optional[datetime] = None, deps_current: bool = True,
           guard_fields: Optional[dict] = None) -> CacheDecision:
    """Route one candidate match to reuse / revalidate / miss.

    Order: guards (wrong answer → miss) → status (not allowed → miss) → strength
    (strong → candidate for reuse; in the revalidate band → revalidate; else miss)
    → freshness (stale or sources changed → revalidate, or miss if revalidation off).
    """
    d = CacheDecision(kind=kind, score=score, doc=doc, status=doc.get("status") or "candidate",
                      age_days=age_days(doc.get("as_of") or doc.get("validated_at") or doc.get("created_at"), now))
    cached_q = doc.get("text") or doc.get("question") or ""
    if policy.guards and kind != "exact":
        ok = guards_match(question, cached_q, policy.extra_guard_words)
        d.checks["guards"] = ok
        if not ok:
            d.reason = "guards differ (numbers/IDs, comparison or negation words)"
            return d
    if guard_fields is not None:
        ok = fields_match(doc.get("guard_fields"), guard_fields)
        d.checks["guard_fields"] = ok
        if not ok:
            d.reason = "guard fields differ"
            return d
    if d.status not in policy.reuse_statuses:
        d.reason = f"status {d.status} not reusable"
        return d

    threshold = 0.0 if kind == "exact" else policy.hit_threshold_semantic
    if score >= threshold:
        strength = "strong"
    elif policy.revalidate_threshold is not None and score >= policy.revalidate_threshold:
        strength = "plausible"
    else:
        d.reason = f"score {score:.2f} below threshold {threshold:.2f}"
        return d
    d.checks["strength"] = strength

    stale = policy.max_age_days is not None and d.age_days is not None and d.age_days > policy.max_age_days
    d.checks["fresh"] = not stale
    d.checks["sources_current"] = deps_current
    if strength == "strong" and not stale and deps_current:
        d.action, d.reason = "reuse", "strong match, fresh, sources unchanged"
        return d
    if policy.revalidate_threshold is not None:
        d.action = "revalidate"
        d.reason = ("stale (older than %.0f days)" % policy.max_age_days if stale else
                    "sources changed since it was answered" if not deps_current else
                    "plausible but not strong match")
        return d
    d.reason = "stale" if stale else "sources changed" if not deps_current else "weak match"
    return d

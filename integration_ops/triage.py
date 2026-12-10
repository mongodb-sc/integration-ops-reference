"""Overnight triage of integration events — MongoDB as the context layer.

For one day of events (cheapest steps first):

1. **Signature** — computed when the event is written (``ingest.py``): IDs, numbers, dates and
   file names stripped, so the same error on different workers looks the same.
2. **Noise filter** + 3. **Group** — one MongoDB aggregation (``issues_pipeline``): the rules for
   what's never an incident (retries that succeeded, zero-record deltas, "no file" on days the
   schedule doesn't expect one, vendor maintenance windows) are a ``$switch`` evaluated with the
   integration's schedule (``$lookup``), and what's left is ``$group``-ed by (integration,
   signature): 35 cost-center errors in one run are one issue, not 35.
4. **Answer cache** — an earlier analysis of the same issue (guard fields: integration,
   direction, error code, weekday/weekend) is reused if it's validated and fresh, or
   revalidated if it's older than 7 days or its runbook changed.
5. **Context** — hybrid search ($rankFusion: vector + text + recency, then $rerank) over
   past incidents and shared knowledge (taxonomy, runbooks, known issues), plus the
   integration's schedule and 7-day run history.
6. **LLM** — one call per new or stale issue, structured JSON with a confidence.
7. **Store** — every analysis is an incident document (searchable for the next night);
   every call and turn is in the token ledger.
8. **Digest** — the 8 am summary: real issues first, newest and most severe on top.

The answer key in `integration_runs._truth` is never shown to the LLM; ``accuracy()``
compares analyses against it, and ``simulate_review()`` plays the reviewer.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone

from pymongo import ReturnDocument
from pymongo.errors import WriteError
from typing import Optional

from data import BY_TID, CATEGORIES, SEED_KNOWLEDGE

from context_layer.agent import _strip_code_fences
from context_layer.ledger import LedgerCallback
from context_layer.retrieval import ensure_text_index, hybrid_search

logger = logging.getLogger(__name__)

TRIAGE_USER = "overnight-triage"
INCIDENTS = "incidents"
INC_VECTOR, INC_TEXT = "incidents_vector_index", "incidents_text_index"
RELEVANT = 0.40   # minimum $rerank score for a knowledge entry to count as relevant

# ----------------------------------------------------------------------- 1
from ingest import signature  # noqa: E402,F401  (computed at write time; re-exported for tools)


def sig_hash(integration: str, sig: str) -> str:
    return hashlib.sha1(f"{integration}|{sig}".encode()).hexdigest()[:12]


# ----------------------------------------------------------------------- 2
# The noise rules, as MQL expressions over an event with its integration ($_integ) and the
# run day's day of week ($_dow: 1 = Sunday … 7 = Saturday) and day of month ($_dom).
_OFFDAY = {"$or": [{"$and": [{"$eq": ["$_integ.schedule", "weekdays"]}, {"$in": ["$_dow", [1, 7]]}]},
                   {"$and": [{"$eq": ["$_integ.schedule", "monthly"]}, {"$ne": ["$_dom", 1]}]}]}
NOISE_RULES = [
    # (name, category, MQL condition)
    ("retry succeeded", "transient_recovered",
     {"$regexMatch": {"input": "$message", "regex": r"retry( \d+)? succeeded"}}),
    ("zero-record delta", "no_data_expected", {"$eq": ["$code", "FILE-000"]}),
    ("no file on an off-day", "no_data_expected", {"$and": [{"$eq": ["$code", "FILE-404"]}, _OFFDAY]}),
    ("vendor maintenance window", "maintenance_window",
     {"$and": [{"$eq": ["$code", "HTTP-503"]}, {"$regexMatch": {"input": "$message", "regex": "scheduled maintenance"}},
               {"$eq": ["$_dow", 7]}]}),
]
RULE_EXPR = {"$switch": {"branches": [{"case": cond, "then": [name, cat]} for name, cat, cond in NOISE_RULES],
                         "default": None}}


def classify_stages(noise_filter: bool = True) -> list[dict]:
    """Stages that attach the integration and the matching noise rule (``_rule``) to events."""
    return [
        {"$lookup": {"from": "integrations", "localField": "integration", "foreignField": "_id", "as": "_integ"}},
        {"$set": {"_integ": {"$first": "$_integ"},
                  "_dow": {"$dayOfWeek": {"$dateFromString": {"dateString": "$day"}}},
                  "_dom": {"$dayOfMonth": {"$dateFromString": {"dateString": "$day"}}}}},
        {"$set": {"_rule": RULE_EXPR if noise_filter else None}},
    ]


# ------------------------------------------------------------------ config
@dataclass
class TriageConfig:
    label: str = "full pipeline"
    noise_filter: bool = True
    group: bool = True
    context: bool = True          # hybrid search over incidents + knowledge, run history
    cache: bool = True
    reuse_statuses: tuple = ("validated",)   # only reuse answers a person confirmed
    max_age_days: float = 7
    recency_weight: float = 1.0
    workers: int = 6
    sample: Optional[int] = None  # analyse only N issues and extrapolate (cost ladder)

    def public(self) -> dict:
        return asdict(self)


SYSTEM_PROMPT = """You triage overnight failures of an HR system's integrations (payroll, benefits,
banks, vendors) for the integrations support team. Each night thousands of events run; most
warnings are noise. Your job is to separate real issues from noise and say what to do.

Instructions:
1. Decide whether this is a REAL issue that needs a person, or NOISE. Noise means: a transient
   timeout or 429 that recovered on retry, no file / zero records on a day none was expected, or
   a vendor's scheduled maintenance window. A "No file found" on a day the schedule EXPECTS a
   file is a real missing file. A certificate that expires within 60 days is a REAL preventive
   issue (it will fail if nobody renews it), even though tonight's run completed.
2. Pick the category from the taxonomy you're given. If none fits, set category to "other" and
   propose a new taxonomy term in "new_category" (a short lowercase key and a one-sentence
   definition, general enough to reuse). Don't propose a term that already exists.
3. Prefer FRESH knowledge. Past incidents are listed newest first with their age and status:
   - Prefer the most recent VALIDATED fix for the same integration and error, and say when it
     was last confirmed ("last_confirmed": its date).
   - If the only matching fix is older than 30 days, say it may be outdated.
   - If past incidents disagree, trust the newest one; mention the change.
   - The current runbooks and known issues are the newest versions; prefer them over old
     incident notes.
4. Use only the evidence given (log lines, schedule, run history, past incidents, knowledge).
   Say what the logs don't confirm. Don't invent hosts, people, numbers or commands.
5. Severity: high = payroll/banking/tax money or many workers affected; medium = one vendor feed
   blocked; low = warning or preventive.
6. Return ONLY a JSON object with keys:
   real_issue (bool), category (string), severity ("high"|"medium"|"low"|"none"),
   summary (one sentence), likely_cause, fix (short steps), confidence (0 to 1),
   evidence (list of short strings), last_confirmed (date or null),
   new_category (null or {"key": ..., "definition": ...})."""


class Triage:
    def __init__(self, agent):
        self.agent = agent
        self.db = agent.memory.db
        self.inc = self.db[INCIDENTS]
        self.model = agent.model_name

    # ---------------------------------------------------------------- setup
    def setup(self) -> list[dict]:
        if INCIDENTS not in self.db.list_collection_names():
            self.db.create_collection(INCIDENTS, validator=INCIDENT_SCHEMA, validationLevel="strict",
                                      validationAction="error")
        else:
            self.db.command("collMod", INCIDENTS, validator=INCIDENT_SCHEMA, validationLevel="strict",
                            validationAction="error")
        self.inc.create_index([("day", 1), ("integration", 1)])
        self.inc.create_index([("run_id", 1)])
        st = [self.agent.memory._ensure_autoembed_index(
            self.inc, INC_VECTOR, ["integration", "status", "real_issue", "code"])]
        st.append(ensure_text_index(self.inc, INC_TEXT, "text",
                                    {"integration": "token", "status": "token", "real_issue": "boolean",
                                     "code": "token"}))
        return st

    def seed_knowledge(self) -> int:
        kn = self.agent.knowledge
        for kind, key, title, text in SEED_KNOWLEDGE:
            kn.upsert(kind, key, text, title=title, metadata={"seed": "integration_ops"})
        return kn.count()

    def taxonomy(self) -> dict:
        terms = {d["key"].replace(" ", "_"): d["text"] for d in self.agent.knowledge.list("term")
                 if d.get("status") in ("seeded", "approved")}
        return terms or dict(CATEGORIES)

    def days(self) -> list[str]:
        """The overnight batches (today's live events, if any, aren't a night)."""
        return sorted(self.db.integration_runs.distinct("day", {"live": {"$ne": True}}))

    # ------------------------------------------------------------- 1-3 issues
    def issues_pipeline(self, day: str, cfg: TriageConfig) -> list[dict]:
        """One aggregation: the night's counts, the rule-filtered events, and the issues
        (everything else grouped by integration + signature — or one per event, ``group=False``)."""
        key = {"integration": "$integration", "signature": "$signature"} if cfg.group else "$_id"
        return [
            {"$match": {"day": day, "live": {"$ne": True}}},
            {"$facet": {
                "total": [{"$count": "n"}],
                "noise": [{"$match": {"status": {"$ne": "Completed"}}}, *classify_stages(cfg.noise_filter),
                          {"$match": {"_rule": {"$ne": None}}}, {"$project": {"_rule": 1, "_truth": 1}}],
                "issues": [
                    {"$match": {"status": {"$ne": "Completed"}}}, *classify_stages(cfg.noise_filter),
                    {"$match": {"_rule": None}}, {"$sort": {"ts": 1}},
                    {"$group": {"_id": key, "integration": {"$first": "$integration"},
                                "direction": {"$first": "$direction"}, "code": {"$first": "$code"},
                                "status": {"$first": "$status"}, "signature": {"$first": "$signature"},
                                "count": {"$sum": 1}, "samples": {"$firstN": {"n": 3, "input": "$message"}},
                                "first_ts": {"$min": "$ts"}, "last_ts": {"$max": "$ts"},
                                "truth": {"$push": "$_truth"}, "integration_doc": {"$first": "$_integ"}}},
                    {"$sort": {"integration": 1, "signature": 1}}],
            }}]

    def issues_for_day(self, day: str, cfg: TriageConfig) -> tuple[list[dict], list[dict], dict]:
        """(issues needing a decision, rule-filtered events, counts) — from ``issues_pipeline``."""
        out = next(self.db.integration_runs.aggregate(self.issues_pipeline(day, cfg)))
        d = datetime.strptime(day, "%Y-%m-%d")
        noise = [{**e, "_rule": tuple(e["_rule"])} for e in out["noise"]]
        issues = []
        for g in out["issues"]:
            truth = Counter(g.pop("truth"))
            g.pop("_id")
            g.update(key=sig_hash(g["integration"], g["signature"]) if cfg.group else uuid.uuid4().hex[:12],
                     day=day, truth_counts=dict(truth), truth=truth.most_common(1)[0][0],
                     day_type="weekend" if d.weekday() >= 5 else "weekday")
            issues.append(g)
        n_bad = len(noise) + sum(g["count"] for g in issues)
        counts = {"events": (out["total"] or [{"n": 0}])[0]["n"], "non_success": n_bad,
                  "noise_filtered": len(noise), "issues": len(issues)}
        return issues, noise, counts

    # ------------------------------------------------------------- 5 context
    def run_history(self, integration: str, day: str) -> str:
        d = datetime.strptime(day, "%Y-%m-%d")
        since = (d - timedelta(days=7)).strftime("%Y-%m-%d")
        rows = list(self.db.integration_runs.aggregate([
            {"$match": {"integration": integration, "day": {"$gte": since, "$lte": day}}},
            {"$group": {"_id": {"day": "$day", "code": "$code"}, "n": {"$sum": 1}}},
            {"$sort": {"_id.day": -1}}]))
        by_day = defaultdict(list)
        for r in rows:
            by_day[r["_id"]["day"]].append(f"{r['_id']['code']}×{r['n']}")
        return "; ".join(f"{k}: {', '.join(v)}" for k, v in sorted(by_day.items(), reverse=True))

    def past_incidents(self, issue: dict, cfg: TriageConfig, limit: int = 4) -> list[dict]:
        q = f"{issue['integration']} {issue['code']} {issue['signature']}"
        docs, _ = hybrid_search(
            self.inc, q, vector_index=INC_VECTOR, text_index=INC_TEXT, path="text",
            filters=None, limit=limit, weights={"vector": 1.0, "text": 1.0, "recent": cfg.recency_weight},
            recency_field="analyzed_for", rerank=True,
            post_filter={"day": {"$lt": issue["day"]}, "status": {"$in": ["validated", "candidate"]}})
        return docs

    def context_block(self, issue: dict, cfg: TriageConfig) -> tuple[str, list]:
        integ = issue["integration_doc"]
        d = datetime.strptime(issue["day"], "%Y-%m-%d")
        lines = [f"Integration: {integ['_id']} — {integ['name']} ({integ['type']}, {integ['direction']}); "
                 f"schedule: {integ['schedule']}; owner: {integ['owner']}",
                 f"Run day: {issue['day']} ({d.strftime('%A')}, a {issue['day_type']})"]
        deps = []
        if cfg.context:
            lines.append("Run history, last 7 days (code×count): " + (self.run_history(issue["integration"],
                                                                                    issue["day"]) or "none"))
            past = self.past_incidents(issue, cfg)
            if past:
                lines.append("Past incidents (newest first):")
                for p in sorted(past, key=lambda x: x.get("day", ""), reverse=True):
                    age = (d - datetime.strptime(p["day"], "%Y-%m-%d")).days
                    a = p.get("analysis") or {}
                    lines.append(f"- {p['day']} ({age} days ago, {p['status']}) {p['integration']} {p['code']}: "
                                 f"{'REAL' if a.get('real_issue') else 'noise'} / {a.get('category')} — "
                                 f"cause: {a.get('likely_cause')} — fix: {a.get('fix')}")
            # The reranker's score decides relevance: only knowledge scoring >= RELEVANT goes into
            # the prompt and becomes a dependency (a newer version of it revalidates this
            # analysis); unrelated runbooks don't.
            for k in self.agent.knowledge.search(f"{issue['code']} {issue['signature']}",
                                                 kinds=["runbook", "known_issue", "guideline"], limit=3):
                score = (k.get("_retrieval") or {}).get("rerank_score")
                if score is not None and score < RELEVANT:
                    continue
                deps.append(k["_id"])
                lines.append(f"Knowledge ({k['kind']}, v{k['version']}, updated "
                             f"{k['updated_at'].date().isoformat()}): {k['title']}: {k['text']}")
        return "\n".join(lines), deps

    # ----------------------------------------------------------- 4 + 6 analyse
    def _question(self, issue: dict) -> str:
        return f"{issue['integration']} {issue['direction']} {issue['code']}: {issue['signature']}"

    def _guards(self, issue: dict) -> dict:
        g = {"integration": issue["integration"], "direction": issue["direction"], "code": issue["code"]}
        if issue["code"].startswith("FILE"):
            # "No file" means different things on a weekday and a weekend: never share answers.
            g["day_type"] = issue["day_type"]
        return g

    def analyse(self, issue: dict, cfg: TriageConfig, run_id: str) -> dict:
        t0 = time.time()
        mem, kn = self.agent.memory, self.agent.knowledge
        scope = f"triage|{self.model}"
        question, guards = self._question(issue), self._guards(issue)
        decision = None
        if cfg.cache:
            # The triage's own policy (validated only, 7 days) — the agent's config, used by
            # the chat, isn't touched.
            policy = mem.cache_policy()
            policy.reuse_statuses, policy.max_age_days = tuple(cfg.reuse_statuses), cfg.max_age_days
            policy.revalidate_threshold = 0.80
            policy.hit_threshold_semantic = 0.84   # analyses: stricter than the chat (same issue, not "similar")
            decision = mem.cache_decide(TRIAGE_USER, question, scope=scope, guard_fields=guards,
                                        deps_current=lambda doc: kn.all_current(doc.get("deps")),
                                        policy=policy)
        turn_id = uuid.uuid4().hex
        cb = LedgerCallback(self.agent.ledger, default_model=self.model)
        cb.start_turn(turn_id, TRIAGE_USER)
        if decision is not None and decision.action == "reuse":
            analysis = json.loads(decision.doc["response"])
            action, tokens, cost = "reuse", 0, 0.0
            baseline = (decision.doc.get("orig_tokens", 0), decision.doc.get("orig_cost_usd", 0.0))
            deps = decision.doc.get("deps") or []
        else:
            ctx, deps = self.context_block(issue, cfg)
            tax = self.taxonomy()
            user = ("Taxonomy (category: definition):\n" + "\n".join(f"- {k}: {v}" for k, v in tax.items())
                    + f"\n\nContext:\n{ctx}\n\nIssue: {issue['count']} event(s), status {issue['status']}, "
                      f"code {issue['code']}, first {issue['first_ts']:%H:%M} UTC, last {issue['last_ts']:%H:%M} UTC."
                    + "\nLog lines:\n" + "\n".join(f"- {s}" for s in issue["samples"]))
            if decision is not None and decision.action == "revalidate":
                user += ("\n\nAn earlier analysis of this issue is below"
                         + (f" ({decision.age_days:.0f} days old" if decision.age_days is not None else " (")
                         + f", {decision.reason}). Confirm or update it with the newer context:\n"
                         + decision.doc["response"])
            cb.label = "revalidate" if (decision is not None and decision.action == "revalidate") else "triage"
            try:
                res = self.agent._llm.invoke([("system", SYSTEM_PROMPT), ("human", user)],
                                             config={"callbacks": [cb]})
                analysis = json.loads(_strip_code_fences(getattr(res, "content", "") or ""))
            except Exception as e:  # noqa: BLE001 - one bad issue mustn't stop the night
                logger.warning("analysis of %s %s failed, flagged for manual review: %s",
                               issue["integration"], issue["code"], e)
                analysis = {"real_issue": True, "category": "other", "severity": "medium",
                            "summary": f"Couldn't analyse automatically: {str(e)[:120]}",
                            "likely_cause": "", "fix": "Review manually.", "confidence": 0.0}
            tokens = sum(c["total"] for c in cb.calls)
            cost = sum(c["cost_usd"] for c in cb.calls)
            baseline = (tokens, cost)
            action = decision.action if decision is not None else "no cache"
            if cfg.cache and analysis.get("confidence", 0) > 0:
                mem.cache_store(TRIAGE_USER, question, json.dumps(analysis), scope=scope, model=self.model,
                                guard_fields=guards, deps=deps or None, orig_tokens=tokens, orig_cost_usd=cost,
                                status="candidate")
            nc = analysis.get("new_category")
            if isinstance(nc, dict) and nc.get("key") and nc.get("definition"):
                kn.propose("term", nc["key"], nc["definition"], title=nc["key"].replace("_", " ").title(),
                           metadata={"from_issue": question[:200], "day": issue["day"]})
        truth = BY_TID.get(issue["truth"])
        reused_from = None
        if action == "reuse":   # the night the reused analysis was first made for
            src = self.inc.find_one({"integration": issue["integration"], "signature": issue["signature"],
                                     "day": {"$lt": issue["day"]}, "config": {"$in": [cfg.label, "full pipeline"]}},
                                    {"day": 1}, sort=[("day", -1)])
            reused_from = (src or {}).get("day")
        doc = {
            "run_id": run_id, "day": issue["day"], "analyzed_for": datetime.strptime(issue["day"], "%Y-%m-%d"),
            "integration": issue["integration"], "direction": issue["direction"], "code": issue["code"],
            "signature": issue["signature"], "count": issue["count"], "samples": issue["samples"],
            "first_ts": issue.get("first_ts"), "last_ts": issue.get("last_ts"),
            "day_type": issue["day_type"], "analysis": analysis, "real_issue": bool(analysis.get("real_issue")),
            "status": "candidate" if action != "reuse" else (decision.status or "candidate"),
            "cache": {"action": action, "reason": getattr(decision, "reason", ""),
                      "age_days": getattr(decision, "age_days", None)},
            "tokens": tokens, "cost_usd": round(cost, 8), "model": self.model, "config": cfg.label,
            "llm_calls": len(cb.calls), "reused_from": reused_from,
            "knowledge_used": list(deps or []),   # the runbooks / guidelines this analysis relied on
            # What this analysis would have cost without the cache (= what reuse saved).
            "baseline_tokens": int(baseline[0] or 0), "baseline_cost_usd": round(float(baseline[1] or 0), 8),
            "_truth": issue["truth"], "truth_counts": issue.get("truth_counts"),
            "correct": _is_correct(analysis, truth),
            # Event-level grading (every event in the issue against its own label):
            **_event_grades(analysis, issue.get("truth_counts") or {issue["truth"]: issue["count"]}),
            "text": f"{issue['integration']} {issue['code']} {issue['signature']}. "
                    f"{analysis.get('summary', '')} Cause: {analysis.get('likely_cause', '')} "
                    f"Fix: {analysis.get('fix', '')}",
            "created_at": datetime.now(timezone.utc),
        }
        self.agent.ledger.record_turn({
            "_id": turn_id, "user_id": TRIAGE_USER, "question": question, "answer": json.dumps(analysis)[:2000],
            "model": self.model, "cache": {"action": action}, "llm_calls": len(cb.calls),
            "calls": [{k: c[k] for k in ("label", "model", "input", "output", "cached_input", "total",
                                         "cost_usd")} for c in cb.calls],
            "tokens": tokens, "cost_usd": round(cost, 8), "baseline_tokens": baseline[0],
            "baseline_cost_usd": round(baseline[1], 8), "data_day": issue["day"], "triage_run": run_id,
            "config": cfg.label, "seconds": round(time.time() - t0, 2)})
        return doc

    # ------------------------------------------------------------- run a night
    def run_day(self, day: str, cfg: TriageConfig, store: bool = True, progress=None) -> dict:
        t0 = time.time()
        run_id = uuid.uuid4().hex[:10]
        issues, noise, counts = self.issues_for_day(day, cfg)
        sample = issues
        if cfg.sample and len(issues) > cfg.sample:
            import random
            sample = random.Random(day).sample(issues, cfg.sample)
        done = []
        with ThreadPoolExecutor(max_workers=cfg.workers) as pool:
            for i, doc in enumerate(pool.map(lambda x: self.analyse(x, cfg, run_id), sample)):
                done.append(doc)
                if progress:
                    progress(i + 1, len(sample))
        if store and not cfg.sample:
            # Update in place (stable _id): re-running a night doesn't churn the search indexes,
            # so the night's incidents stay searchable while they're rewritten. Each incident
            # carries a revision (`rev`) that goes up only when its analysis changes, and the
            # night (`nights.rev`) goes up when an issue appears, disappears or changes verdict
            # or category — what cached chat answers check (one indexed query, see ops_deps_current).
            keep, night_changed = [], False
            for d in done:
                f = {"day": day, "config": cfg.label, "integration": d["integration"], "signature": d["signature"]}
                old = self.inc.find_one(f, {"analysis": 1, "rev": 1})
                d["rev"] = 1 if old is None else old.get("rev", 1) + (old.get("analysis") != d["analysis"])
                night_changed |= old is None or _verdict(old.get("analysis")) != _verdict(d["analysis"])
                keep.append(self._store_incident(f, d))
            removed = self.inc.delete_many({"day": day, "config": cfg.label, "_id": {"$nin": keep}}).deleted_count
            if night_changed or removed:
                self.bump_night(day)
        scale = len(issues) / len(sample) if sample else 0
        noise_correct = sum(1 for e in noise if e["_rule"] and _noise_ok(e["_rule"][1], e.get("_truth")))
        noise_real = sum(1 for e in noise if BY_TID.get(e.get("_truth")) is not None and BY_TID[e["_truth"]].real)
        # Event-level accuracy over EVERY warning/error of the night (same unit for every
        # configuration): rule-filtered events + every event inside an analysed issue. With a
        # sample, the analysed part is extrapolated from the sample.
        ev_n = sum(d["events_total"] for d in done)
        frac = lambda k: (sum(d[k] for d in done) / ev_n) if ev_n else 0.0
        rest = counts["non_success"] - len(noise)
        acc_events = ((noise_correct + frac("events_correct") * rest) / counts["non_success"]
                      if counts["non_success"] else None)
        missed = noise_real + round(frac("events_missed") * rest)
        false_alarms = round(frac("events_false_alarm") * rest)
        res = {
            "run_id": run_id, "day": day, "config": cfg.public(), "label": cfg.label, **counts,
            "analysed": len(sample), "llm_calls": sum(1 for d in done if d["cache"]["action"] != "reuse"),
            "reused": sum(1 for d in done if d["cache"]["action"] == "reuse"),
            "revalidated": sum(1 for d in done if d["cache"]["action"] == "revalidate"),
            "tokens": sum(d["tokens"] for d in done), "cost_usd": round(sum(d["cost_usd"] for d in done), 6),
            "cost_per_day_usd": round(sum(d["cost_usd"] for d in done) * scale, 6),
            "accuracy_issues": round(sum(d["correct"] for d in done) / len(done), 4) if done else None,
            "noise_rule_accuracy": round(noise_correct / len(noise), 4) if noise else None,
            "accuracy_events": round(acc_events, 4) if acc_events is not None else None,
            "real_events": noise_real + round(frac("events_real") * rest), "missed_events": missed,
            "false_alarm_events": false_alarms,
            # Issue level, split: analysed by the LLM tonight vs reused (a reused analysis was
            # validated by a reviewer — the fair measure of the model is the first group).
            "issues_llm": sum(1 for d in done if d["cache"]["action"] != "reuse"),
            "issues_llm_correct": sum(1 for d in done if d["cache"]["action"] != "reuse" and d["correct"]),
            "issues_reused_correct": sum(1 for d in done if d["cache"]["action"] == "reuse" and d["correct"]),
            "real_issues": sum(1 for d in done if BY_TID.get(d["_truth"]) and BY_TID[d["_truth"]].real),
            "real_issues_caught": sum(1 for d in done if BY_TID.get(d["_truth"]) and BY_TID[d["_truth"]].real
                                      and d["real_issue"]),
            "false_alarm_issues": sum(1 for d in done if BY_TID.get(d["_truth"]) and not BY_TID[d["_truth"]].real
                                      and d["real_issue"]),
            "real_found": sum(1 for d in done if d["real_issue"]),
            "seconds": round(time.time() - t0, 1), "created_at": datetime.now(timezone.utc),
        }
        if not cfg.sample:
            res["review_load"] = res["real_found"]   # what a person still reads in the morning
        self.db.triage_runs.insert_one(dict(res))
        return res

    def _store_incident(self, f: dict, d: dict):
        """Upsert one incident. The collection's $jsonSchema validator rejects an LLM output that
        doesn't have the expected shape; it's then stored as "needs manual review"."""
        try:
            r = self.inc.find_one_and_replace(f, d, upsert=True, return_document=ReturnDocument.AFTER)
        except WriteError as e:
            if e.code != 121:   # 121 = DocumentValidationFailure
                raise
            logger.warning("%s %s: LLM output rejected by the incidents schema, stored for review",
                           d["integration"], d["code"])
            d["analysis"] = {**INVALID_ANALYSIS, "invalid_output": json.dumps(d["analysis"], default=str)[:2000]}
            d["real_issue"], d["correct"] = True, _is_correct(d["analysis"], BY_TID.get(d.get("_truth")))
            d.update(_event_grades(d["analysis"], d.get("truth_counts") or {d.get("_truth"): d["count"]}))
            r = self.inc.find_one_and_replace(f, d, upsert=True, return_document=ReturnDocument.AFTER)
        return r["_id"]

    def bump_night(self, day: str) -> None:
        self.db.nights.update_one({"_id": day}, {"$inc": {"rev": 1}}, upsert=True)

    # -------------------------------------------------------------- reviewer
    def simulate_review(self, day: str, label: str = "full pipeline") -> dict:
        """Plays the morning reviewer for ``day`` using the answer key: correct analyses are
        validated; wrong ones are corrected (and the correction is validated). Demo only —
        in production a person does this in the review queue."""
        mem, scope = self.agent.memory, f"triage|{self.model}"
        v = c = 0
        for inc in self.inc.find({"day": day, "config": label, "status": "candidate"}):
            q = f"{inc['integration']} {inc['direction']} {inc['code']}: {inc['signature']}"
            if inc.get("correct"):
                mem.cache_validate(TRIAGE_USER, q, scope=scope, by="reviewer (simulated)")
                self.inc.update_one({"_id": inc["_id"]}, {"$set": {"status": "validated"}})
                v += 1
                continue
            t = BY_TID[inc["_truth"]]
            fixed = {**inc["analysis"], "real_issue": t.real, "category": t.category,
                     "likely_cause": t.cause, "fix": t.fix, "confidence": 1.0,
                     "summary": f"(Corrected by reviewer) {t.cause}"}
            mem.cache_set_status(TRIAGE_USER, q, "rejected", scope=scope, by="reviewer (simulated)")
            mem.cache_store(TRIAGE_USER, q, json.dumps(fixed), scope=scope, model=self.model,
                            guard_fields=self._guards(inc),
                            orig_tokens=inc["tokens"], orig_cost_usd=inc["cost_usd"], status="validated")
            mem.cache_validate(TRIAGE_USER, q, scope=scope, by="reviewer (simulated)")
            # `correct` keeps the assistant's own result (for accuracy); the corrected analysis
            # is what the next nights reuse.
            self.inc.update_one({"_id": inc["_id"]}, {"$set": {
                "status": "validated", "analysis": fixed, "real_issue": t.real, "corrected": True,
                "corrected_by": "reviewer (simulated)", "original_analysis": inc["analysis"]}, "$inc": {"rev": 1}})
            if _verdict(fixed) != _verdict(inc["analysis"]):
                self.bump_night(day)
            c += 1
        return {"validated": v, "corrected": c}

    def _cache_replace(self, inc: dict, analysis: dict) -> None:
        mem, scope = self.agent.memory, f"triage|{self.model}"
        q = f"{inc['integration']} {inc['direction']} {inc['code']}: {inc['signature']}"
        mem.cache_set_status(TRIAGE_USER, q, "rejected", scope=scope, by="reviewer")
        mem.cache_store(TRIAGE_USER, q, json.dumps(analysis), scope=scope, model=self.model,
                        guard_fields=self._guards(inc), orig_tokens=inc["tokens"], orig_cost_usd=inc["cost_usd"],
                        status="validated")
        mem.cache_validate(TRIAGE_USER, q, scope=scope, by="reviewer")

    def correct_incident(self, inc_id, real_issue: bool, note: str, by: str = "reviewer") -> dict:
        """A reviewer overrides the verdict of one analysis (e.g. "the vendor confirmed no file
        was due — holiday"). The correction is validated, so the cache reuses it from now on,
        and chat answers built on the old analysis are revalidated."""
        inc = self.inc.find_one({"_id": inc_id})
        a = dict(inc["analysis"])
        a.update(real_issue=real_issue, severity=a.get("severity") if real_issue else "none",
                 category=a.get("category") if real_issue else "no_data_expected" if inc["code"].startswith("FILE")
                 else a.get("category"),
                 summary=f"(Corrected by {by}) {note}", likely_cause=note,
                 fix=a.get("fix") if real_issue else "No action needed.", confidence=1.0)
        upd = {"analysis": a, "real_issue": real_issue, "status": "validated", "corrected": True,
               "corrected_by": by, "corrected_at": datetime.now(timezone.utc)}
        if "original_analysis" not in inc:
            upd["original_analysis"] = inc["analysis"]
        self.inc.update_one({"_id": inc_id}, {"$set": upd, "$inc": {"rev": 1}})
        if _verdict(a) != _verdict(inc["analysis"]):
            self.bump_night(inc["day"])
        self._cache_replace(inc, a)
        return a

    def undo_correction(self, inc_id) -> bool:
        inc = self.inc.find_one({"_id": inc_id})
        orig = (inc or {}).get("original_analysis")
        if not orig:
            return False
        self.inc.update_one({"_id": inc_id}, {"$set": {"analysis": orig, "real_issue": bool(orig.get("real_issue"))},
                                              "$unset": {"original_analysis": "", "corrected": "",
                                                         "corrected_by": "", "corrected_at": ""},
                                              "$inc": {"rev": 1}})
        if _verdict(orig) != _verdict(inc["analysis"]):
            self.bump_night(inc["day"])
        self._cache_replace(inc, orig)
        return True

    # ---------------------------------------------------------------- digest
    def digest(self, day: str, label: str = "full pipeline") -> dict:
        incs = list(self.inc.find({"day": day, "config": label}))
        prev = (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
        seen = {(i["integration"], i["signature"]) for i in self.inc.find({"day": prev}, {"integration": 1,
                                                                                          "signature": 1})}
        sev = {"high": 0, "medium": 1, "low": 2, "none": 3}
        real = sorted([i for i in incs if i["real_issue"]],
                      key=lambda i: (sev.get(i["analysis"].get("severity"), 3), -i["count"]))
        for r in real:
            r["new_since_yesterday"] = (r["integration"], r["signature"]) not in seen
        _, noise, counts = self.issues_for_day(day, TriageConfig())
        noise_by = Counter(e["_rule"][1] for e in noise)                    # events
        llm_noise = sorted([i for i in incs if not i["real_issue"]], key=lambda i: -i["count"])
        noise_rows = {}
        for cat, n in noise_by.items():
            noise_rows.setdefault(cat, {"category": cat, "rule_events": 0, "llm_issues": 0, "llm_events": 0})
            noise_rows[cat]["rule_events"] = n
        for i in llm_noise:
            cat = i["analysis"].get("category", "other")
            r = noise_rows.setdefault(cat, {"category": cat, "rule_events": 0, "llm_issues": 0, "llm_events": 0})
            r["llm_issues"] += 1
            r["llm_events"] += i["count"]
        totals = {"llm_calls": sum(i.get("llm_calls", 0) for i in incs),
                  "tokens": sum(i.get("tokens", 0) for i in incs),
                  "cost_usd": sum(i.get("cost_usd", 0) for i in incs),
                  "reused": sum(1 for i in incs if i["cache"]["action"] == "reuse"),
                  "saved_tokens": sum(i.get("baseline_tokens", 0) - i.get("tokens", 0) for i in incs
                                      if i["cache"]["action"] == "reuse"),
                  "saved_cost_usd": sum(i.get("baseline_cost_usd", 0) - i.get("cost_usd", 0) for i in incs
                                        if i["cache"]["action"] == "reuse")}
        return {"day": day, "counts": counts, "real": real, "totals": totals,
                "noise_rows": sorted(noise_rows.values(), key=lambda r: -(r["rule_events"] + r["llm_events"])),
                "llm_noise": llm_noise, "llm_noise_issues": len(llm_noise),
                "llm_noise_events": sum(i["count"] for i in llm_noise)}


def _verdict(a: Optional[dict]) -> tuple:
    a = a or {}
    return bool(a.get("real_issue")), a.get("category")


# What every stored analysis must look like (enforced by MongoDB, see Triage.setup).
INCIDENT_SCHEMA = {"$jsonSchema": {
    "bsonType": "object",
    "required": ["day", "integration", "code", "signature", "analysis", "real_issue", "status", "config"],
    "properties": {
        "real_issue": {"bsonType": "bool"},
        "status": {"enum": ["candidate", "validated"]},
        "rev": {"bsonType": ["int", "long"], "minimum": 0},
        "analysis": {
            "bsonType": "object",
            "required": ["real_issue", "category", "severity", "summary", "confidence"],
            "properties": {
                "real_issue": {"bsonType": "bool"},
                "category": {"bsonType": "string", "minLength": 1},
                "severity": {"enum": ["high", "medium", "low", "none"]},
                "summary": {"bsonType": "string"},
                "confidence": {"bsonType": ["double", "int", "long", "decimal"], "minimum": 0, "maximum": 1},
            }},
    }}}
INVALID_ANALYSIS = {"real_issue": True, "category": "other", "severity": "medium",
                    "summary": "The LLM's analysis didn't have the expected shape — needs review.",
                    "likely_cause": "", "fix": "Review manually.", "confidence": 0.0}


def _is_correct(analysis: dict, truth) -> bool:
    if truth is None:
        return False
    if bool(analysis.get("real_issue")) != truth.real:
        return False
    return (analysis.get("category") == truth.category) if truth.real else True


def _event_grades(analysis: dict, truth_counts: dict) -> dict:
    """Grade every event of an issue against its own answer-key label."""
    total = correct = real = missed = false_alarm = 0
    for tid, n in truth_counts.items():
        t = BY_TID.get(tid)
        total += n
        if t is None:
            continue
        correct += n if _is_correct(analysis, t) else 0
        if t.real:
            real += n
            missed += 0 if analysis.get("real_issue") else n
        elif analysis.get("real_issue"):
            false_alarm += n
    return {"events_total": total, "events_correct": correct, "events_real": real,
            "events_missed": missed, "events_false_alarm": false_alarm}


def _noise_ok(category: str, truth_tid: Optional[str]) -> bool:
    t = BY_TID.get(truth_tid)
    return t is not None and not t.real


def nightly_runs(db, label: str = "full pipeline") -> list[dict]:
    """The FIRST full run of each night — what the nightly job actually produced (later demo
    re-runs reuse the cache and would hide the model's own accuracy)."""
    return list(db.triage_runs.aggregate([
        {"$match": {"label": label}}, {"$sort": {"created_at": 1}},
        {"$group": {"_id": "$day", "run": {"$first": "$$ROOT"}}}, {"$replaceWith": "$run"},
        {"$sort": {"day": 1}}]))


def accuracy_report(db, label: str = "full pipeline", days: Optional[list] = None) -> list[dict]:
    q = {"config": label, **({"day": {"$in": days}} if days else {})}
    return list(db.incidents.aggregate([
        {"$match": q},
        {"$set": {"_reused": {"$eq": ["$cache.action", "reuse"]}}},
        {"$group": {"_id": "$day", "issues": {"$sum": 1}, "correct": {"$sum": {"$cond": ["$correct", 1, 0]}},
                    "reused": {"$sum": {"$cond": ["$_reused", 1, 0]}},
                    "reused_correct": {"$sum": {"$cond": [{"$and": ["$_reused", "$correct"]}, 1, 0]}},
                    "events": {"$sum": "$events_total"}, "events_correct": {"$sum": "$events_correct"},
                    "missed_events": {"$sum": "$events_missed"},
                    "false_alarm_events": {"$sum": "$events_false_alarm"},
                    "cost": {"$sum": "$cost_usd"}}},
        {"$sort": {"_id": 1}}]))


# ------------------------------------------------------------- ask the assistant
def ops_layers(t: Triage, question: str, day: str, past_limit: int = 4) -> list:
    """Operational context for a chat question:

    - **Tonight, every issue** — a plain query, not a similarity search: "what failed overnight"
      must see all of them, each with an explicit verdict (NEEDS ACTION / NO ACTION).
    - **Related earlier incidents** — hybrid search (vector + text + recency, reranked) over
      earlier nights, for "have we seen this before / what fixed it".
    Every item records the incident id + revision, so a cached answer built on it is
    revalidated if the analysis changes."""
    from context_layer.context import Layer
    d0 = datetime.strptime(day, "%Y-%m-%d")
    sched = {i["_id"]: i["schedule"] for i in t.db.integrations.find({}, {"schedule": 1})}
    sev = {"high": 0, "medium": 1, "low": 2, "none": 3}

    def item(d: dict, when: str) -> dict:
        a = d.get("analysis") or {}
        dd = datetime.strptime(d["day"], "%Y-%m-%d")
        verdict = (f"NEEDS ACTION (real issue: {a.get('category')}, severity {a.get('severity')})"
                   if a.get("real_issue") else f"NO ACTION (noise: {a.get('category')})")
        tail = f" Cause: {a.get('likely_cause')} Fix: {a.get('fix')}" if a.get("real_issue") else ""
        return {"text": f"[{d['day']} ({dd:%A}), {when}, {d['status']}] {d['integration']} "
                        f"({sched.get(d['integration'], '?')} feed) {d['code']} ×{d['count']}: {verdict} — "
                        f"{a.get('summary')}{tail}",
                "raw": f"{d['integration']} {d['code']} — {verdict.split(' (')[0]} — {a.get('summary')}",
                "label": f"overnight analysis · {d['day']} · {d['status']}",
                "meta": {"source": "operational", "retrieval": d.get("_retrieval"),
                         "dep": {"incident": d["_id"], "rev": incident_rev(d)}}}

    tonight = sorted(t.inc.find({"day": day, "config": "full pipeline"}),
                     key=lambda i: (not i["real_issue"], sev.get((i.get("analysis") or {}).get("severity"), 3),
                                    -i["count"]))
    dg = t.digest(day)
    c = dg["counts"]
    head = (f"Night of {day} ({d0:%A}, a {'weekend' if d0.weekday() >= 5 else 'weekday'}): {c['events']:,} events, "
            f"{c['non_success']} warnings/errors, {c['noise_filtered']} filtered as noise by rules, "
            f"{c['issues']} issues analysed: {len(dg['real'])} need action, {c['issues'] - len(dg['real'])} no action.")
    items = [{"text": head, "raw": head, "label": f"digest · {day}",
              "meta": {"source": "operational", "dep": {"night": day, "rev": night_rev(t, day)}}}]
    items += [item(d, "last night") for d in tonight]

    past, _ = hybrid_search(
        t.inc, question, vector_index=INC_VECTOR, text_index=INC_TEXT, path="text", limit=past_limit,
        weights={"vector": 1.0, "text": 1.0, "recent": 1.0}, recency_field="analyzed_for", rerank=True,
        post_filter={"day": {"$lt": day}, "config": "full pipeline"})
    earlier = [item(d, f"{(d0 - datetime.strptime(d['day'], '%Y-%m-%d')).days} days earlier")
               for d in sorted(past, key=lambda x: x["day"], reverse=True)]
    return [Layer("operational", "Last night — every issue, with its verdict:", items),
            Layer("history", "Related earlier incidents (hybrid search, newest first):", earlier)]


# ------------------------------------------- chat answers track incident changes
def incident_rev(doc: dict) -> int:
    """An incident's revision: goes up when it's re-analysed differently or a reviewer
    corrects it (a counter on the document, ``$inc``-ed by every change)."""
    return int(doc.get("rev") or 0)


def night_rev(t: "Triage", day: str) -> int:
    """A night's revision (``nights.rev``): goes up when an issue appears or disappears or its
    verdict or category changes — what a "what failed overnight" answer depends on."""
    return int((t.db.nights.find_one({"_id": day}, {"rev": 1}) or {}).get("rev") or 0)


def ops_deps_current(t: "Triage"):
    """deps_current for the chat: a cached answer is current only if every incident it used and
    every night it summarized still has the revision it had — two indexed $in queries."""
    def check(doc: dict) -> bool:
        deps = [d for d in doc.get("deps") or [] if isinstance(d, dict)]
        incs = {d["incident"]: d.get("rev") for d in deps if "incident" in d}
        nights = {d["night"]: d.get("rev") for d in deps if "night" in d}
        if incs:
            now = {x["_id"]: x.get("rev", 0) for x in t.inc.find({"_id": {"$in": list(incs)}}, {"rev": 1})}
            if any(now.get(k) != v for k, v in incs.items()):
                return False
        if nights:
            now = {x["_id"]: x.get("rev", 0) for x in t.db.nights.find({"_id": {"$in": list(nights)}}, {"rev": 1})}
            if any(now.get(k, 0) != v for k, v in nights.items()):
                return False
        return True
    return check

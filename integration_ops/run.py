"""Integration Ops — generate the data, run the overnight triage, measure accuracy and cost.

    uv run python integration_ops/run.py setup     # data + indexes + knowledge
    uv run python integration_ops/run.py nights    # 7 nights, reviewer after each
    uv run python integration_ops/run.py ladder    # cost/accuracy ladder, last night
    uv run python integration_ops/run.py all       # all three
    … all --last-night 2026-12-06    # the newest night is that date (e.g. a Sunday)
    … all --weekend                  # the newest night is the most recent Sunday
    … ladder --all-nights            # cost/accuracy ladder over every night (slower)

Everything lands in the `integration_ops` database: integrations, integration_runs (events
with the answer key), incidents (analyses), knowledge, semantic_cache, token_ledger, turns,
triage_runs, ladder_runs.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path

warnings.filterwarnings("ignore")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(HERE), str(ROOT)]

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from data import generate  # noqa: E402
from triage import Triage, TriageConfig, accuracy_report  # noqa: E402

from context_layer import MemoryAgent, MemoryConfig  # noqa: E402

AGENT_NAME = os.environ.get("OPS_DB_NAME", "integration_ops")   # also the database name
OPS_USER = "ops-team@example.com"   # the chat user in the app
PERSONA = ("You are the Integration Ops Assistant for an HR system's integrations support team. You "
           "answer questions about last night's integration runs using the overnight analyses, run "
           "history and the team's runbooks. The overnight analyses are the source of truth for a night: "
           "when one says an alert is REAL or noise, answer that way and give its reason — general "
           "guidance and earlier conversations don't override it. Lead with what needs action, newest first. Prefer the most "
           "recent validated fix and say when it was last confirmed. Say plainly when the data doesn't "
           "confirm something. Keep answers short: a sentence or two, then bullets.")


def make_agent() -> MemoryAgent:
    cfg = MemoryConfig.context_layer(
        cache_extra_guard_words=("inbound", "outbound", "weekday", "weekend", "payroll", "benefits"),
        # Chat: the night's analyses already applied the guidelines; from shared knowledge the
        # chat only needs the how-to (runbooks), so general guidance can't contradict a verdict.
        knowledge_limit=2, knowledge_kinds=("runbook",), knowledge_extraction=False, guardrails_enabled=False,
        layer_budgets={"operational": 2500, "history": 800, "knowledge": 500},
        # Reworded chat questions are matched by Atlas Vector Search only (no application-side
        # lexical tier). Thresholds calibrated on voyage-4 Automated Embedding scores for this
        # domain (VALIDATION.md §6): paraphrases 0.75–0.84, different questions ≤ 0.71.
        semantic_cache_threshold=0.74, cache_revalidate_threshold=0.72)
    return MemoryAgent(name=AGENT_NAME, persona=PERSONA, mongo_uri=os.environ["MONGODB_URI"],
                       llm_api_key=os.environ.get("LLM_API_KEY"), llm_provider=os.environ.get("LLM_PROVIDER", "openai"),
                       llm_model=os.environ.get("LLM_MODEL") or None, memory_config=cfg)


def setup(t: Triage, last_night: str | None = None, seed: int = 7) -> None:
    end = (datetime.strptime(last_night, "%Y-%m-%d").replace(tzinfo=timezone.utc) + timedelta(days=1)
           if last_night else None)
    stats = generate(t.db, days=7, end=end, seed=seed)
    print(f"data: {stats['events']:,} events · {stats['integrations']} integrations · "
          f"{stats['first_day']} → {stats['last_day']}")
    for col in ("incidents", "triage_runs", "ladder_runs", "semantic_cache", "turns", "token_ledger",
                "live_log", "live_state", "fix_actions"):
        t.db[col].delete_many({})
    t.agent.knowledge.col.delete_many({})
    t.agent.memory.clear_user_all(OPS_USER)   # chat history, summaries, facts, cached answers
    t.db.reviews.delete_many({})
    print("indexes:", [s.get("status") for s in t.setup()])
    print("knowledge entries:", t.seed_knowledge())
    print("search indexes ready:", t.agent.memory.wait_until_ready(timeout=240))


def nights(t: Triage, review: bool = True) -> list[dict]:
    out = []
    for day in t.days():
        r = t.run_day(day, TriageConfig())
        rv = t.simulate_review(day) if review else {}
        time.sleep(5)  # let the new incidents embed before the next night searches them
        print(f"{day}: {r['events']:,} events → {r['non_success']} warnings/errors → {r['noise_filtered']} "
              f"filtered as noise → {r['issues']} issues · LLM {r['llm_calls']} · reused {r['reused']} · "
              f"revalidated {r['revalidated']} · accuracy {r['accuracy_issues']:.0%} · ${r['cost_usd']:.4f} "
              f"· real {r['real_found']} · review {rv}")
        out.append(r)
    return out


# Every row runs on the whole night (no sampling) and is graded per event, so the rows compare
# the same thing: all of the night's warnings/errors.
LADDER = [
    TriageConfig(label="1. LLM on every warning/error", noise_filter=False, group=False, context=False,
                 cache=False),
    TriageConfig(label="2. + noise filter (rules, no LLM)", group=False, context=False, cache=False),
    TriageConfig(label="3. + group duplicates", context=False, cache=False),
    TriageConfig(label="4. + context (hybrid search + rerank)", cache=False),
]


ROW_KEYS = ("label", "events", "non_success", "noise_filtered", "issues", "analysed", "llm_calls", "reused",
            "accuracy_issues", "accuracy_events", "real_events", "missed_events", "false_alarm_events",
            "cost_per_day_usd", "tokens")


def _combine(label: str, runs: list[dict]) -> dict:
    """One ladder row over one or more nights: sums, event-weighted accuracy, cost per day."""
    n = len(runs)
    tot = lambda k: sum(r.get(k) or 0 for r in runs)
    ns = tot("non_success")
    return {"label": label, "nights": n, "events": tot("events"), "non_success": ns,
            "noise_filtered": tot("noise_filtered"), "issues": tot("issues"), "analysed": tot("analysed"),
            "llm_calls": tot("llm_calls"), "reused": tot("reused"),
            "accuracy_issues": (sum((r.get("accuracy_issues") or 0) * r["analysed"] for r in runs) / tot("analysed")
                                if tot("analysed") else None),
            "accuracy_events": (sum((r.get("accuracy_events") or 0) * r["non_success"] for r in runs) / ns
                                if ns else None),
            "real_events": tot("real_events"), "missed_events": tot("missed_events"),
            "false_alarm_events": tot("false_alarm_events"),
            "cost_per_day_usd": tot("cost_per_day_usd") / n if n else 0, "tokens": tot("tokens")}


def ladder(t: Triage, all_nights: bool = False) -> list[dict]:
    days = t.days() if all_nights else t.days()[-1:]
    rows = []
    for cfg in LADDER:
        runs = [t.run_day(d, cfg, store=False) for d in days]
        rows.append(_combine(cfg.label, runs))
    full = [t.db.triage_runs.find_one({"day": d, "label": "full pipeline"}, sort=[("created_at", 1)]) for d in days]
    if all(full):   # the nightly run itself (first run of each night: the cache as it really was)
        rows.append(_combine("5. + answer cache (validated, ≤ 7 days)", [{**f, "cost_per_day_usd": f["cost_usd"]}
                                                                         for f in full]))
    for r in rows:
        print(f"{r['label']:<42} accuracy {r['accuracy_events']:.1%} of {r['non_success']} warnings/errors · "
              f"missed {r['missed_events']} · false alarms {r['false_alarm_events']} · LLM calls {r['llm_calls']} · "
              f"${r['cost_per_day_usd']:.4f}/day")
    t.db.ladder_runs.insert_one({"day": days[-1], "days": days, "created_at": datetime.now(timezone.utc),
                                 "rows": [{k: r.get(k) for k in ROW_KEYS + ("nights",)} for r in rows]})
    return rows


def last_sunday() -> str:
    d = datetime.now(timezone.utc).date() - timedelta(days=1)
    while d.weekday() != 6:
        d -= timedelta(days=1)
    return d.isoformat()


def main() -> None:
    ap = argparse.ArgumentParser(description="Integration Ops: data, nightly triage, cost/accuracy ladder")
    ap.add_argument("cmd", nargs="?", default="all", choices=["setup", "nights", "ladder", "all"])
    ap.add_argument("--last-night", help="YYYY-MM-DD: the newest night (default: yesterday)")
    ap.add_argument("--weekend", action="store_true", help="the newest night is the most recent Sunday")
    ap.add_argument("--all-nights", action="store_true", help="run the ladder over every night")
    ap.add_argument("--seed", type=int, default=7, help="data generator seed (same seed = same events)")
    ap.add_argument("--no-review", action="store_true",
                    help="no simulated morning review (measures the model without the answer-key feedback loop)")
    a = ap.parse_args()
    t = Triage(make_agent())
    if a.cmd in ("setup", "all"):
        setup(t, a.last_night or (last_sunday() if a.weekend else None), seed=a.seed)
    if a.cmd in ("nights", "all"):
        nights(t, review=not a.no_review)
        print("accuracy by day:", [(r["_id"], f"{r['correct']}/{r['issues']}") for r in accuracy_report(t.db)])
    if a.cmd in ("ladder", "all"):
        ladder(t, all_nights=a.all_nights)


if __name__ == "__main__":
    main()

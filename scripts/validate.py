"""Validate every number the Integration Ops demo shows — recomputed independently from MongoDB.

    ./demo validate                       # numbers: recompute + compare with the app (~1 min)
    ./demo validate variance              # regenerate + run several dates / repeats (~5 min each)
    ./demo validate live --runs 3         # near-real-time latency over several feeds (~2 min)
    ./demo validate cache                 # chat cache: vector-search scores + indexing lag (~1 min)

`numbers` does not reuse the triage's own counters: it starts from the raw events and their
answer-key labels, assigns every warning/error to the incident it belongs to (or to the rules),
grades each one, recomputes cost from the token ledger and the price table, and compares the
results with what the triage stored and with what the app displays (Streamlit AppTest). Every
run is stored in `validation_runs` (not cleared by ./demo setup).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import time
import warnings
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

warnings.filterwarnings("ignore")
logging.disable(logging.WARNING)
ROOT = Path(__file__).resolve().parent.parent
OPS = ROOT / "integration_ops"
sys.path[:0] = [str(OPS), str(ROOT)]
os.chdir(ROOT)
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")
from pymongo import MongoClient  # noqa: E402

from data import BY_TID  # noqa: E402  (the answer key's definitions: real?, category)
from context_layer.ledger import PRICES  # noqa: E402
from triage import signature  # noqa: E402  (the grouping key is part of the design under test)

db = MongoClient(os.environ["MONGODB_URI"])[os.environ.get("OPS_DB_NAME", "integration_ops")]
FULL = "full pipeline"
checks: list[dict] = []


def check(name: str, expected, shown, tol: float = 0.0, note: str = "") -> bool:
    if isinstance(expected, float) or isinstance(shown, float):
        ok = shown is not None and expected is not None and abs(float(expected) - float(shown)) <= tol
    else:
        ok = expected == shown
    checks.append({"check": name, "expected": expected, "shown": shown, "ok": ok, "note": note})
    return ok


def first_runs() -> dict[str, dict]:
    out = {}
    for r in db.triage_runs.find({"label": FULL}).sort("created_at", 1):
        out.setdefault(r["day"], r)
    return out


def grade(verdict: dict, truth) -> tuple[bool, bool, bool]:
    """(correct, missed, false_alarm) for one event — the README's definition."""
    real = bool(verdict.get("real_issue"))
    if truth.real:
        return real and verdict.get("category") == truth.category, not real, False
    return not real, False, real


def night(day: str, run: dict) -> dict:
    evs = list(db.integration_runs.find({"day": day, "live": {"$ne": True}},
                                        {"status": 1, "integration": 1, "code": 1, "message": 1, "_truth": 1}))
    bad = [e for e in evs if e["status"] != "Completed"]
    incs = list(db.incidents.find({"day": day, "config": FULL}))
    by_key = {(i["integration"], i["code"], i["signature"]): i for i in incs}
    stale = any(i.get("run_id") != run["run_id"] for i in incs)
    res = Counter()
    per_inc = Counter()
    labels = defaultdict(Counter)
    for e in bad:
        t = BY_TID[e["_truth"]]
        inc = by_key.get((e["integration"], e["code"], signature(e["message"])))
        if inc is None:
            res["rule_filtered"] += 1
            res["rule_filtered_real"] += int(t.real)
            verdict = {"real_issue": False}
        else:
            per_inc[inc["_id"]] += 1
            labels[inc["_id"]][e["_truth"]] += 1
            verdict = inc.get("original_analysis") or inc["analysis"]   # first pass, before review
        ok, missed, fa = grade(verdict, t)
        res["correct"] += ok
        res["missed"] += missed
        res["false_alarm"] += fa
        res["real"] += int(t.real)
    # issue level: LLM-analysed (not reused) vs reused, against each issue's majority label
    llm_n = llm_ok = reused_n = reused_ok = 0
    for i in incs:
        maj = BY_TID[labels[i["_id"]].most_common(1)[0][0]] if labels[i["_id"]] else None
        v = i.get("original_analysis") or i["analysis"]
        ok = maj is not None and grade(v, maj)[0]
        if i["cache"]["action"] == "reuse":
            reused_n, reused_ok = reused_n + 1, reused_ok + ok
        else:
            llm_n, llm_ok = llm_n + 1, llm_ok + ok
    # cost: the nightly run's LLM calls from the ledger, priced from the table
    turns = list(db.turns.find({"triage_run": run["run_id"]}, {"_id": 1}))
    calls = list(db.token_ledger.find({"turn_id": {"$in": [t["_id"] for t in turns]}}))
    price = lambda c: (max(0, c["input"] - c["cached_input"]) * PRICES[c["model"].split("-20")[0]][0]
                       + c["cached_input"] * PRICES[c["model"].split("-20")[0]][2]
                       + c["output"] * PRICES[c["model"].split("-20")[0]][1]) / 1e6
    return {"day": day, "events": len(evs), "non_success": len(bad), "incidents": len(incs),
            "incident_events": sum(i["count"] for i in incs), "matched_events": sum(per_inc.values()),
            "count_mismatch": sum(1 for i in incs if per_inc[i["_id"]] != i["count"]),
            "mixed_label_issues": sum(1 for i in incs if len(labels[i["_id"]]) > 1),
            "need_person": sum(1 for i in incs if i["real_issue"]), "llm_noise": sum(1 for i in incs if not i["real_issue"]),
            "accuracy_events": res["correct"] / len(bad) if bad else None, "missed": res["missed"],
            "false_alarms": res["false_alarm"], "real_events": res["real"], **{k: res[k] for k in
                                                                              ("rule_filtered", "rule_filtered_real")},
            "llm_n": llm_n, "llm_ok": llm_ok, "reused_n": reused_n, "reused_ok": reused_ok,
            "calls": len(calls), "calls_without_usage": sum(1 for c in calls if not (c["input"] and c["output"])),
            "cost_ledger": sum(c["cost_usd"] for c in calls), "cost_repriced": sum(price(c) for c in calls),
            "stale": stale}


def numbers(app: bool = True) -> int:
    runs = first_runs()
    days = sorted(runs)
    nights = [night(d, runs[d]) for d in days]
    for n in nights:
        r, d = runs[n["day"]], n["day"]
        if n["stale"]:
            checks.append({"check": f"{d}: incidents still from the nightly run", "expected": True, "shown": False,
                           "ok": False, "note": "night was re-run (demo action); run ./demo setup first"})
            continue
        check(f"{d}: every warning/error is rule-filtered or in one issue",
              n["non_success"], n["rule_filtered"] + n["matched_events"])
        check(f"{d}: issue counts = their events", 0, n["count_mismatch"])
        check(f"{d}: events / warnings stored", (n["events"], n["non_success"]), (r["events"], r["non_success"]))
        check(f"{d}: filtered by rules", n["rule_filtered"], r["noise_filtered"])
        check(f"{d}: issues", n["incidents"], r["issues"])
        check(f"{d}: accuracy, every warning/error", n["accuracy_events"], r.get("accuracy_events"), 1e-4)
        check(f"{d}: real problems missed", n["missed"], r.get("missed_events"))
        check(f"{d}: false alarms", n["false_alarms"], r.get("false_alarm_events"))
        check(f"{d}: LLM-analysed issues correct", (n["llm_ok"], n["llm_n"]),
              (r.get("issues_llm_correct"), r.get("issues_llm")))
        check(f"{d}: LLM calls in the ledger = issues analysed", n["calls"], r["llm_calls"])
        check(f"{d}: every call has provider-reported tokens", 0, n["calls_without_usage"])
        check(f"{d}: cost (ledger) = cost (repriced from tokens)", round(n["cost_repriced"], 6),
              round(n["cost_ledger"], 6), 2e-6)
        check(f"{d}: cost stored = ledger", round(n["cost_ledger"], 6), round(r["cost_usd"], 6), 2e-6)
        check(f"{d}: rule-filtered events are all noise (by construction)", 0, n["rule_filtered_real"],
              note="the rules match only noise templates in the synthetic data")
    # saved tokens on reused issues = what the original analysis cost
    for i in db.incidents.find({"config": FULL, "cache.action": "reuse"}):
        src = list(db.incidents.find({"config": FULL, "integration": i["integration"], "signature": i["signature"],
                                      "day": {"$lt": i["day"]}}, {"tokens": 1}))
        ok = any(s["tokens"] == i["baseline_tokens"] for s in src)
        if not ok:
            check(f"{i['day']} {i['integration']} {i['code']}: saved tokens = an earlier analysis' tokens",
                  [s["tokens"] for s in src], i["baseline_tokens"])
    check("reused issues: saved tokens traced to an earlier analysis", True,
          not any(c["check"].endswith("saved tokens = an earlier analysis' tokens") for c in checks))
    # all nights
    ns = sum(n["non_success"] for n in nights)
    tot = {"nights": len(nights), "events": sum(n["events"] for n in nights), "non_success": ns,
           "accuracy_events": sum(n["accuracy_events"] * n["non_success"] for n in nights) / ns,
           "missed": sum(n["missed"] for n in nights), "false_alarms": sum(n["false_alarms"] for n in nights),
           "llm_ok": sum(n["llm_ok"] for n in nights), "llm_n": sum(n["llm_n"] for n in nights),
           "reused_ok": sum(n["reused_ok"] for n in nights), "reused_n": sum(n["reused_n"] for n in nights),
           "avg_cost": sum(n["cost_ledger"] for n in nights) / len(nights),
           "events_per_night": sum(n["events"] for n in nights) / len(nights),
           "filtered_share": sum(n["rule_filtered"] for n in nights) / ns,
           "mixed_label_issues": sum(n["mixed_label_issues"] for n in nights)}
    # ladder
    lad = db.ladder_runs.find_one(sort=[("created_at", -1)])
    if lad:
        rows, last = lad["rows"], runs[lad["day"]]
        check("ladder: every row graded on the same warnings/errors", 1, len({r["non_success"] for r in rows}))
        check("ladder row 1: one LLM call per warning/error", rows[0]["non_success"], rows[0]["llm_calls"])
        check("ladder row 2: LLM calls = warnings − rule-filtered", rows[1]["non_success"] - rows[1]["noise_filtered"],
              rows[1]["llm_calls"])
        check("ladder rows 3–4: one LLM call per issue", (rows[2]["issues"], rows[3]["issues"]),
              (rows[2]["llm_calls"], rows[3]["llm_calls"]))
        check("ladder row 5 = the nightly run", (last["llm_calls"], round(last["accuracy_events"], 4)),
              (rows[4]["llm_calls"], round(rows[4]["accuracy_events"], 4)))
    if app:
        compare_app(nights[-1], tot)
    failed = [c for c in checks if not c["ok"]]
    for c in checks:
        if not c["ok"] or "--verbose" in sys.argv:
            print(f"{'PASS' if c['ok'] else 'FAIL'}  {c['check']:<62} expected {c['expected']}  shown {c['shown']}"
                  + (f"  ({c['note']})" if c["note"] else ""))
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    print(json.dumps({k: (round(v, 4) if isinstance(v, float) else v) for k, v in tot.items()}))
    db.validation_runs.insert_one({"kind": "numbers", "created_at": datetime.now(timezone.utc), "totals": tot,
                                   "nights": nights, "checks": checks, "ladder": lad and lad["rows"],
                                   "passed": not failed})
    return 1 if failed else 0


def compare_app(last: dict, tot: dict) -> None:
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(OPS / "app.py"), default_timeout=300)
    at.run()
    if at.exception:
        check("app runs", None, str(at.exception[0].value))
        return
    m = {}
    for x in at.metric:
        m.setdefault(x.label, x.value)
    check("app: Events", f"{last['events']:,}", m.get("Events"))
    check("app: Warnings / errors", str(last["non_success"]), m.get("Warnings / errors"))
    check("app: Filtered by rules", str(last["rule_filtered"]), m.get("Filtered by rules"))
    check("app: Issues analysed", str(last["incidents"]), m.get("Issues analysed"))
    check("app: Noise (LLM)", str(last["llm_noise"]), m.get("Noise (LLM)"))
    check("app: Need a person", str(last["need_person"]), m.get("Need a person"))
    check("app: Accuracy, every warning/error", f"{tot['accuracy_events']:.1%}", m.get("Accuracy, every warning/error"))
    check("app: Issues the LLM analysed", f"{tot['llm_ok']}/{tot['llm_n']}", m.get("Issues the LLM analysed"))
    check("app: Real problems missed", str(tot["missed"]), m.get("Real problems missed"))
    check("app: False alarms", str(tot["false_alarms"]), m.get("False alarms"))
    shown = m.get("Avg cost / night")
    check("app: Avg cost / night (±$0.00005 rounding)", round(tot["avg_cost"], 5),
          float(shown.lstrip("$")) if shown else None, 0.00006)


# ----------------------------------------------------------------------------- variance
def variance(dates: list[str], reps: int, no_review: bool, seed: int = 7) -> int:
    for d in dates:
        for k in range(reps):
            args = ["all", "--last-night", d, "--seed", str(seed)] + (["--no-review"] if no_review else [])
            t0 = time.time()
            r = subprocess.run([sys.executable, str(OPS / "run.py"), *args], capture_output=True, text=True)
            if r.returncode:
                print(r.stderr[-1500:])
                return 1
            runs = list(first_runs().values())
            ns = sum(x["non_success"] for x in runs)
            lad = db.ladder_runs.find_one(sort=[("created_at", -1)])
            row = {"kind": "variance", "last_night": d, "weekday": datetime.strptime(d, "%Y-%m-%d").strftime("%a"),
                   "rep": k + 1, "review": not no_review, "seed": seed, "created_at": datetime.now(timezone.utc),
                   "seconds": round(time.time() - t0),
                   "accuracy_events": sum(x["accuracy_events"] * x["non_success"] for x in runs) / ns,
                   "missed": sum(x["missed_events"] for x in runs), "false_alarms": sum(x["false_alarm_events"] for x in runs),
                   "llm_ok": sum(x["issues_llm_correct"] for x in runs), "llm_n": sum(x["issues_llm"] for x in runs),
                   "real_caught": sum(x["real_issues_caught"] for x in runs), "real": sum(x["real_issues"] for x in runs),
                   "cost_per_night": sum(x["cost_usd"] for x in runs) / len(runs),
                   "last_night_need_person": runs[-1]["real_found"], "last_night_issues": runs[-1]["issues"],
                   "ladder": [{k2: r2.get(k2) for k2 in ("label", "accuracy_events", "missed_events",
                                                         "false_alarm_events", "llm_calls", "cost_per_day_usd")}
                              for r2 in lad["rows"]]}
            db.validation_runs.insert_one(dict(row))
            print(f"seed {seed} · {d} {row['weekday']} rep {k + 1} review={not no_review}: every-event {row['accuracy_events']:.2%} · "
                  f"missed {row['missed']} · false alarms {row['false_alarms']} · LLM-analysed {row['llm_ok']}/{row['llm_n']}"
                  f" · real caught {row['real_caught']}/{row['real']} · ${row['cost_per_night']:.4f}/night · ladder "
                  + " → ".join(f"{(x['accuracy_events'] or 0):.1%}/fa{x['false_alarm_events']}" for x in row["ladder"]),
                  flush=True)
    return 0


# ----------------------------------------------------------------------------- cache
CAL_STORED = {
    "A": "What failed overnight that needs action?",
    "B": "Does the Recruiting inbound US 'No file found' alert need action, or is it noise?",
    "C": "Which alerts last night were noise?",
    "D": "Why did the Payroll outbound US integration fail, and have we seen it before?",
    "E": "What did we do last time the payroll ISU credential expired?",
    "F": "Summarize last night for the 8 am stand-up.",
}
CAL_QUERIES = {   # (query, the stored question it rewords)
    "Which integrations failed overnight and need action?": "A",
    "What broke last night that someone has to fix?": "A",
    "Is the Recruiting inbound US no file alert real or noise?": "B",
    "Recruiting inbound US says No file found — real problem?": "B",
    "Which of last night's alerts were just noise?": "C",
    "Why did Payroll outbound US fail and is it a repeat?": "D",
    "Give me a summary of last night for the standup.": "F",
}


def cache() -> int:
    """Calibrate the chat cache's vector-search thresholds and measure how long a new cached
    answer takes to become searchable (Automated Embedding is asynchronous)."""
    c = db.semantic_cache
    now = datetime.now(timezone.utc)
    ids = {k: c.insert_one({"text": v, "user_id": "calibration", "scope": "calibration", "status": "candidate",
                            "response": "x", "created_at": now, "as_of": now, "k": k}).inserted_id
           for k, v in CAL_STORED.items()}
    t0, lag = time.time(), None
    while time.time() - t0 < 300:
        n = len(list(c.aggregate([{"$vectorSearch": {"index": "semantic_cache_vector_index", "path": "text",
                                                     "query": {"text": "last night"}, "numCandidates": 50, "limit": 10,
                                                     "filter": {"scope": {"$eq": "calibration"}}}}])))
        if n == len(ids):
            lag = round(time.time() - t0)
            break
        time.sleep(2)
    same, other = [], []
    for q, k in CAL_QUERIES.items():
        for h in c.aggregate([{"$vectorSearch": {"index": "semantic_cache_vector_index", "path": "text",
                                                  "query": {"text": q}, "numCandidates": 50, "limit": 6,
                                                  "filter": {"scope": {"$eq": "calibration"}}}},
                               {"$project": {"k": 1, "s": {"$meta": "vectorSearchScore"}}}]):
            (same if h["k"] == k else other).append(round(h["s"], 3))
    c.delete_many({"scope": "calibration"})
    res = {"searchable_after_s": lag, "paraphrase_min": min(same), "paraphrase_max": max(same),
           "different_max": max(other), "n_paraphrase": len(same), "n_different": len(other)}
    print(json.dumps(res))
    db.validation_runs.insert_one({"kind": "cache", "created_at": datetime.now(timezone.utc), **res})
    return 0


# ----------------------------------------------------------------------------- live
def live(runs: int) -> int:
    import run as R
    from live import LiveRunner
    from triage import Triage
    t = Triage(R.make_agent())
    lat = defaultdict(list)
    for k in range(runs):
        lr = LiveRunner(t)
        lr.start(reset=True)
        lr.wait(200)
        incs = lr.incidents()
        for i in incs:
            lat["reused" if i["cache"]["action"] == "reuse" else "llm"].append(i.get("latency_s"))
        s = lr.state()
        print(f"run {k + 1}: {s.get('events')} events · {s.get('filtered')} filtered · {s.get('grouped')} grouped · "
              f"{s.get('reused')} reused · {s.get('llm_calls')} LLM calls · latency reused "
              f"{[i.get('latency_s') for i in incs if i['cache']['action'] == 'reuse']} new "
              f"{[i.get('latency_s') for i in incs if i['cache']['action'] != 'reuse']}", flush=True)
        lr.reset()
    summary = {k: {"n": len(v), "min": min(v), "max": max(v), "median": sorted(v)[len(v) // 2]} for k, v in lat.items()}
    print(json.dumps(summary))
    db.validation_runs.insert_one({"kind": "live", "created_at": datetime.now(timezone.utc), "runs": runs,
                                   "latency": summary})
    return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", default="numbers", choices=["numbers", "variance", "live", "cache"])
    ap.add_argument("--dates", default="", help="variance: comma-separated last nights (YYYY-MM-DD)")
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--no-review", action="store_true")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--no-app", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    if a.cmd == "numbers":
        sys.exit(numbers(app=not a.no_app))
    if a.cmd == "variance":
        sys.exit(variance([d for d in a.dates.split(",") if d], a.reps, a.no_review, a.seed))
    if a.cmd == "cache":
        sys.exit(cache())
    sys.exit(live(a.runs))


if __name__ == "__main__":
    main()

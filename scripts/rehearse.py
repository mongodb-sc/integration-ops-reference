"""Rehearsal of the Integration Ops demo (DEMO_SCRIPT.md), beat by beat, through the real
UI (Streamlit AppTest) against MongoDB and the LLM.

    ./demo rehearse            # fresh data → beats → fresh data again (~10 min)

It regenerates the data before (so the beats see a known state) and after (so the app is
left exactly as the demo needs it: runbook v1, no corrections, empty chat cache).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parent.parent
OPS = ROOT / "integration_ops"
os.chdir(ROOT)
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")
from pymongo import MongoClient  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

db = MongoClient(os.environ["MONGODB_URI"])[os.environ.get("OPS_DB_NAME", "integration_ops")]
results = []


SETUP_ARGS = sys.argv[1:]   # e.g. --weekend: rehearse with "last night" on a Sunday


def fresh_data(why: str, args=()) -> None:
    print(f"\n{why}: regenerating data + 7 nights + ladder (~5 min)… {' '.join(args)}", flush=True)
    r = subprocess.run([sys.executable, str(OPS / "run.py"), "all", *args], cwd=ROOT, capture_output=True,
                       text=True)
    if r.returncode:
        sys.exit("run.py all failed:\n" + r.stderr[-2000:])
    db.semantic_cache.delete_many({"user_id": "ops-team@example.com"})
    print("\n".join(line for line in r.stdout.splitlines() if line.startswith(("data:", "20", "1.", "2.", "3.", "4.", "5."))))


fresh_data("Before the rehearsal", SETUP_ARGS)
at = AppTest.from_file(str(OPS / "app.py"), default_timeout=600)


def run():
    at.run()
    if at.exception:
        raise RuntimeError(at.exception[0].value)


def btn(label=None, key=None):
    next(b for b in at.button if (label and b.label == label) or (key and b.key == key)).click()
    run()


def last_run():
    return db.triage_runs.find_one({"label": "full pipeline"}, sort=[("created_at", -1)])


def ask(q):
    at.chat_input[0].set_value(q)
    run()
    return at.session_state["ops_messages"][-1]


def beat(name, fn):
    t0 = time.time()
    try:
        ok, detail = fn()
    except Exception as e:  # noqa: BLE001
        ok, detail = False, f"error: {e}"
    results.append((name, ok, round(time.time() - t0, 1)))
    print(f"{'PASS' if ok else 'FAIL'}  {name:<52} {time.time() - t0:5.1f}s  {detail[:120]}", flush=True)


DAY = None


def b_numbers():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "validate.py"), "numbers"], cwd=ROOT,
                       capture_output=True, text=True)
    lines = [x for x in r.stdout.splitlines() if x.startswith(("FAIL", "{")) or "checks passed" in x]
    return r.returncode == 0, " · ".join(lines)[:200]


def b_digest():
    global DAY
    run()
    DAY = at.session_state["day"]
    v = {m.label: m.value for m in at.metric}
    cards = [m.value for m in at.markdown if "badge[" in m.value and "**INT-" in m.value]
    missing = any("INT-REC-IN-US" in c and "FILE-404" in c for c in cards)
    reused = any("INT-PAY-OUT-US" in c and "reused" in c for c in cards)
    html = " ".join(str(h.proto) for h in at.get("html"))
    chip = "reused · 0 LLM calls · 0 tokens · $0" in html and "saved " in html
    calls = "analysed tonight · 1 LLM call" in html
    total = any("Tonight's LLM use" in c.value for c in at.caption)
    dg_runs = db.triage_runs.find_one({"day": DAY, "label": "full pipeline"}, sort=[("created_at", -1)])
    n_inc = db.incidents.count_documents({"day": DAY, "config": "full pipeline"})
    n_real = db.incidents.count_documents({"day": DAY, "config": "full pipeline", "real_issue": True})
    adds_up = (int(v.get("Issues analysed", -1)) == n_inc == int(v.get("Need a person", 0)) + int(v.get("Noise (LLM)", 0))
               and n_real == int(v.get("Need a person", -1)) and dg_runs["issues"] == n_inc)
    missing = missing and adds_up
    return missing and reused and chip and calls and total, (f"funnel adds up {adds_up} · "
        f"{v.get('Events')} events → {v.get('Need a person')} need a person · missing file {missing} · "
        f"payroll reused {reused} · reuse chip w/ savings {chip} · per-card LLM calls {calls} · night total {total}")


def b_troubleshoot():
    inc = db.incidents.find_one({"day": DAY, "config": "full pipeline", "integration": "INT-PAY-IN-US",
                                 "code": "VAL-1301"})
    btn(key=f"ts_{inc['_id']}")
    head = any(m.value.startswith("### INT-PAY-IN-US") for m in at.markdown)
    n_ev = sum(1 for e in at.expander if "VAL-1301" in e.label)
    runbooks = [e.label for e in at.expander if e.label.startswith(("runbook", "guideline", "known_issue"))]
    fix = next(b for b in at.button if b.key == "run_fix")
    fix.click()
    run()
    recorded = db.fix_actions.count_documents({"incident_id": inc["_id"]})
    btn(key="detail_back")
    back = len(at.tabs) > 0
    ok = head and n_ev == inc["count"] and recorded == 1 and back and len(runbooks) >= 1
    return ok, (f"card {head} · {n_ev}/{inc['count']} event expanders · runbooks {runbooks} · fix "
                f"'{fix.label}' recorded {recorded} · back {back}")


def b_issues():
    incs = list(db.incidents.find({"day": DAY, "config": "full pipeline"}))
    acts = {i["cache"]["action"] for i in incs}
    acc = sum(i["correct"] for i in incs) / len(incs)
    return {"reuse"} <= acts and acc >= 0.8, f"{len(incs)} issues · cache {sorted(acts)} · answer key {acc:.0%}"


def b_rerun():
    btn("Re-run this night (cache warm)")
    r = last_run()
    return r["reused"] == r["issues"], f"{r['reused']}/{r['issues']} reused · LLM {r['llm_calls']} · ${r['cost_usd']}"


def b_runbook():
    btn("Publish runbook v2: rotate ISU credential")
    btn("Re-run this night (cache warm)")
    r = last_run()
    revs = [i["integration"] for i in db.incidents.find({"day": DAY, "config": "full pipeline",
                                                          "cache.action": "revalidate"})]
    return r["revalidated"] >= 1 and set(revs) <= {"INT-PAY-OUT-US", "INT-PAY-OUT-UK", "INT-PAY-IN-US"}, \
        f"revalidated {revs} · reused {r['reused']}"


def b_ask():
    m = ask("What failed overnight that needs action?")
    ops = sum(1 for c in m["context"] if c.get("layer") == "operational")
    return m["decision"]["action"] == "miss" and ops >= 3, f"{ops} overnight analyses in context · {m['a'][:80]}"


def searchable(question: str, timeout: float = 120) -> float:
    """Seconds until a just-cached answer is found by Atlas Vector Search (Automated Embedding
    creates its embedding asynchronously). In the demo the presenter talks for that long."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        hits = list(db.semantic_cache.aggregate([
            {"$vectorSearch": {"index": "semantic_cache_vector_index", "path": "text", "query": {"text": question},
                               "numCandidates": 20, "limit": 1, "filter": {"user_id": {"$eq": "ops-team@example.com"}}}},
            {"$project": {"text": 1}}]))
        if hits and hits[0]["text"] == question:
            return round(time.time() - t0, 1)
        time.sleep(2)
    return -1


def b_reworded():
    waited = searchable("What failed overnight that needs action?")
    m = ask("Which integrations failed overnight and need action?")
    d = m["decision"]
    return d["action"] == "reuse" and d.get("kind") == "semantic", (
        f"{d['action']} {d.get('kind')} score {d.get('score')} · searchable after {waited}s")


def b_missing():
    m = ask("Does the Recruiting inbound US 'No file found' alert need action, or is it noise?")
    a = m["a"].lower()[:120]
    return "real" in a and "noise" not in a, m["a"][:100]


def b_correct():
    incs = list(db.incidents.find({"day": DAY, "config": "full pipeline"}).sort("real_issue", -1))
    idx = next(k for k, i in enumerate(incs) if i["integration"] == "INT-REC-IN-US" and i["code"] == "FILE-404")
    at.selectbox(key="inc_pick").set_value(idx)
    run()
    btn(key=f"fix_{incs[idx]['_id']}")
    m = ask("Does the Recruiting inbound US 'No file found' alert need action, or is it noise?")
    d = m["decision"]
    a = m["a"].lower()[:160]
    return d["action"] == "revalidate" and "sources changed" in (d.get("reason") or "") and \
        any(w in a for w in ("noise", "no action", "not a real", "does not need action", "doesn't need action",
                             "no longer")), f"{d['action']} · {d.get('reason')} · {m['a'][:110]}"


def b_night_changed():
    m = ask("What failed overnight that needs action?")
    return m["decision"]["action"] == "revalidate", f"{m['decision']['action']} · {m['decision'].get('reason')}"


def b_ladder():
    lad = db.ladder_runs.find_one(sort=[("created_at", -1)])
    rows = lad["rows"]
    same_unit = len({r["non_success"] for r in rows}) == 1        # every row graded on the same events
    ok = len(rows) == 5 and same_unit and rows[-1]["cost_per_day_usd"] < rows[0]["cost_per_day_usd"] \
        and (rows[-1]["accuracy_events"] or 0) >= 0.8
    return ok, f"{rows[0]['non_success']} events each · " + " → ".join(
        f"{(r['accuracy_events'] or 0):.1%} m{r['missed_events']}/fa{r['false_alarm_events']} "
        f"${r['cost_per_day_usd']:.4f}" for r in rows)


def b_live():
    btn(key="live_start")
    deadline, s = time.time() + 150, {}
    while time.time() < deadline:
        time.sleep(1)
        s = db.live_state.find_one({"_id": "live"}) or {}
        if s.get("feed_done") and not s.get("running"):
            break
    run()
    incs = list(db.incidents.find({"config": "live"}))
    new = [i for i in incs if i["code"] == "VAL-1405"]
    reused = [i for i in incs if i["cache"]["action"] == "reuse"]
    shown = any("verdict" in m.value and "INT-TIM-IN-US" in m.value for m in at.markdown)
    ok = (s.get("filtered", 0) >= 3 and len(new) == 1 and new[0].get("llm_calls") == 1 and new[0]["count"] == 6
          and new[0].get("latency_s", 99) < 20 and len(reused) >= 2 and shown)
    return ok, (f"{s.get('events')} events · {s.get('filtered')} filtered · {s.get('grouped')} grouped · "
                f"reused {[i['integration'] for i in reused]} · new {[(i['count'], i.get('latency_s')) for i in new]} "
                f"· card shown {shown}")


def b_knowledge():
    terms = db.knowledge.count_documents({"kind": "term", "is_latest": True})
    return terms >= 12, f"{terms} taxonomy terms"


for name, fn in [
    ("0 numbers: recomputed from MongoDB = app", b_numbers),
    ("1 digest: funnel, missing file, payroll reused", b_digest),
    ("1b card → troubleshooting page, fix, events", b_troubleshoot),
    ("2 issues: cache column + answer key ≥ 80%", b_issues),
    ("3a re-run night: everything reused", b_rerun),
    ("3b runbook v2: only credential analyses revalidated", b_runbook),
    ("4a ask: grounded in the night's analyses", b_ask),
    ("4b reworded: cached answer reused", b_reworded),
    ("4c 'No file found' (daily feed) is real", b_missing),
    ("4d reviewer correction → chat answer revalidated", b_correct),
    ("4e night's verdicts changed → summary revalidated", b_night_changed),
    ("5 ladder: cost falls, accuracy ≥ 80%", b_ladder),
    ("5b live: change stream — reuse, new issue, grouping", b_live),
    ("6 knowledge: taxonomy", b_knowledge),
]:
    beat(name, fn)

passed = sum(r[1] for r in results)
print(f"\n{passed}/{len(results)} beats passed · agent time {sum(r[2] for r in results):.0f} s")
fresh_data("Leaving a fresh demo state")
sys.exit(0 if passed == len(results) else 1)

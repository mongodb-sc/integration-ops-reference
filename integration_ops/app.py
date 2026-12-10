"""Integration Ops Assistant — web demo (Streamlit).

    ./demo start      (or: uv run streamlit run integration_ops/app.py --server.port 8507)

Overnight triage of HR-system integration logs with MongoDB as the context layer:
morning digest, every issue with the cache decision and the answer key, a chat assistant
grounded in the night's analyses, accuracy and cost per day, and the shared knowledge
(taxonomy, runbooks) the team curates.
"""

from __future__ import annotations

import sys
import time
import warnings
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

warnings.filterwarnings("ignore")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(HERE), str(ROOT)]

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import ui_panels as cp  # noqa: E402  (chips + CSS)
import run as R  # noqa: E402
import troubleshoot as TS  # noqa: E402
from data import CATEGORIES  # noqa: E402
from live import FEED_SECONDS, LiveRunner  # noqa: E402
from triage import Triage, TriageConfig, nightly_runs, ops_deps_current, ops_layers  # noqa: E402

USER = R.OPS_USER
PRESETS = [
    "What failed overnight that needs action?",
    "Which integrations failed overnight and need action?",
    "Why did the Payroll outbound US integration fail, and have we seen it before?",
    "Does the Recruiting inbound US 'No file found' alert need action, or is it noise?",
    "Which alerts last night were noise?",
    "What did we do last time the payroll ISU credential expired?",
    "Summarize last night for the 8 am stand-up.",
]
SEV_COLOR = {"high": "red", "medium": "orange", "low": "blue", "none": "gray"}

st.set_page_config(page_title="Integration Ops Assistant", layout="wide")
st.html("""<style>
  .block-container { padding-top: 2.2rem; padding-bottom: 1rem; }
  header[data-testid='stHeader'] { background: transparent; }
  [data-testid='stAppViewContainer'] { background: linear-gradient(135deg, #001E2B 0%, #002a3a 50%, #001E2B 100%); }
  .stButton > button[kind='primary'] { background: #00ED64; color: #001E2B; border: 1px solid #00ED64; font-weight: 600; }
  [data-testid='stMetric'] { background: rgba(0,51,69,.6); border: 1px solid rgba(0,237,100,.15); border-radius: 8px; padding: .5rem .65rem; min-width: 0; }
  [data-testid='stMetricValue'] { font-family: 'JetBrains Mono', monospace; color: #00ED64; font-size: 1.25rem; line-height: 1.3; }
  [data-testid='stMetricValue'] > div { overflow: visible; text-overflow: clip; white-space: nowrap; }
  [data-testid='stMetricLabel'] { text-transform: uppercase; letter-spacing: .04em; color: #7fa8bc; font-size: .68rem; }
  [data-testid='stMetricLabel'] p, [data-testid='stMetricLabel'] div { white-space: normal; overflow: visible; line-height: 1.2; }
  .hit-chip { display:inline-block; font-family:'JetBrains Mono',monospace; font-size:.7rem; padding:.1rem .5rem; border-radius:10px; border:1px solid currentColor; }
  .hit-exact { color:#00ED64; background:rgba(0,237,100,.12); } .hit-near { color:#00b4d8; background:rgba(0,180,216,.12); }
  .hit-semantic { color:#9d4edd; background:rgba(157,78,221,.14); }
  .source-chip { display:flex; justify-content:space-between; gap:1rem; align-items:baseline; background:rgba(0,237,100,.12);
    border:1px solid rgba(0,237,100,.35); border-radius:8px; padding:.4rem .7rem; margin-bottom:.4rem; }
  .source-chip .source-text { color:#E7F0F5; } .source-chip .source-label { color:#00ED64; font-family:'JetBrains Mono',monospace; font-size:.72rem; white-space:nowrap; }
</style>""")
st.html(cp.EXTRA_CSS + """<style>.source-chip.layer-operational { background: rgba(255,183,3,.10); border-color: rgba(255,183,3,.4); }
.source-chip.layer-operational .source-label { color: #ffb703; }
.source-chip.layer-history { background: rgba(0,180,216,.10); border-color: rgba(0,180,216,.4); }
.source-chip.layer-history .source-label { color: #48cae4; }</style>""")


def cost_line(inc: dict) -> str:
    """Per-card LLM use: calls, tokens, cost — and on a reuse, what it saved."""
    act = inc["cache"]["action"]
    calls, tok, cost = inc.get("llm_calls", 0), inc.get("tokens", 0), inc.get("cost_usd", 0.0)
    if act == "reuse":
        saved_t, saved_c = inc.get("baseline_tokens", 0), inc.get("baseline_cost_usd", 0.0)
        src = f" from the night of {inc['reused_from']}" if inc.get("reused_from") else ""
        return (f'<span class="hit-chip hit-exact">reused · 0 LLM calls · 0 tokens · $0</span> '
                f'<span class="why">saved {saved_t:,} tokens / ${saved_c:.5f} — reused the validated analysis '
                f'of the same issue{src}</span>')
    kind, cls = ("revalidated", "hit-revalidate") if act == "revalidate" else ("analysed tonight", "hit-miss")
    return (f'<span class="hit-chip {cls}">{kind} · {calls} LLM call{"s" if calls != 1 else ""} · '
            f'{tok:,} tokens · ${cost:.5f}</span>'
            + (' <span class="why">checked again because its runbook or analysis changed</span>'
               if act == "revalidate" else ""))


@st.cache_resource(show_spinner="Connecting to MongoDB and the LLM…")
def get_triage() -> Triage:
    return Triage(R.make_agent())


@st.cache_resource
def get_live(_t: Triage) -> LiveRunner:
    return LiveRunner(_t)   # one feed + change-stream worker per app process


t = get_triage()
agent, db = t.agent, t.db
ss = st.session_state
ss.setdefault("ops_messages", [])

# ------------------------------------------------------------------- header
st.subheader(":green[Integration Ops Assistant] — overnight triage with MongoDB as the context layer")
days = t.days()
left, right = st.columns([1, 3], gap="large")

with left:
    st.caption(":orange[**Reference architecture / demo — not for production, unsupported.**]")
    st.caption("Synthetic HR-system integration logs (Workday-style): 50 integrations, ~2,300 events a "
               "night (~70,000 a month). The answer key is never shown to the LLM.")
    if not days:
        st.info("No data yet.")
    day = st.selectbox("Night", list(reversed(days)), key="day") if days else None
    with st.expander(":material/play_circle: Demo actions", expanded=not days):
        if st.button("Generate 7 nights + run triage (~4 min)", type="primary", width="stretch",
                     help="Creates the data, runs every night with the reviewer validating each morning, "
                          "then the cost/accuracy ladder on the last night."):
            with st.status("Running 7 nights…", expanded=True) as s:
                R.setup(t)
                for d in t.days():
                    r = t.run_day(d, TriageConfig())
                    t.simulate_review(d)
                    s.write(f"{d}: {r['issues']} issues · LLM {r['llm_calls']} · reused {r['reused']} · "
                            f"accuracy {r['accuracy_issues']:.0%}")
                    time.sleep(4)
                s.write("cost/accuracy ladder…")
                R.ladder(t)
                s.update(label="Done", state="complete")
            st.rerun()
        if day and st.button("Re-run this night (cache warm)", width="stretch",
                             help="Same night again: issues seen and validated before are reused or "
                                  "revalidated instead of re-analysed."):
            with st.spinner("Triage…"):
                r = t.run_day(day, TriageConfig())
            st.toast(f"{r['issues']} issues · LLM calls {r['llm_calls']} · reused {r['reused']} · "
                     f"revalidated {r['revalidated']} · \\${r['cost_usd']:.4f}")
            st.rerun()
        if day and st.button("Simulate morning review", width="stretch",
                             help="Plays the reviewer with the answer key: correct analyses are validated, "
                                  "wrong ones corrected. Validated analyses are what the cache reuses."):
            rv = t.simulate_review(day)
            st.toast(f"Validated {rv['validated']} · corrected {rv['corrected']}")
            st.rerun()
        if st.button("Publish runbook v2: rotate ISU credential", width="stretch",
                     help="A newer runbook version. Cached analyses that used v1 are no longer current, so "
                          "the next run revalidates them against v2 (freshness)."):
            doc = agent.knowledge.upsert(
                "runbook", "rotate isu credential",
                "1. Open the integration system user (ISU_*) security settings. 2. Generate a new OAuth "
                "refresh token (passwords are no longer used for ISUs since the policy change). 3. Store it "
                "in the integration's credential vault entry, not in the endpoint config. 4. Re-run the "
                "failed integration and confirm it completes.",
                title="Rotate an integration system user credential")
            st.toast(f"Runbook is now v{doc['version']}. Re-run the night to see revalidation.")
    if day:
        r = db.triage_runs.find_one({"day": day, "label": "full pipeline"}, sort=[("created_at", -1)]) or {}
        if r:
            st.caption(f"Last run of this night: {r['issues']} issues · LLM calls {r['llm_calls']} · reused "
                       f"{r['reused']} · revalidated {r.get('revalidated', 0)} · \\${r['cost_usd']:.4f} · "
                       f"{r['seconds']} s")

if not day:
    st.stop()

with right:
    if TS.current_issue_id():          # a card was opened: the troubleshooting page replaces the tabs
        TS.render(t, TS.current_issue_id(), SEV_COLOR, cost_line)
        st.stop()
    tabs = st.tabs(["Morning digest", "Issues", "Ask the assistant", "Accuracy & cost", "Live (near real time)",
                    "Knowledge"])

    # ------------------------------------------------------------- digest
    with tabs[0]:
        dg = t.digest(day)
        c = dg["counts"]
        m = st.columns(6)
        m[0].metric("Events", f"{c['events']:,}")
        m[1].metric("Warnings / errors", c["non_success"])
        m[2].metric("Filtered by rules", c["noise_filtered"], help="Events. No LLM: retries that succeeded, "
                    "zero-record deltas, no file on off-days, vendor maintenance.")
        m[3].metric("Issues analysed", c["issues"], help=f"The other {c['non_success'] - c['noise_filtered']} "
                    "events, grouped by integration + error signature.")
        m[4].metric("Noise (LLM)", dg["llm_noise_issues"], help=f"Issues the LLM judged noise "
                    f"({dg['llm_noise_events']} events) — e.g. reworded retries the rules don't recognise.")
        m[5].metric("Need a person", len(dg["real"]))
        st.caption(f"{c['non_success']} warnings/errors = **{c['noise_filtered']}** filtered by rules + "
                   f"**{c['non_success'] - c['noise_filtered']}** events in **{c['issues']}** issues → "
                   f"**{len(dg['real'])}** need a person · **{dg['llm_noise_issues']}** judged noise by the LLM")
        d0 = datetime.strptime(day, "%Y-%m-%d")
        tt = dg["totals"]
        st.caption(f":material/smart_toy: **Tonight's LLM use:** {tt['llm_calls']} calls · {tt['tokens']:,} tokens · "
                   f"\\${tt['cost_usd']:.4f}  ·  :material/recycling: **reused** {tt['reused']} validated analyses → "
                   f"saved {tt['saved_tokens']:,} tokens / \\${tt['saved_cost_usd']:.4f}  ·  the "
                   f"{c['noise_filtered']} rule-filtered events cost 0 tokens")
        st.markdown(f"#### Needs action — {d0:%A %d %b}")
        for r in dg["real"]:
            a = r["analysis"]
            sev = a.get("severity", "none")
            with st.container(border=True):
                st.markdown(f":{SEV_COLOR.get(sev, 'gray')}-badge[{sev}] **{r['integration']}** · "
                            f"`{r['code']}` × {r['count']} · {a.get('category')}"
                            + ("  :violet-badge[new since yesterday]" if r.get("new_since_yesterday") else "")
                            + (f"  :green-badge[reused · {r['status']}]" if r["cache"]["action"] == "reuse" else "")
                            + ("  :orange-badge[revalidated]" if r["cache"]["action"] == "revalidate" else ""))
                st.markdown(a.get("summary", ""))
                st.caption(f"**Cause:** {a.get('likely_cause', '')}  \n**Fix:** {a.get('fix', '')}"
                           + (f"  \n**Last confirmed:** {a['last_confirmed']}" if a.get("last_confirmed") else "")
                           + f"  \nConfidence {a.get('confidence', 0):.0%}")
                st.html(cost_line(r))
                if st.button("Troubleshoot", icon=":material/build:", key=f"ts_{r['_id']}",
                             help="Open this issue: run the fix, the details and every event message."):
                    TS.open_issue(r["_id"])
                    st.rerun()
        n_noise_ev = c["noise_filtered"] + dg["llm_noise_events"]
        with st.expander(f"Noise — no action: {n_noise_ev} events ({c['noise_filtered']} filtered by rules, "
                         f"{dg['llm_noise_events']} in {dg['llm_noise_issues']} issues the LLM judged noise)",
                         expanded=False):
            st.dataframe([{"category": r["category"], "filtered by rules (events)": r["rule_events"],
                           "judged noise by the LLM (issues)": r["llm_issues"],
                           "… (events)": r["llm_events"], "meaning": CATEGORIES.get(r["category"], "")}
                          for r in dg["noise_rows"]], hide_index=True, width="stretch")
            if dg["llm_noise"]:
                st.markdown("**Judged noise by the LLM** — wording the rules don't recognise")
                for i in dg["llm_noise"]:
                    c1, c2 = st.columns([5, 1], vertical_alignment="center")
                    c1.markdown(f"**{i['integration']}** · `{i['code']}` × {i['count']} · "
                                f"{i['analysis'].get('category')} — {i['samples'][0][:110]}")
                    if c2.button("Troubleshoot", icon=":material/build:", key=f"ts_{i['_id']}", width="stretch"):
                        TS.open_issue(i["_id"])
                        st.rerun()

    # ------------------------------------------------------------- issues
    with tabs[1]:
        incs = list(db.incidents.find({"day": day, "config": "full pipeline"}).sort("real_issue", -1))
        table = st.dataframe([{
            "integration": i["integration"], "code": i["code"], "events": i["count"],
            "verdict": "REAL" if i["real_issue"] else "noise", "category": i["analysis"].get("category"),
            "severity": i["analysis"].get("severity"), "confidence": i["analysis"].get("confidence"),
            "cache": i["cache"]["action"], "status": i["status"], "LLM calls": i.get("llm_calls", 0),
            "tokens": i.get("tokens", 0),
            "saved tokens": (i.get("baseline_tokens", 0) if i["cache"]["action"] == "reuse" else 0),
            "cost $": round(i["cost_usd"], 5),
            "answer key": "✓" if i.get("correct") else "✗", "signature": i["signature"][:70],
        } for i in incs], hide_index=True, width="stretch", key="inc_table",
            on_select="rerun", selection_mode="single-row")
        st.caption("Click a row (the box at its left edge) to see its details below. "
                   "cache — **no cache/miss**: analysed by the LLM · **reuse**: a validated analysis of the same "
                   "issue (same integration, direction, code, weekday/weekend) ≤ 7 days old, 0 tokens · "
                   "**revalidate**: older, or its runbook changed — the LLM checks it again. "
                   "Answer key = the synthetic data's ground truth (never shown to the LLM).")
        rows = (table.selection.rows if table is not None and table.selection else []) or []
        if rows and ss.get("inc_row_seen") != rows[0]:   # a row click drives the Details picker
            ss.inc_row_seen = rows[0]
            ss.inc_pick = rows[0]
        pick = st.selectbox("Details", range(len(incs)), format_func=lambda i: (
            f"{incs[i]['integration']} {incs[i]['code']} — {incs[i]['analysis'].get('summary', '')[:70]}"),
            key="inc_pick") if incs else None
        if pick is not None:
            i = incs[pick]
            st.json({"log lines": i["samples"], "analysis": i["analysis"], "cache": i["cache"],
                     "tokens": i["tokens"]}, expanded=1)
            with st.container(border=True):
                verdict = "REAL issue" if i["real_issue"] else "noise"
                st.markdown(f"**Reviewer** · current verdict: **{verdict}**"
                            + (f" · corrected by {i.get('corrected_by')}" if i.get("corrected") else ""))
                note = st.text_input("Reviewer note", key=f"note_{i['_id']}",
                                     value="Vendor confirmed the job-board feed was paused for the holiday; no file was due."
                                     if i["real_issue"] else "Confirmed real by the vendor; needs action.")
                c1, c2 = st.columns(2)
                if c1.button("Mark as noise" if i["real_issue"] else "Mark as real issue", key=f"fix_{i['_id']}",
                             type="primary", width="stretch",
                             help="Corrects this analysis. The correction is validated (the cache reuses it), "
                                  "and chat answers that used the old analysis are revalidated."):
                    t.correct_incident(i["_id"], not i["real_issue"], note, by="ops reviewer")
                    st.rerun()
                if i.get("corrected") and c2.button("Undo correction", key=f"undo_{i['_id']}", width="stretch"):
                    t.undo_correction(i["_id"])
                    st.rerun()

    # ------------------------------------------------------------- ask
    with tabs[2]:
        p1, p2 = st.columns([4, 1], vertical_alignment="bottom")
        preset = p1.selectbox("Preset question", PRESETS, index=None, placeholder="Pick a question…",
                              key="ops_preset")
        ask = p2.button("Ask preset", type="primary", disabled=preset is None, width="stretch")
        box = st.container(height=430, border=False)
        q = st.chat_input("Ask about last night's integrations…") or (preset if ask else None)
        if q:
            with st.spinner("Thinking…"):
                # The cached answer records which analyses it used; if any is re-analysed or
                # corrected, or the night's verdicts change, the answer is revalidated.
                answer = agent.chat(USER, q, guard_fields={"night": day},
                                    extra_layers=ops_layers(t, q, day), deps_current=ops_deps_current(t))
            ss.ops_messages.append({"q": q, "a": answer, "decision": agent.last_cache_decision,
                                    "context": [] if agent.last_cache_hit else agent.get_last_context(),
                                    "layers": list(agent.last_layers), "turn": agent.last_turn, "night": day})
        with box:
            for msg in ss.ops_messages:
                with st.chat_message("user"):
                    st.markdown(msg["q"])
                with st.chat_message("assistant"):
                    st.markdown(msg["a"])
                    turn = msg.get("turn") or {}
                    st.html(cp.decision_chip(msg["decision"]) +
                            f" <span class='why'>· {turn.get('tokens', 0):,} tokens · ${turn.get('cost_usd', 0):.5f} "
                            f"· night {msg['night']}</span>")
                    cp.render_sources_grouped(msg.get("context") or [], msg.get("layers"))
        st.caption("Answers are grounded in every analysis of the night (a plain query) plus related earlier "
                   "incidents and runbooks (hybrid search: vector + text + recency, reranked). Cached answers are scoped to the night (a guard field), "
                   "so yesterday's 'what failed overnight' is never served for today.")

    # ------------------------------------------------------------- accuracy & cost
    with tabs[3]:
        runs = nightly_runs(db)
        if runs:
            S = lambda k: sum(r.get(k) or 0 for r in runs)
            ns = S("non_success")
            acc_ev = sum((r.get("accuracy_events") or 0) * r["non_success"] for r in runs) / ns if ns else 0
            llm_n, llm_ok = S("issues_llm"), S("issues_llm_correct")
            k = st.columns(5)
            k[0].metric("Accuracy, every warning/error", f"{acc_ev:.1%}",
                        help=f"All {ns:,} warnings/errors of {len(runs)} nights, each graded against the answer key: "
                             "rule-filtered events and every event inside an analysed issue. First pass — before "
                             "any reviewer correction. Target: 80%.")
            k[1].metric("Issues the LLM analysed", f"{llm_ok}/{llm_n}" if llm_n else "—",
                        help="Issues analysed by the LLM on their night (not reused), verdict + category correct. "
                             "The fair measure of the model: a reused analysis was validated by a reviewer.")
            k[2].metric("Real problems missed", S("missed_events"),
                        help=f"Events of real problems (of {S('real_events')}) that were filtered or called noise.")
            k[3].metric("False alarms", S("false_alarm_events"), help="Noise events flagged as needing a person.")
            k[4].metric("Avg cost / night", f"${S('cost_usd') / len(runs):.4f}", help=f"Model: {agent.model_name}")
            df = pd.DataFrame([{
                "night": f"{r['day']} {datetime.strptime(r['day'], '%Y-%m-%d'):%a}",
                "warnings/errors": r["non_success"], "accuracy (events)": r.get("accuracy_events"),
                "issues": r["issues"],
                "LLM-analysed correct": f"{r.get('issues_llm_correct', '?')}/{r.get('issues_llm', '?')}",
                "reused correct": f"{r.get('issues_reused_correct', '?')}/{r.get('reused', '?')}",
                "real issues caught": f"{r.get('real_issues_caught', '?')}/{r.get('real_issues', '?')}",
                "missed (events)": r.get("missed_events"), "false alarms (events)": r.get("false_alarm_events"),
                "cost $": round(r["cost_usd"], 4)} for r in runs])
            st.line_chart(df.set_index("night")[["accuracy (events)"]].assign(target=0.8),
                          color=["#00ED64", "#ffb703"], height=180)
            st.dataframe(df, hide_index=True, width="stretch",
                         column_config={"accuracy (events)": st.column_config.NumberColumn(format="percent")})
            st.caption("Each night's first (nightly) run. The answer key is the synthetic data's ground truth and is "
                       "never shown to the LLM; the simulated reviewer uses it to validate or correct each morning, so "
                       "reused analyses are correct by construction — judge the model by the LLM-analysed column.")
        lad = db.ladder_runs.find_one(sort=[("created_at", -1)])
        if lad:
            nights = lad.get("days") or [lad["day"]]
            ns0 = lad["rows"][0]["non_success"]
            st.markdown(f"**Cost / accuracy ladder** — {'night ' + nights[0] if len(nights) == 1 else f'{len(nights)} nights'}"
                        f" · every configuration graded on the same **{ns0} warnings/errors** · {agent.model_name}")
            st.dataframe([{
                "configuration": r["label"], "accuracy": r.get("accuracy_events"),
                "real problems missed": r.get("missed_events"), "false alarms": r.get("false_alarm_events"),
                "LLM calls / night": round((r.get("llm_calls") or 0) / (r.get("nights") or 1)),
                "$ / day": round(r.get("cost_per_day_usd") or 0, 4),
                "$ / month": round((r.get("cost_per_day_usd") or 0) * 30, 2),
            } for r in lad["rows"]], hide_index=True, width="stretch",
                column_config={"accuracy": st.column_config.NumberColumn(format="percent")})
            st.caption("Each step keeps the previous ones; every row runs on the whole night (no sampling). Missed and "
                       "false alarms count events. LLM list prices, USD; the MongoDB cluster is billed separately "
                       "(per hour, not per query). Context's main value is the quality of the cause and fix "
                       "(right runbook, last confirmed), which this verdict-level grading doesn't measure.")

    # ------------------------------------------------------------- live
    with tabs[4]:
        live = get_live(t)
        st.caption("Today's events, triaged **as they arrive**: a MongoDB **change stream** on `integration_runs` "
                   "delivers each new warning/error to a worker, which runs the overnight steps per event, cheapest "
                   "first — noise rule → group into today's open issue → validated analysis from the cache (\\$0) → "
                   "the LLM only for an issue it hasn't seen.")
        b1, b2, b3 = st.columns(3)
        if b1.button(f"Start live feed (~{FEED_SECONDS} s)", type="primary", width="stretch",
                     disabled=live.running(), key="live_start",
                     help="Clears today's live data, opens the change stream, then a simulated feed writes "
                          "today's events: successes, noise, two problems validated last night and one new one."):
            live.start(reset=True)
            st.rerun()
        if b2.button("Stop", width="stretch", disabled=not live.running(), key="live_stop"):
            live.stop()
            st.rerun()
        if b3.button("Clear live data", width="stretch", disabled=live.running(), key="live_clear"):
            live.reset()
            st.rerun()

        @st.fragment(run_every=1.0 if live.running() else None)
        def live_panel():
            s = live.state()
            running = live.running()
            m = st.columns(6)
            m[0].metric("Events today", s.get("events", 0))
            m[1].metric("Warnings / errors", s.get("warnings", 0))
            m[2].metric("Filtered by rules", s.get("filtered", 0))
            m[3].metric("Grouped", s.get("grouped", 0), help="Same signature as an issue already open today: "
                        "count + 1, no LLM.")
            m[4].metric("Reused (\\$0)", s.get("reused", 0))
            m[5].metric("LLM calls", s.get("llm_calls", 0))
            incs = live.incidents()
            if running:
                st.caption(":material/sensors: **Watching** `integration_runs` …")
            elif not incs and not s:
                st.info("Press **Start live feed**.")
            for i in incs:
                a = i["analysis"]
                sev = a.get("severity", "none")
                with st.container(border=True):
                    st.markdown(f":{SEV_COLOR.get(sev, 'gray')}-badge[{sev}] **{i['integration']}** · `{i['code']}` × "
                                f"{i['count']} · {'REAL' if i['real_issue'] else 'noise'} · {a.get('category')} · "
                                f"verdict **{i.get('latency_s', '?')} s** after the event")
                    st.caption(a.get("summary", ""))
                    st.html(cost_line(i).replace("analysed tonight", "analysed now"))
            log = live.log()
            if log:
                with st.expander(f"Event stream — last {len(log)} warnings/errors, newest first", expanded=False):
                    st.dataframe([{"time": e["at"].strftime("%H:%M:%S"), "integration": e["integration"],
                                   "code": e["code"], "step": e["step"], "detail": e.get("detail", ""),
                                   "LLM calls": e.get("llm_calls", 0)} for e in log],
                                 hide_index=True, width="stretch")
            if s and not running and ss.get("live_was_running"):
                ss.live_was_running = False
                st.rerun()          # refresh the buttons once the feed is over
            ss.live_was_running = running

        live_panel()
        st.caption("The worker stores the stream's resume token in `live_state`, so a restarted worker continues "
                   "after the last event it processed. Live analyses are `incidents` with `config: \"live\"`.")

    # ------------------------------------------------------------- knowledge
    with tabs[5]:
        kn = agent.knowledge
        props = kn.proposed()
        if props:
            st.markdown(f"**Proposed by the LLM — {len(props)} waiting for approval**")
            for p in props:
                c1, c2, c3 = st.columns([4, 1, 1], vertical_alignment="center")
                c1.markdown(f"`{p['kind']}` **{p['key']}** — {p['text']}")
                if c2.button("Approve", key=f"ap_{p['_id']}", type="primary"):
                    kn.approve(p["_id"], by="ops reviewer")
                    st.rerun()
                if c3.button("Reject", key=f"rj_{p['_id']}"):
                    kn.reject(p["_id"], by="ops reviewer")
                    st.rerun()
        rows = kn.list()
        st.dataframe([{"kind": d["kind"], "key": d["key"], "version": d.get("version"), "status": d["status"],
                       "updated": d["updated_at"].strftime("%Y-%m-%d %H:%M"), "text": d["text"][:110]}
                      for d in rows], hide_index=True, width="stretch")
        st.caption("Shared, versioned knowledge in MongoDB (`knowledge`): the category taxonomy (terms), "
                   "runbooks, known issues and guidelines. The team curates it; the LLM can propose new "
                   "taxonomy terms when nothing fits, and a person approves them.")

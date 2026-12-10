"""Troubleshooting page for one issue (opened from a Morning digest card).

Top: the card (verdict, cause, fix, cost). Then a **Run the fix** action (a demo stub: it records
the request in `fix_actions`, nothing is executed), the details the analysis was built on
(schedule and owner, 7-day run history, runbooks used, earlier nights of the same issue, the
analysis JSON) and every event message of the issue, each in an expander with the full event.
"""

from __future__ import annotations

from datetime import datetime, timezone

import streamlit as st
from bson import ObjectId


# category → the action a "Run the fix" button would launch (demo: recorded, not executed)
FIX_ACTIONS = {
    "authentication": ("Rotate the ISU credential and re-run", ":material/key:"),
    "data_validation": ("Reprocess the failed rows", ":material/replay:"),
    "missing_required_field": ("Reprocess the failed rows", ":material/replay:"),
    "duplicate_record": ("Re-run with update-on-match", ":material/sync:"),
    "file_format_change": ("Open a mapping change for the inbound file", ":material/table_edit:"),
    "missing_file": ("Ask the vendor to resend the file", ":material/forward_to_inbox:"),
    "permissions": ("Request SFTP write permission from the vendor", ":material/lock_open:"),
    "certificate": ("Open a certificate renewal ticket", ":material/verified_user:"),
    "connectivity": ("Re-run the integration", ":material/play_arrow:"),
}
HIDDEN = {"_id", "_truth", "_planted", "signature"}   # the answer key is never shown


def open_issue(inc_id) -> None:
    st.session_state.detail = str(inc_id)
    st.query_params["incident"] = str(inc_id)


def close_issue() -> None:
    st.session_state.detail = None
    st.query_params.pop("incident", None)


def current_issue_id():
    return st.session_state.get("detail") or st.query_params.get("incident")


def render(t, inc_id: str, sev_color: dict, cost_line) -> None:
    db = t.db
    try:
        inc = t.inc.find_one({"_id": ObjectId(inc_id)})
    except Exception:  # noqa: BLE001 - a bad id in the URL
        inc = None
    if st.button("Back to the morning digest", icon=":material/arrow_back:", key="detail_back"):
        close_issue()
        st.rerun()
    if inc is None:
        st.info("This issue no longer exists (the data was regenerated).")
        return
    a = inc.get("analysis") or {}
    integ = db.integrations.find_one({"_id": inc["integration"]}) or {}
    sev = a.get("severity", "none")

    # ------------------------------------------------------------- the card
    with st.container(border=True):
        st.markdown(f"### {inc['integration']} · `{inc['code']}` × {inc['count']}")
        st.markdown(f":{sev_color.get(sev, 'gray')}-badge[{sev}] "
                    f"{'**REAL issue — needs action**' if inc['real_issue'] else '**noise — no action**'} · "
                    f"{a.get('category')} · night of {inc['day']} · {integ.get('name', '')}"
                    + (f"  :green-badge[reused · {inc['status']}]" if inc["cache"]["action"] == "reuse" else "")
                    + ("  :orange-badge[corrected by a reviewer]" if inc.get("corrected") else ""))
        st.markdown(a.get("summary", ""))
        st.caption(f"**Cause:** {a.get('likely_cause', '')}  \n**Fix:** {a.get('fix', '')}"
                   + (f"  \n**Last confirmed:** {a['last_confirmed']}" if a.get("last_confirmed") else "")
                   + f"  \nConfidence {a.get('confidence', 0):.0%}")
        st.html(cost_line(inc))

    # ---------------------------------------------------------- run the fix
    label, icon = FIX_ACTIONS.get(a.get("category"), ("Re-run the integration", ":material/play_arrow:"))
    c1, c2 = st.columns([2, 3], vertical_alignment="center")
    if c1.button(f"Run the fix: {label}", icon=icon, type="primary", width="stretch", key="run_fix",
                 disabled=not inc["real_issue"],
                 help="Demo only: records the request in MongoDB (fix_actions); nothing is executed."):
        db.fix_actions.insert_one({"incident_id": inc["_id"], "integration": inc["integration"],
                                   "code": inc["code"], "day": inc["day"], "action": label,
                                   "requested_by": "ops reviewer", "requested_at": datetime.now(timezone.utc),
                                   "status": "requested (demo — not executed)"})
        st.toast(f"Requested: {label} for {inc['integration']} (demo — nothing was run).")
    reqs = list(db.fix_actions.find({"incident_id": inc["_id"]}).sort("requested_at", -1).limit(3))
    c2.caption("  \n".join(f":material/schedule: {r['requested_at']:%H:%M:%S} UTC — {r['action']} — "
                           f"{r['status']}" for r in reqs) or "Demo action: records the request, runs nothing. "
               "In production this would call the integration platform (e.g. launch the integration or a "
               "reprocess) and the result would be written back here.")

    # ------------------------------------------------------------- details
    st.markdown("#### Details")
    d1, d2 = st.columns(2)
    with d1:
        st.markdown(f"**Integration:** {integ.get('name', inc['integration'])}  \n"
                    f"**Type / direction:** {integ.get('type')} · {integ.get('direction')}  \n"
                    f"**Schedule:** {integ.get('schedule')} · **Owner:** {integ.get('owner')}  \n"
                    f"**First / last event:** {_hm(inc, 'first')} – {_hm(inc, 'last')} UTC")
        st.markdown("**Run history, last 7 days** (code × count)")
        st.caption(t.run_history(inc["integration"], inc["day"]).replace("; ", "  \n") or "none")
    with d2:
        kn = list(t.agent.knowledge.col.find({"_id": {"$in": inc.get("knowledge_used") or []}}))
        st.markdown("**Runbooks and guidelines this analysis used**")
        for k in kn:
            with st.expander(f"{k['kind']} · {k['title']} · v{k.get('version')}"):
                st.markdown(k["text"])
        if not kn:
            st.caption("None above the relevance cutoff" if "knowledge_used" in inc else "—")
        past = list(t.inc.find({"integration": inc["integration"], "signature": inc["signature"],
                                "day": {"$lt": inc["day"]}, "config": "full pipeline"},
                               {"day": 1, "status": 1, "count": 1, "analysis.fix": 1, "corrected": 1})
                    .sort("day", -1).limit(5))
        st.markdown("**Earlier nights with the same issue**")
        st.caption("  \n".join(f"{p['day']} · ×{p['count']} · {p['status']}"
                               + (" · corrected" if p.get("corrected") else "") for p in past)
                   or "First time seen.")
    with st.expander("Analysis JSON and cache decision"):
        st.json({"analysis": a, "cache": inc["cache"], "tokens": inc.get("tokens"),
                 "cost_usd": inc.get("cost_usd"), "model": inc.get("model")}, expanded=2)

    # --------------------------------------------------------------- events
    evs = list(db.integration_runs.find(          # the signature was stored when each event was written
        {"day": inc["day"], "integration": inc["integration"], "code": inc["code"], "signature": inc["signature"],
         "status": {"$ne": "Completed"}}).sort("ts", 1))
    st.markdown(f"#### Event messages — {len(evs)}")
    st.caption("Every event grouped into this issue, oldest first. Expand one for the full message and event.")
    for e in evs:
        with st.expander(f"{e['ts']:%H:%M:%S} · {e['status']} · {e['code']} · {e['message'][:90]}"
                         + ("…" if len(e["message"]) > 90 else "")):
            st.code(e["message"], language=None, wrap_lines=True)
            st.json({k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in e.items()
                     if k not in HIDDEN}, expanded=True)


def _hm(inc: dict, which: str) -> str:
    v = inc.get(f"{which}_ts")
    return v.strftime("%H:%M") if isinstance(v, datetime) else "—"

"""Build the architecture slides (HTML → PNG with Chrome, and an editable PowerPoint) from one layout.

    uv run python docs/slides/make_architecture_slides.py      # writes *.html + architecture-slides.pptx
    # PNGs: open each HTML at 1920×1080 (the script prints a headless-Chrome command)

Slides (in order): use-case, swimlane, connection-points, mongodb-objects, configuration.
Units are pixels of a 1920×1080 slide (1 px = 0.5 pt in PowerPoint).
"""

from __future__ import annotations

import html
from pathlib import Path

OUT = Path(__file__).parent
BG, WHITE, BODY, MUTED, FAINT = "001E2B", "FFFFFF", "DBE8EF", "9FC3D4", "7FA8BC"
GREEN, CYAN, PURPLE, AMBER, GREY = "00ED64", "48CAE4", "C9A2F2", "FFB703", "9FB7C3"
F_ATLAS, F_APP, F_LLM, F_PEOPLE, F_SRC, F_CARD = "032E28", "05303F", "1A1F45", "1C2A22", "0A2A38", "033345"
B_ATLAS, B_APP, B_LLM, B_PEOPLE, B_SRC, B_CARD = "00ED64", "00B4D8", "B07CE8", "FFB703", "3D4F58", "0A3A4C"


def R(t, size=17, color=BODY, bold=False, mono=False):
    return (t, size, color, bold, mono)


def box(x, y, w, h, paras=(), fill=F_CARD, border=B_CARD, pad=14, valign="top", radius=12, bw=2, align="left"):
    return {"t": "box", "x": x, "y": y, "w": w, "h": h, "paras": list(paras), "fill": fill, "border": border,
            "pad": pad, "valign": valign, "radius": radius, "bw": bw, "align": align}


def text(x, y, w, h, paras, valign="top", align="left"):
    return box(x, y, w, h, paras, fill=None, border=None, pad=0, valign=valign, align=align)


def arrow(*pts, color=FAINT, width=2.5):
    return {"t": "arrow", "pts": list(pts), "color": color, "width": width}


def badge(x, y, n, fill=CYAN):
    return {"t": "badge", "x": x, "y": y, "d": 30, "n": str(n), "fill": fill}


def title(green, white, sub):
    return [text(848, 6, 1000, 34, [[R("Reference architecture — not for production · unsupported", 24, AMBER)]],
                 align="right"),   # 24 px = 12 pt
            text(72, 40, 1780, 64, [[R(green, 44, GREEN, True), R(white, 44, WHITE, True)]]),
            text(72, 106, 1780, 40, [[R(sub, 22, MUTED)]])]


def bullets(items, size=18, color=BODY):
    return [[R("›  ", size, FAINT), R(i, size, color)] for i in items]


# ============================================================== 1. use case
def use_case():
    el = title("The use case", " — from ~70,000 integration events a month to a short morning list",
               "Integration Ops Assistant: finds the few real problems in overnight integration logs, explains them, "
               "and gets cheaper as the team validates answers")
    el.append(box(72, 170, 420, 820, [[R("THE PROBLEM", 15, AMBER, True)], [R("What the team asked for", 26, WHITE, True)]]
                  + bullets(["~50 HR-system integrations (payroll, benefits, banks, vendors) run overnight",
                             "~2,300 events a night — ~70,000 a month",
                             "Most warnings are noise, but not always: the same “No file found” is noise on a weekend "
                             "for a weekday feed, and a missing file on a daily feed",
                             "At least 80% accuracy",
                             "Less mental load on the support team",
                             "A cost per day they can see and control",
                             "Closer to real time is a bonus"]), fill=F_PEOPLE, border=B_PEOPLE, pad=24))
    el.append(box(530, 170, 410, 120, [[R("SOURCE", 14, GREY, True)], [R("Integration platform", 24, WHITE, True)],
                                       [R("Runs the integrations; writes each run's event", 17)]],
                  fill=F_SRC, border=B_SRC, pad=16))
    el.append(box(980, 170, 410, 120, [[R("PEOPLE", 14, AMBER, True)], [R("Integrations support team", 24, WHITE, True)],
                                       [R("Reads, fixes, validates or corrects", 17)]],
                  fill=F_PEOPLE, border=B_PEOPLE, pad=16))
    el.append(box(530, 330, 860, 270, [[R("MONGODB ATLAS — THE CONTEXT LAYER (ON AZURE)", 15, GREEN, True)]],
                  fill=F_ATLAS, border=B_ATLAS, pad=18))
    chips = ["Events + schedules", "Past analyses", "Runbooks + taxonomy (versioned)",
             "Reusable LLM answers", "Token + cost ledger", "Chat memory"]
    for k, c in enumerate(chips):
        el.append(box(552 + (k % 3) * 276, 375 + (k // 3) * 66, 262, 54, [[R(c, 17, WHITE, True)]],
                      fill="02402F", border="0E6B4A", pad=10, valign="middle", align="center", radius=8, bw=1))
    el.append(text(552, 520, 820, 70, [[R("Searched, embedded, reranked, aggregated and streamed where the data lives — "
                                         "one copy of the data", 18, BODY)]]))
    el.append(box(530, 640, 560, 130, [[R("ASSISTANT (APPLICATION)", 14, CYAN, True)],
                                       [R("Rules → group → reuse → context → LLM only when needed", 21, WHITE, True)],
                                       [R("Orchestrates; keeps no state of its own", 16, MUTED)]],
                  fill=F_APP, border=B_APP, pad=16))
    el.append(box(1120, 640, 270, 130, [[R("LLM", 14, PURPLE, True)], [R("Approved model", 21, WHITE, True)],
                                        [R("Once per new issue", 16, MUTED)]], fill=F_LLM, border=B_LLM, pad=16))
    outs = [("8 am digest", "the few cards that need a person (app; optional email)"),
            ("Troubleshoot", "evidence, runbook used, “Run the fix”"),
            ("Ask the assistant", "answers that change when the facts do"),
            ("Live", "new failures triaged in seconds")]
    for k, (h, d) in enumerate(outs):
        el.append(box(530 + k * 220, 810, 200, 180, [[R(h, 20, WHITE, True)], [R(d, 16, BODY)]],
                      fill=F_CARD, border=B_CARD, pad=14))
    el += [arrow((735, 290), (735, 330)), arrow((1185, 290), (1185, 330)),
           arrow((760, 600), (760, 640)), arrow((860, 640), (860, 600)),
           arrow((1090, 690), (1120, 690)), arrow((1120, 730), (1090, 730)),
           arrow((810, 770), (810, 810))]
    el.append(text(1200, 298, 190, 30, [[R("validations, corrections", 14, AMBER)]]))
    el.append(box(1428, 170, 420, 820, [[R("OUTCOMES", 15, GREEN, True)], [R("Measured on synthetic data", 26, WHITE, True)],
                                        [R("Less mental load", 20, GREEN, True)],
                                        [R("~2,300 events → ~9 cards a morning, each with cause and fix", 18)],
                                        [R("Answers you can trust", 20, GREEN, True)],
                                        [R("Above the 80% target, graded against an answer key; improves as the team "
                                           "reviews; re-checked when a runbook or a reviewer changes the facts", 18)],
                                        [R("Cost per day", 20, GREEN, True)],
                                        [R("≈ $0.003 a night with gpt-4o-mini: noise never reaches the LLM, each "
                                           "problem is paid for once", 18)],
                                        [R("Near real time", 20, GREEN, True)],
                                        [R("Known issue: 0.1–0.2 s · new issue: 2–3 s", 18)]],
                  fill=F_ATLAS, border=B_ATLAS, pad=24))
    el.append(text(72, 1030, 1780, 30, [[R("Numbers from the synthetic data and validation in VALIDATION.md; real logs need "
                                           "their own labelled sample.", 16, FAINT)]]))
    return el


# ======================================================= 2. connection points
CONN = [
    ("Ingest an event", "ingest.prepare",
     "Document insert; normalized message stored once (MQL has regex match, not replace)", "integration_runs"),
    ("Filter noise, group issues", "Triage.issues_pipeline",
     "One aggregation: $facet · $lookup schedule · $switch + $regexMatch rules · $group · $firstN",
     "integration_runs · integrations"),
    ("Reuse an earlier answer", "MemoryStore.cache_decide",
     "Indexed exact lookup, then $vectorSearch pre-filtered on scope, status and freshness (as_of)", "semantic_cache"),
    ("Gather context", "Triage.context_block",
     "$rankFusion ($vectorSearch + $search + recency) → $rerank · Automated Embedding · 7-day history aggregation",
     "incidents · knowledge"),
    ("Call the LLM", "LedgerCallback",
     "Each call written as it ends: provider-reported tokens, list-price cost", "token_ledger · turns"),
    ("Store the analysis", "Triage._store_incident",
     "Upsert with a $jsonSchema validator; revision counters with $inc", "incidents · nights"),
    ("Curate runbooks + taxonomy", "KnowledgeStore.upsert / approve",
     "Multi-document transaction + unique partial index (one latest version)", "knowledge"),
    ("Chat", "MemoryAgent.chat",
     "LangGraph MongoDBSaver checkpoints (TTL) · dependency check = $in on revisions · hybrid search",
     "conversation_checkpoints"),
    ("Near real time", "LiveRunner",
     "Change stream with a server-side $match + resume token · find_one_and_update ($inc, $push/$slice)",
     "integration_runs · live_state"),
    ("Digest, accuracy, cost", "Triage.digest · nightly_runs · Ledger.cost_per_day",
     "Aggregations on the same collections · TTL indexes expire old answers and chats",
     "incidents · triage_runs · token_ledger"),
]


def connection_points():
    el = title("Connection points", " — what the application asks MongoDB to do",
               "The app owns the sequence and the team's rules; every read, search, computation and write below runs in "
               "MongoDB Atlas. Details: ARCHITECTURE.md")
    el.append(text(90, 158, 500, 24, [[R("APPLICATION STEP  ·  CODE", 14, CYAN, True)]]))
    el.append(text(688, 158, 760, 24, [[R("MONGODB ATLAS DOES", 14, GREEN, True)]]))
    el.append(text(1480, 158, 360, 24, [[R("COLLECTIONS", 14, GREEN, True)]]))
    y, h, gap = 188, 76, 8
    for k, (step, code, mdb, coll) in enumerate(CONN):
        yy = y + k * (h + gap)
        el.append(badge(72, yy + 23, k + 1))
        el.append(box(112, yy, 480, h, [[R(step, 19, WHITE, True)], [R(code, 15, CYAN, False, True)]],
                      fill=F_APP, border=B_APP, pad=12, valign="middle", bw=1.5))
        el.append(arrow((596, yy + h / 2), (664, yy + h / 2), color=GREEN))
        el.append(box(668, yy, 1180, h, [], fill=F_ATLAS, border=B_ATLAS, pad=12, bw=1.5))
        el.append(text(688, yy + 8, 770, h - 16, [[R(mdb, 18, BODY)]], valign="middle"))
        el.append(text(1480, yy + 8, 350, h - 16, [[R(coll, 15, GREEN, False, True)]], valign="middle"))
    el.append(text(72, 1036, 1780, 30, [[R("Application code by design: the normalized message, the rules' definitions, "
                                           "the cache reuse rules, the prompt, the screens.", 16, FAINT)]]))
    return el


# ================================================================ 3. swimlane
LANES = [("Integration platform", "runs the integrations", B_SRC, F_SRC, GREY, 210, 120),
         ("MongoDB Atlas", "remembers and computes", B_ATLAS, F_ATLAS, GREEN, 338, 236),
         ("Assistant (app)", "orchestrates", B_APP, F_APP, CYAN, 582, 124),
         ("LLM", "reasons, when needed", B_LLM, F_LLM, PURPLE, 714, 112),
         ("Support team", "decides", B_PEOPLE, F_PEOPLE, AMBER, 834, 150)]
COLS = ["Overnight runs\n01:00–05:30", "Triage: filter + group\n~06:00", "Triage: new issues",
        "Morning digest\n08:00", "Review + fix", "During the day"]
X0, CW = 300, 258
STEPS = [  # (n, lane, col, slot 0/1 (Atlas only), text)
    (1, 0, 0, 0, "Integrations run; each run writes an event"),
    (2, 1, 0, 0, "integration_runs ← event + normalized message"),
    (3, 2, 1, 0, "Nightly job starts for last night"),
    (4, 1, 1, 0, "One aggregation: noise rules + grouping → ~14 issues"),
    (5, 1, 2, 0, "Reuse? $vectorSearch: validated, same issue, ≤ 7 days → $0"),
    (6, 1, 2, 1, "Context: $rankFusion + $rerank on incidents + runbooks"),
    (7, 2, 2, 0, "Prompt only for new or changed issues"),
    (8, 3, 2, 0, "JSON verdict: real or noise, category, cause, fix"),
    (9, 1, 3, 0, "Store analyses (schema-validated) + cost"),
    (10, 1, 3, 1, "Digest = aggregation (optional email: Atlas Trigger)"),
    (11, 4, 3, 0, "Read ~9 cards in the app or email"),
    (12, 4, 4, 0, "Troubleshoot: evidence, runbook; Run the fix; validate or correct"),
    (13, 0, 4, 0, "Fix runs: re-run, reprocess (demo: recorded only)"),
    (14, 1, 4, 0, "Validated / corrected, rev +1 → reused next night"),
    (15, 4, 5, 0, "Ask: “What failed overnight?”"),
    (16, 2, 5, 0, "Chat: layered context; reuse a still-current answer"),
    (17, 1, 5, 0, "Change stream: new failures triaged in seconds"),
    (18, 3, 5, 0, "Only new questions and new issues"),
]
FLOW = [(1, 2), (2, 4), (3, 4), (4, 5), (5, 6), (6, 7), (7, 8), (8, 9), (9, 10), (10, 11), (11, 12),
        (12, 13, ("gl", 0)), (12, 14), (15, 16, ("gl", 0)), (16, 18, ("v", 0.35)), (17, 16, ("v", 0.8))]


def _step_rect(lane, col, slot):
    _, _, _, _, _, ly, lh = LANES[lane]
    x = X0 + col * CW + 10
    if lane == 1:
        bh = (lh - 30) / 2
        return x, ly + 10 + slot * (bh + 10), CW - 20, bh
    return x, ly + 10, CW - 20, lh - 20


def swimlane():
    el = title("One night and the next morning", " — who does what, in order",
               "Swim lanes by owner; time runs left to right. Every hand-off between the app and the data goes "
               "through MongoDB.")
    for k, c in enumerate(COLS):
        head, _, when = c.partition("\n")
        el.append(text(X0 + k * CW + 10, 156, CW - 20, 48,
                       [[R(head, 16, WHITE, True)]] + ([[R(when, 14, FAINT)]] if when else [])))
    for name, role, bc, fc, tc, ly, lh in LANES:
        el.append(box(72, ly, 1776, lh, [], fill="02212E", border="0F3A4A", radius=10, bw=1, pad=0))
        el.append(box(72, ly, 214, lh, [[R(name, 19, tc, True)], [R(role, 15, MUTED)]], fill=fc, border=bc,
                      radius=10, bw=1.5, pad=14, valign="middle"))
    rects = {}
    for n, lane, col, slot, t in STEPS:
        x, y, w, h = _step_rect(lane, col, slot)
        rects[n] = (x, y, w, h)
        el.append(box(x, y, w, h, [[R(t, 15, WHITE)]], fill=LANES[lane][3], border=LANES[lane][2], radius=8, bw=1.2,
                      pad=10, valign="middle"))
        el.append(badge(x - 6, y - 8, n, fill=LANES[lane][4]))
    for a, b, *mode in FLOW:
        ax, ay, aw, ah = rects[a]
        bx, by, bw_, bh = rects[b]
        kind, val = mode[0] if mode else ("auto", 0.62)
        if kind == "gl":                        # out of the left edge, up the left gutter, into the left edge
            gx = bx - 10
            sy = ay + 18
            el.append(arrow((ax, sy), (gx, sy), (gx, by + bh / 2), (bx, by + bh / 2)))
        elif abs(ax - bx) < 1:                  # same column: vertical
            fx = ax + aw * (val if kind == "v" else 0.62)
            el.append(arrow((fx, ay + ah), (fx, by)) if by > ay else arrow((fx, ay), (fx, by + bh)))
        else:                                   # next column: right edge → gutter → left edge
            gx = bx - 10
            el.append(arrow((ax + aw, ay + ah / 2), (gx, ay + ah / 2), (gx, by + bh / 2), (bx, by + bh / 2)))
    el.append(text(72, 1000, 1780, 60, [[R("Times are typical. Steps 5–8 repeat per issue; a reused answer (5) skips 6–8. "
                                           "Validated answers (14) are what step 5 reuses the next night — the system gets "
                                           "cheaper as the team reviews.", 16, FAINT)]]))
    return el


# ============================================================ 4. configuration
CONFIG = [
    ("Environment (.env)", ".env.example",
     "MONGODB_URI, OPS_DB_NAME · LLM_PROVIDER (openai | gateway | azure_openai), LLM_MODEL, LLM_API_KEY, "
     "LLM_BASE_URL, LLM_API_KEY_HEADER · AZURE_OPENAI_*"),
    ("LLM providers", "context_layer/llm.py", "OpenAI, any OpenAI-compatible gateway (e.g. API Management), Azure OpenAI "
                                              "(key or Microsoft Entra ID)"),
    ("Triage prompt", "integration_ops/triage.py · SYSTEM_PROMPT",
     "Noise policy, taxonomy (pick or propose), freshness rules, evidence only, severity, JSON output"),
    ("Chat persona + presets", "integration_ops/run.py · PERSONA  ·  app.py · PRESETS",
     "How the assistant answers; the preset questions in the app"),
    ("Noise rules", "integration_ops/triage.py · NOISE_RULES",
     "Team policy as MQL ($switch): retry succeeded, empty delta, no file on an off-day, maintenance"),
    ("Normalized message", "integration_ops/ingest.py · _SIG_RULES",
     "Regexes that strip IDs, numbers, dates, hosts, file names — adapt to your log formats"),
    ("Reuse rules + thresholds", "triage.py · TriageConfig, _guards, analyse  ·  run.py · make_agent",
     "Overnight: validated only, ≤ 7 days, guard fields, vector score 0.84 / 0.80 · chat: 0.74 / 0.72 · knowledge "
     "relevance (rerank) ≥ 0.40 (RELEVANT)"),
    ("Retrieval + models", "context_layer/config.py · MemoryConfig",
     "embedding_model voyage-4, rerank_model rerank-2.5, fusion_weights, layer_budgets, TTLs (cache 14 d, chat 90 d)"),
    ("Taxonomy, runbooks, guidelines", "integration_ops/data.py · CATEGORIES, SEED_KNOWLEDGE",
     "Seed content; at run time it lives in the knowledge collection (versioned, approve/reject in the app)"),
    ("Analysis shape", "integration_ops/triage.py · INCIDENT_SCHEMA", "$jsonSchema the database enforces on every analysis"),
    ("Fix actions, prices", "troubleshoot.py · FIX_ACTIONS  ·  context_layer/ledger.py · PRICES",
     "“Run the fix” per category (a stub) · list prices per 1M tokens (edit for your contract)"),
    ("Data + evaluation", "integration_ops/data.py · TEMPLATES, PLANTED  ·  run.py · LADDER",
     "Synthetic events + answer key (replace with your events and a labelled sample) · ladder configurations"),
]


def configuration():
    el = title("Where to change things", " — the configuration map",
               "Everything domain-specific is in a few named places; the MongoDB plumbing doesn't change when you adapt "
               "the rules to your logs.")
    el.append(text(90, 158, 400, 24, [[R("WHAT", 14, CYAN, True)]]))
    el.append(text(496, 158, 600, 24, [[R("WHERE", 14, CYAN, True)]]))
    el.append(text(1140, 158, 700, 24, [[R("WHAT'S THERE", 14, CYAN, True)]]))
    y, h, gap = 186, 64, 7
    for k, (what, where, desc) in enumerate(CONFIG):
        yy = y + k * (h + gap)
        el.append(box(72, yy, 1776, h, [], fill=F_CARD, border=B_CARD, radius=10, bw=1))
        el.append(text(90, yy + 6, 390, h - 12, [[R(what, 18, WHITE, True)]], valign="middle"))
        el.append(text(496, yy + 6, 620, h - 12, [[R(where, 15, GREEN, False, True)]], valign="middle"))
        el.append(text(1140, yy + 6, 690, h - 12, [[R(desc, 15, BODY)]], valign="middle"))
    el.append(text(72, 1040, 1780, 30, [[R("Full list with defaults: CONFIGURATION.md.", 16, FAINT)]]))
    return el


# ======================================================== 5. MongoDB objects
OBJECTS = [  # (collections, holds, indexes, search / vector search, also)
    ("integrations", "Integration catalog: schedule, owner, direction", "—", "—", "joined by $lookup"),
    ("integration_runs", "Every event: status, code, message, normalized message (signature), answer key",
     "day + status · integration + ts · day + integration + signature", "—", "change stream (live mode)"),
    ("incidents", "One analysis per issue per night: LLM JSON, status, rev, tokens, cost, grading",
     "day + integration · run_id",
     "incidents_vector_index — autoEmbed voyage-4; filters integration, status, real_issue, code\n"
     "incidents_text_index — Atlas Search on text", "$jsonSchema validator"),
    ("knowledge", "Runbooks, known issues, guidelines, taxonomy terms — versioned",
     "kind + key + version · status + created_at · one_latest_per_key (unique, partial: is_latest)",
     "knowledge_vector_index — autoEmbed; filters kind, status, is_latest\nknowledge_text_index — Atlas Search",
     "written in transactions"),
    ("semantic_cache", "Reusable LLM answers: status, guard fields, as_of, dependencies",
     "TTL created_at (14 d) · user_id + norm · scope + norm",
     "semantic_cache_vector_index — autoEmbed on the question; filters user_id, scope, status, as_of", "—"),
    ("token_ledger · turns", "Every LLM call (tokens, cost) · every analysed issue or chat turn",
     "turn_id + call_index · created_at · day + agent · user_id + created_at", "—", "cost per day = aggregation"),
    ("triage_runs · ladder_runs · nights · validation_runs",
     "Nightly run totals · cost/accuracy ladder · night revision (rev) · validation results", "—", "—",
     "small; read by aggregation"),
    ("conversation_checkpoints · conversation_writes", "Chat history (LangGraph MongoDBSaver)",
     "thread + checkpoint (unique) · TTL created_at (90 d)", "—", "created by MongoDBSaver"),
    ("short_term_memory · long_term_memory", "Chat session summaries · facts about the user (library features)",
     "TTL created_at (7 d) · user_id · user_id + norm (unique, partial)",
     "vector (autoEmbed) + text index on each", "—"),
    ("live_state · live_log · fix_actions · agent_metadata",
     "Live worker state + resume token · processed events · “Run the fix” requests · agent settings", "—", "—", "—"),
]


def mongodb_objects():
    el = title("What the demo creates in MongoDB", " — collections, indexes, search",
               "One database (OPS_DB_NAME), created by ./demo setup. 19 collections · 9 Atlas Search / Vector Search "
               "indexes · 4 TTL indexes · 2 unique partial indexes · 1 schema validator")
    cols = [(88, 300, "COLLECTION"), (398, 330, "HOLDS"), (740, 440, "INDEXES"),
            (1192, 430, "ATLAS VECTOR SEARCH / SEARCH"), (1634, 200, "ALSO")]
    for x, w, h in cols:
        el.append(text(x, 160, w, 22, [[R(h, 13, CYAN, True)]]))
    y, h, gap = 186, 78, 6
    for k, (coll, holds, idx, srch, also) in enumerate(OBJECTS):
        yy = y + k * (h + gap)
        el.append(box(72, yy, 1776, h, [], fill=F_ATLAS if srch != "—" else F_CARD,
                      border=B_ATLAS if srch != "—" else B_CARD, radius=10, bw=1))
        for (x, w, _), (t, size, color, mono) in zip(cols, [(coll, 15, GREEN, True), (holds, 15, BODY, False),
                                                           (idx, 14, BODY, True), (srch, 14, WHITE, False),
                                                           (also, 14, AMBER, False)]):
            el.append(text(x, yy + 6, w - 12, h - 12, [[R(line, size, color, False, mono)] for line in t.split("\n")],
                           valign="middle"))
    el.append(text(72, 1032, 1780, 30, [[R("Created by Triage.setup, MemoryStore.setup, KnowledgeStore.setup, Ledger.setup, "
                                           "data.generate and MongoDBSaver. Green rows have Atlas Search / Vector Search "
                                           "indexes. Details: ARCHITECTURE.md §1.", 15, FAINT)]]))
    return el


SLIDES = [("use-case", use_case), ("swimlane", swimlane), ("connection-points", connection_points),
          ("mongodb-objects", mongodb_objects), ("configuration", configuration)]


# ================================================================== renderers
def _css_runs(paras, align):
    out = []
    for runs in paras:
        spans = "".join(
            f'<span style="font-size:{s}px;color:#{c};font-weight:{700 if b else 400};'
            f'font-family:{"JetBrains Mono,Menlo,monospace" if m else "Helvetica Neue,Arial,sans-serif"}">'
            f'{html.escape(t)}</span>' for t, s, c, b, m in runs)
        out.append(f'<p style="margin:0 0 5px 0;line-height:1.28;text-align:{align}">{spans}</p>')
    return "".join(out)


def to_html(name, els) -> str:
    divs, svg = [], []
    for e in els:
        if e["t"] == "box":
            bd = f"border:{e['bw']}px solid #{e['border']};" if e["border"] else ""
            bg = f"background:#{e['fill']};" if e["fill"] else ""
            jc = {"top": "flex-start", "middle": "center"}[e["valign"]]
            divs.append(f'<div style="position:absolute;left:{e["x"]}px;top:{e["y"]}px;width:{e["w"]}px;height:{e["h"]}px;'
                        f'box-sizing:border-box;{bg}{bd}border-radius:{e["radius"] if e["border"] else 0}px;'
                        f'padding:{e["pad"]}px;display:flex;flex-direction:column;justify-content:{jc};overflow:hidden">'
                        f'<div>{_css_runs(e["paras"], e["align"])}</div></div>')
        elif e["t"] == "badge":
            divs.append(f'<div style="position:absolute;left:{e["x"]}px;top:{e["y"]}px;width:{e["d"]}px;height:{e["d"]}px;'
                        f'border-radius:50%;background:#{e["fill"]};color:#001E2B;font:700 15px Helvetica Neue,Arial;'
                        f'display:flex;align-items:center;justify-content:center">{e["n"]}</div>')
        elif e["t"] == "arrow":
            pts = " ".join(f"{x},{y}" for x, y in e["pts"])
            svg.append(f'<polyline points="{pts}" fill="none" stroke="#{e["color"]}" stroke-width="{e["width"]}" '
                       f'marker-end="url(#a{e["color"]})"/>')
    colors = sorted({e["color"] for e in els if e["t"] == "arrow"})
    markers = "".join(f'<marker id="a{c}" markerWidth="10" markerHeight="10" refX="8" refY="5" orient="auto">'
                      f'<path d="M0,0 L10,5 L0,10 z" fill="#{c}"/></marker>' for c in colors)
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>{name}</title><style>*{{margin:0;padding:0}}'
            f'body{{width:1920px;height:1080px;background:#{BG};overflow:hidden;position:relative}}</style></head><body>'
            + "".join(d for d in divs if "border-radius:50%" not in d)
            + f'<svg width="1920" height="1080" style="position:absolute;left:0;top:0;pointer-events:none">'
              f'<defs>{markers}</defs>{"".join(svg)}</svg>'
            + "".join(d for d in divs if "border-radius:50%" in d) + "</body></html>")


def to_pptx(path: Path) -> None:
    from lxml import etree
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Emu, Pt

    px = lambda v: Emu(int(v * 6350))  # noqa: E731
    rgb = RGBColor.from_string
    prs = Presentation()
    prs.slide_width, prs.slide_height = px(1920), px(1080)
    prs.part._element.sldSz.attrib.pop("type", None)   # 16:9 size; drop the template's "screen4x3" label
    # No speaker notes on purpose: python-pptx's notes master makes Apple's renderers hang.
    for name, fn in SLIDES:
        s = prs.slides.add_slide(prs.slide_layouts[6])
        s.background.fill.solid()
        s.background.fill.fore_color.rgb = rgb(BG)
        els = fn()
        order = [e for e in els if e["t"] == "box"] + [e for e in els if e["t"] == "arrow"] + \
                [e for e in els if e["t"] == "badge"]
        for e in order:
            if e["t"] == "box":
                if e["fill"] or e["border"]:
                    sh = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, px(e["x"]), px(e["y"]), px(e["w"]), px(e["h"]))
                    sh.adjustments[0] = min(0.5, e["radius"] / max(1, min(e["w"], e["h"])))
                    if e["fill"]:
                        sh.fill.solid()
                        sh.fill.fore_color.rgb = rgb(e["fill"])
                    else:
                        sh.fill.background()
                    if e["border"]:
                        sh.line.color.rgb = rgb(e["border"])
                        sh.line.width = Pt(e["bw"] * 0.5)
                    else:
                        sh.line.fill.background()
                    sh.shadow.inherit = False
                if e["paras"]:
                    p = e["pad"]
                    tb = s.shapes.add_textbox(px(e["x"] + p), px(e["y"] + p), px(e["w"] - 2 * p), px(e["h"] - 2 * p))
                    tf = tb.text_frame
                    tf.word_wrap = True
                    tf.vertical_anchor = MSO_ANCHOR.MIDDLE if e["valign"] == "middle" else MSO_ANCHOR.TOP
                    for m in ("margin_left", "margin_right", "margin_top", "margin_bottom"):
                        setattr(tf, m, 0)
                    for i, runs in enumerate(e["paras"]):
                        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
                        para.space_after = Pt(2.5)
                        para.alignment = PP_ALIGN.CENTER if e["align"] == "center" else PP_ALIGN.LEFT
                        for t, size, color, bold, mono in runs:
                            r = para.add_run()
                            r.text = t
                            r.font.size = Pt(size * 0.5)
                            r.font.color.rgb = rgb(color)
                            r.font.bold = bold
                            r.font.name = "Courier New" if mono else "Arial"
            elif e["t"] == "badge":
                sh = s.shapes.add_shape(MSO_SHAPE.OVAL, px(e["x"]), px(e["y"]), px(e["d"]), px(e["d"]))
                sh.fill.solid()
                sh.fill.fore_color.rgb = rgb(e["fill"])
                sh.line.fill.background()
                sh.shadow.inherit = False
                tf = sh.text_frame
                for m in ("margin_left", "margin_right", "margin_top", "margin_bottom"):
                    setattr(tf, m, 0)
                tf.vertical_anchor = MSO_ANCHOR.MIDDLE
                para = tf.paragraphs[0]
                para.alignment = PP_ALIGN.CENTER
                r = para.add_run()
                r.text = e["n"]
                r.font.size, r.font.bold, r.font.name = Pt(7.5), True, "Arial"
                r.font.color.rgb = rgb(BG)
            else:
                pts = e["pts"]
                # every segment but the last is a plain line; the last carries the arrowhead.
                # Connectors keep their direction (begin → end) in every viewer.
                for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                    sh = s.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, px(x0), px(y0), px(x1), px(y1))
                    sh.line.color.rgb = rgb(e["color"])
                    sh.line.width = Pt(e["width"] * 0.5)
                ln = sh.line._get_or_add_ln()
                tail = etree.SubElement(ln, "{http://schemas.openxmlformats.org/drawingml/2006/main}tailEnd")
                tail.set("type", "triangle")
                tail.set("w", "med")
                tail.set("len", "med")
                continue
    prs.save(path)


def main() -> None:
    for name, fn in SLIDES:
        (OUT / f"{name}.html").write_text(to_html(name, fn()))
    try:
        to_pptx(OUT / "architecture-slides.pptx")
        print("wrote", OUT / "architecture-slides.pptx")
    except ImportError:
        print("python-pptx not installed (uv sync --extra dev) — HTML only")
    chrome = '"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"'
    print("PNG: for f in " + " ".join(n for n, _ in SLIDES) + f'; do {chrome} --headless=new --hide-scrollbars '
          '--window-size=1920,1080 --screenshot="$PWD/docs/slides/$f.png" "file://$PWD/docs/slides/$f.html"; done')


if __name__ == "__main__":
    main()

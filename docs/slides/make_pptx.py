"""Build integration-ops-slides.pptx — editable versions of the HTML slides
(architecture-morning-digest, atlas-capabilities, how-accuracy-is-computed, how-cost-is-computed).

    uv run python docs/slides/make_pptx.py        (python-pptx is in the dev extra)

Every box and text is a native shape, so the slide can be edited in Google Slides (upload the
.pptx to Drive → Open with Google Slides) or PowerPoint / SharePoint.
"""

from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Pt

OUT = Path(__file__).parent / "integration-ops-slides.pptx"
PX = 6350   # EMU per px of the 1920-wide HTML (13.333 in = 12,192,000 EMU)
FONT = "Arial"
MONO = "Courier New"

BG, WHITE, BODY, MUTED = "001E2B", "FFFFFF", "DBE8EF", "9FC3D4"
GREEN, CYAN, PURPLE, AMBER, GREY = "00ED64", "48CAE4", "C9A2F2", "FFB703", "9FB7C3"


def rgb(h):
    return RGBColor.from_string(h)


def px(v):
    return Emu(int(v * PX))


def box(slide, x, y, w, h, border, fill, alpha_fill=True):
    s = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, px(x), px(y), px(w), px(h))
    s.adjustments[0] = 0.04 if min(w, h) > 300 else 0.08
    s.fill.solid()
    s.fill.fore_color.rgb = rgb(fill)
    s.line.color.rgb = rgb(border)
    s.line.width = Pt(1.5)
    s.shadow.inherit = False
    s.text_frame.text = ""
    return s


def text(slide, x, y, w, h, runs_by_para, anchor=MSO_ANCHOR.TOP):
    """runs_by_para: list of paragraphs; each a list of (text, size_px, color, bold, font)."""
    tb = slide.shapes.add_textbox(px(x), px(y), px(w), px(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    for m in ("margin_left", "margin_right", "margin_top", "margin_bottom"):
        setattr(tf, m, 0)
    for i, runs in enumerate(runs_by_para):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.space_after = Pt(5)
        for t, size, color, bold, font in runs:
            r = p.add_run()
            r.text = t
            r.font.size = Pt(size * 0.5)
            r.font.color.rgb = rgb(color)
            r.font.bold = bold
            r.font.name = font
    return tb


def R(t, size=18, color=BODY, bold=False, font=FONT):
    return (t, size, color, bold, font)


def bullets(items, size=18, color=BODY):
    return [[R("›  ", size, MUTED), R(i, size, color)] for i in items]


def panel(slide, x, y, w, h, border, fill, tag, title, owns, items, tag_color):
    box(slide, x, y, w, h, border, fill)
    paras = [[R(tag.upper(), 15, tag_color, True)]]
    if title:
        paras.append([R(title, 29, WHITE, True)])
    paras.append([R(owns, 17, MUTED)])
    paras += bullets(items)
    text(slide, x + 24, y + 22, w - 48, h - 40, paras)


def main():
    prs = Presentation()
    prs.slide_width, prs.slide_height = px(1920), px(1080)
    s = prs.slides.add_slide(prs.slide_layouts[6])
    s.background.fill.solid()
    s.background.fill.fore_color.rgb = rgb(BG)

    text(s, 72, 44, 1800, 70, [[R("MongoDB remembers. ", 44, GREEN, True),
                                R("The app orchestrates. The LLM reasons. People decide.", 44, WHITE, True)]])
    text(s, 72, 112, 1780, 40, [[R("Integration Ops Assistant — Atlas is the context layer: it stores, searches, "
                                   "embeds, reranks, streams and meters, on Azure", 24, MUTED)]])

    # left column
    panel(s, 72, 170, 330, 350, "3D4F58", "0A2A38", "Source", "Integration platform",
          "Owns: running the integrations (HR system → payroll, benefits, banks, vendors)",
          ["Runs ~50 integrations, 01:00–05:30", "Writes each run's event", "Executes fixes: re-run, reprocess",
           "→ events land in MongoDB"], GREY)
    panel(s, 72, 540, 330, 470, AMBER, "1C2A22", "People", "Integrations support team",
          "Owns: decisions, runbooks and the category taxonomy",
          ["Reads the 8 am digest — ~9 cards", "Opens a card: evidence, cause, fix",
           "Runs the fix (demo: recorded only)", "Validates or corrects each analysis — only validated ones are reused"],
          AMBER)

    # app
    box(s, 428, 170, 1054, 420, "00B4D8", "05303F")
    text(s, 452, 192, 1000, 50, [[R("APP — ORCHESTRATES (APPLICATION CODE, ANY STACK)", 15, CYAN, True)],
                                 [R("Owns: the sequence, the rules and the screens — not the data", 17, MUTED)]])
    steps = [("Normalize", "Strip IDs, dates, numbers → one signature per kind of error", "0 tokens", "event queries"),
             ("Filter noise", "Rules: retry succeeded, empty delta, no file on an off-day, maintenance — ~80% stop here",
              "0 tokens", "schedules"),
             ("Group", "One issue per integration + signature (35 events → 1 issue)", "0 tokens", "indexed queries"),
             ("Reuse?", "Validated, same integration / code, ≤ 7 days, runbook unchanged → reuse", "reuse: $0",
              "filtered Vector Search"),
             ("Gather context", "Schedule, 7-day history, similar past incidents, relevant runbooks", "0 tokens",
              "hybrid search, rerank, Automated Embedding"),
             ("Ask the LLM", "Only new or changed issues; JSON verdict back", "1 call / new issue",
              "token ledger per call"),
             ("Record", "Store the analysis, tokens and cost; build the 8 am digest", "0 tokens", "documents + TTL"),
             ("Troubleshoot", "Card → evidence, events, runbooks used, “Run the fix”", "0 tokens", "lookups by id")]
    for i, (title, desc, cost, atlas) in enumerate(steps):
        cx, cy = 454 + (i % 4) * 253, 250 + (i // 4) * 175
        box(s, cx, cy, 241, 162, "2F6F80", "02212E")
        text(s, cx + 13, cy + 12, 215, 140, [
            [R(f"{i + 1}  ", 19, CYAN, True), R(title, 19, WHITE, True)],
            [R(desc, 16, "C4DBE5")],
            [R(cost, 15, PURPLE if "call" in cost else GREEN, False, MONO)],
            [R(f"Atlas: {atlas}", 14, GREEN, True)]])

    # mongodb
    box(s, 428, 612, 1054, 398, GREEN, "032E28")
    colls = [("integration_runs", "events"), ("integrations", "schedule, owner"),
             ("incidents", "LLM analyses, status, reviews"), ("knowledge", "runbooks, taxonomy (versioned)"),
             ("semantic_cache", "reusable answers + what they used"), ("token_ledger · turns · fix_actions", "cost, fixes")]
    paras = [[R("MONGODB ATLAS — REMEMBERS AND COMPUTES (USE AS IS, ON AZURE)", 15, GREEN, True)],
             [R("Owns: the source of truth — events, analyses, team knowledge, reusable answers, cost", 17, MUTED)]]
    text(s, 452, 634, 1000, 60, paras)
    for i, (c, d) in enumerate(colls):
        text(s, 452 + (i % 2) * 512, 698 + (i // 2) * 26, 500, 26, [[R(c, 16, GREEN, False, MONO), R(f"  — {d}", 16, "C4DBE5")]])
    text(s, 452, 790, 1005, 210, [
        [R("Stores ", 19, GREEN, True), R("everything the app reads and writes — the app keeps no state of its own.", 19)],
        [R("Built in: ", 19, GREEN, True), R("hybrid search (Vector Search + Atlas Search, fused and reranked by Voyage) · "
                                            "Automated Embedding · reusable answers as documents (review status + what "
                                            "they used) · token & cost ledger · change streams (live mode) · durable "
                                            "workflow state (LangGraph checkpoints) — on one copy of the data.", 19)]])
    s.notes_slide.notes_text_frame.text = (
        "Per step (collections): "
        "1–3 read integration_runs, integrations · 4 read semantic_cache, knowledge "
                                            "(runbook versions) · 5 read integrations, integration_runs, incidents, "
                                            "knowledge · 6 write token_ledger (each call), semantic_cache (answer, "
                                            "unreviewed), knowledge (proposed category, if any) · 7 write incidents, turns · "
                                            "8 read incidents, integration_runs, knowledge; write fix_actions · morning "
                                            "review → incidents, semantic_cache (validated)"
        "  Computes: " "counts and 7-day history (aggregation) · embeddings (Automated Embedding) · "
                                            "hybrid search — vector + text + recency, reranked — in one query · reuse "
                                            "lookups · TTL expiry")

    # llm
    panel(s, 1508, 170, 340, 840, "B07CE8", "1A1F45", "LLM — reasons", "Enterprise-approved model",
          "Owns: the judgment for one issue — not the data, the history or the score",
          ["Called once per new issue (~10 a night), never for noise or reused issues",
           "Gets: log lines + context from MongoDB + the team's taxonomy and instructions",
           "Returns JSON: real issue or noise, category, severity, cause, fix, confidence",
           "Can propose a new category — a person approves it",
           "Never sees the answer key; accuracy is measured, not self-reported"], PURPLE)

    text(s, 72, 1040, 1300, 30, [[R("Live mode: a change stream triages each event in seconds · Demo data: synthetic "
                                    "Workday-style events with a hidden answer key · gpt-4o-mini · Atlas 9.0", 16, "7FA8BC")]])
    text(s, 1440, 1040, 410, 30, [[R("■ ", 16, GREEN), R("MongoDB   ", 16, "7FA8BC"), R("■ ", 16, CYAN),
                                   R("App code   ", 16, "7FA8BC"), R("■ ", 16, PURPLE), R("LLM   ", 16, "7FA8BC"),
                                   R("■ ", 16, AMBER), R("People", 16, "7FA8BC")]])
    capabilities(prs)
    accuracy_slide(prs)
    cost_slide(prs)
    for sl in prs.slides:   # same corner tag as the HTML slides
        tb = text(sl, 848, 6, 1000, 34, [[R("Reference architecture — not for production · unsupported", 24, AMBER)]])
        tb.text_frame.paragraphs[0].alignment = PP_ALIGN.RIGHT   # 24 px = 12 pt
    prs.save(OUT)
    print(OUT)


CAPS = [
    ("Document model", "Events, schedules, LLM analyses (JSON as returned), runbooks, cache, cost — one database",
     "A store per data type, and joins in application code"),
    ("Automated Embedding (Voyage)", "Incidents, runbooks and cached answers are embedded when written — no "
     "embedding code in the app", "An embedding deployment, a pipeline to call it, re-embedding on every change"),
    ("Vector Search + Atlas Search, $rankFusion", "Similar past incidents and runbooks: meaning + exact codes + "
     "recency, in one query on live data", "A separate search service, an indexer or push pipeline, score blending in code"),
    ("Native rerank ($rerank)", "Only relevant runbooks reach the prompt (and become what an answer depends on)",
     "Calls to a reranking API and code to merge the results"),
    ("Filtered vector search on cached answers", "Reuse only a validated answer for the same integration and error "
     "code — 0 LLM calls", "A cache service plus status and dependency metadata kept in sync"),
    ("Aggregation pipeline", "7-day run history, funnel counts, accuracy and cost per day",
     "A separate analytics or monitoring store and queries"),
    ("Change streams", "Live mode: each new failure triaged within seconds; resume point stored in MongoDB",
     "An event bus, functions and checkpoint storage"),
    ("TTL indexes, unique indexes", "Old cache entries and conversations expire; one current version per runbook",
     "Clean-up jobs and application checks"),
    ("LangGraph MongoDB checkpointer", "Chat memory and paused reviews survive restarts", "A workflow service and another store"),
    ("Atlas on Azure", "Azure regions, Private Link, enterprise security — next to Azure OpenAI and their gateway", "—"),
]


def capabilities(prs):
    s = prs.slides.add_slide(prs.slide_layouts[6])
    s.background.fill.solid()
    s.background.fill.fore_color.rgb = rgb(BG)
    text(s, 72, 44, 1780, 60, [[R("Atlas capabilities ", 46, GREEN, True), R("in the Integration Ops Assistant", 46, WHITE, True)]])
    text(s, 72, 110, 1780, 36, [[R("What the demo uses as is — and what a team would otherwise build, run and keep in sync",
                                   23, MUTED)]])
    cols = [(72, 430, "ATLAS CAPABILITY"), (512, 780, "WHERE IT SHOWS UP IN THE DEMO"), (1302, 546, "OTHERWISE YOU'D BUILD / RUN")]
    for x, w, h in cols:
        text(s, x + 18, 172, w, 24, [[R(h, 15, "7FA8BC", True)]])
    y = 202
    for cap, where, other in CAPS:
        box(s, 72, y, 1776, 70, "0A3A4C", "033345")
        bar = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, px(72), px(y), px(5), px(70))
        bar.fill.solid()
        bar.fill.fore_color.rgb = rgb(GREEN)
        bar.line.fill.background()
        for (x, w, _), (t, c, b) in zip(cols, [(cap, WHITE, True), (where, BODY, False), (other, "B8D3DF", False)]):
            text(s, x + 18, y + 12, w - 30, 52, [[R(t, 19, c, b)]], anchor=MSO_ANCHOR.MIDDLE)
        y += 78
    text(s, 72, 1000, 1100, 44, [[R("Your team writes the rules; Atlas runs them on one copy of the data.", 28, GREEN, True)]])
    text(s, 1240, 1010, 610, 30, [[R("Rules, prompt and screens are application code — about the same on any stack.", 16,
                                     "7FA8BC")]])

def _slide(prs, title_green, title_white, sub):
    s = prs.slides.add_slide(prs.slide_layouts[6])
    s.background.fill.solid()
    s.background.fill.fore_color.rgb = rgb(BG)
    text(s, 72, 44, 1790, 60, [[R(title_green, 44, GREEN, True), R(title_white, 44, WHITE, True)]])
    text(s, 72, 108, 1790, 36, [[R(sub, 22, MUTED)]])
    return s


def accuracy_slide(prs):
    s = _slide(prs, "How accuracy is computed", " — every warning/error, graded against an answer key",
               "First pass: what the assistant said before any reviewer correction. Re-checked independently by "
               "the validation script (115 checks).")
    steps = [("1 · THE ANSWER KEY", AMBER, "1C2A22", [[R("Every synthetic event comes from a template with a known answer: "
                                                     "real or noise, and for a real problem its category. Stored on the "
                                                     "event, never shown to the LLM.", 18)]]),
             ("2 · THE ASSISTANT'S VERDICT PER EVENT", CYAN, "05303F",
              bullets(["Filtered by a rule → verdict: noise", "Inside an issue → the issue's first-pass verdict and "
                       "category (all events of the issue share it)"])),
             ("3 · GRADE EACH EVENT AGAINST ITS OWN LABEL", GREEN, "032E28",
              [[R("correct = verdict matches (+ category, if real)", 16, GREEN, False, MONO)],
               [R("missed = real → called noise", 16, GREEN, False, MONO)],
               [R("false alarm = noise → called real", 16, GREEN, False, MONO)]])]
    for k, (tag, col, fill, paras) in enumerate(steps):
        x = 72 + k * 600
        box(s, x, 170, 572, 176, col, fill)
        text(s, x + 22, 190, 530, 150, [[R(tag, 15, col, True)]] + paras)
    rows = [("Accuracy, every warning/error", "correct events ÷ all warnings/errors of all nights (≈2,000), rule-filtered "
             "ones included", "99.75–99.95%"),
            ("Issues the LLM analysed", "issues the LLM analysed that night (not reused) whose verdict + category match "
             "the issue's label ÷ those issues — the fair measure of the model", "62/63 (98.4%); 94.5% with no review"),
            ("Real problems missed", "events of real problems filtered by a rule or called noise", "0 in every run"),
            ("False alarms", "noise events flagged as needing a person", "1–5 events / week"),
            ("Cost / accuracy ladder", "each configuration run on the whole of last night and graded on the same ~283 "
             "warnings/errors — no sampling", "LLM-only 68–90% → full pipeline 100%")]
    text(s, 90, 372, 1700, 24, [[R("NUMBER ON SCREEN", 14, "7FA8BC", True)]])
    text(s, 450, 372, 900, 24, [[R("COMPUTED AS", 14, "7FA8BC", True)]])
    text(s, 1530, 372, 300, 24, [[R("VALIDATED", 14, "7FA8BC", True)]])
    y = 400
    for name, how, val in rows:
        box(s, 72, y, 1776, 62, "0A3A4C", "033345")
        text(s, 90, y + 8, 340, 50, [[R(name, 18, WHITE, True)]], anchor=MSO_ANCHOR.MIDDLE)
        text(s, 450, y + 8, 1050, 50, [[R(how, 17, BODY)]], anchor=MSO_ANCHOR.MIDDLE)
        text(s, 1530, y + 8, 310, 50, [[R(val, 16, GREEN, True, MONO)]], anchor=MSO_ANCHOR.MIDDLE)
        y += 70
    box(s, 72, 760, 1776, 150, "3D6E80", BG)
    text(s, 96, 776, 1730, 130, [
        [R("WORKED EXAMPLE", 14, "9FC3D4", True)],
        [R("Last night: 221 rule-filtered events, all noise ✓ + 62 events in 14 issues, all graded right ✓ → 283 / 283 = 100%",
           17, BODY, False, MONO)],
        [R("First night (no history yet): one issue of reworded \"connection reset … completed\" retries called real → 5 "
           "false-alarm events", 17, BODY, False, MONO)],
        [R("All 7 nights: 2,017 of 2,022 correct = 99.75% · 0 missed · 5 false alarms · LLM-analysed 62 / 63", 17, GREEN,
           True, MONO)]])
    text(s, 72, 950, 880, 110, [[R("Why \"first pass\"? ", 16, AMBER, True), R(
        "Each morning the (simulated) reviewer validates or corrects analyses using the answer key, and later nights reuse "
        "the validated ones — so reused issues are right by construction. The model is judged on issues it analysed "
        "itself; a week with no review at all: 94.5%.", 16, MUTED)]])
    text(s, 980, 950, 868, 110, [[R("Limits. ", 16, AMBER, True), R(
        "The data is synthetic; the noise rules are exact by construction. Severity, cause and fix text aren't graded. "
        "On real logs: label a sample, run the same harness. Repeated over 7 regenerations — VALIDATION.md.", 16, MUTED)]])


def cost_slide(prs):
    s = _slide(prs, "How the funnel, cost and savings are computed", "",
               "Every number is a query on the same MongoDB database the triage writes to — last night (Monday) shown "
               "as the example.")
    text(s, 72, 170, 860, 24, [[R("THE MORNING DIGEST FUNNEL (ONE NIGHT)", 15, CYAN, True)]])
    fun = [(72, 200, 870, "2,316", "Events — every integration run logged that night"),
           (72, 256, 870, "283", "Warnings / errors — status isn't \"Completed\""),
           (72, 312, 430, "221", "Filtered by rules — retry succeeded, empty delta, off-day, maintenance"),
           (512, 312, 430, "62", "Events left — grouped by integration + message"),
           (72, 400, 870, "14", "Issues analysed — one per group (12 missing pay-group errors = 1 issue)"),
           (72, 456, 430, "9", "Need a person — verdict: real"),
           (512, 456, 430, "5", "Noise (LLM) — reworded retries the rules don't know")]
    for x, y, w, n, t in fun:
        h = 80 if y == 312 else 48
        box(s, x, y, w, h, "0A3A4C", "033345")
        text(s, x + 14, y + 6, 100, h - 12, [[R(n, 24, GREEN, True, MONO)]], anchor=MSO_ANCHOR.MIDDLE)
        text(s, x + 120, y + 6, w - 134, h - 12, [[R(t, 16, BODY)]], anchor=MSO_ANCHOR.MIDDLE)
    text(s, 72, 516, 870, 60, [[R("283 = 221 + 62 events · 14 = 9 + 5 issues", 17, AMBER, False, MONO)],
                               [R("Noise, no action: 221 + 18 events in the 5 issues = 239", 17, AMBER, False, MONO)]])
    text(s, 72, 600, 870, 24, [[R("WHERE EACH NUMBER COMES FROM (MONGODB)", 15, CYAN, True)]])
    box(s, 72, 630, 870, 140, "0A3A4C", "033345")
    text(s, 92, 644, 830, 120, [
        [R("integration_runs", 15, GREEN, False, MONO), R(" — events, status, message: counted per night", 16)],
        [R("incidents", 15, GREEN, False, MONO), R(" — one per issue: count, verdict, review status, tokens, cost", 16)],
        [R("token_ledger · turns", 15, GREEN, False, MONO), R(" — every LLM call; cost per night is an aggregation", 16)],
        [R("triage_runs", 15, GREEN, False, MONO), R(" — each nightly run's totals; demo re-runs don't change history", 16)]])
    text(s, 976, 170, 870, 24, [[R("COST, SAVINGS, SPEED", 15, CYAN, True)]])
    cards = [("Tokens", [R("Each LLM call's input / output tokens as reported by the provider, written to token_ledger "
                           "when the call ends.", 16)]),
             ("Cost of a call (list price, gpt-4o-mini, per 1M tokens)",
              [R("(input − cached) × $0.15 + cached × $0.075 + output × $0.60", 15, GREEN, False, MONO)]),
             ("Example", [R("1,300 input + 160 output → $0.00029 · a new analysis ≈ 1,000–1,800 tokens ≈ $0.0003", 16)]),
             ("Cost per night", [R("Sum of that night's calls: ~10 calls, ~16k tokens → ≈ $0.003. Rules, grouping and "
                                   "reuse cost 0 tokens.", 16)]),
             ("Saved on a reused card", [R("Tokens and cost of the original analysis being reused — e.g. 1,427 tokens. "
                                           "Night: 4 reused → 5,482 saved.", 16)]),
             ("Live mode: seconds to a verdict", [R("Verdict written − event timestamp: 0.1–0.2 s reused, 2.3–3.3 s new.",
                                                    16)])]
    y = 200
    for title, runs in cards:
        box(s, 976, y, 872, 112, "0A3A4C", "033345")
        text(s, 996, y + 12, 832, 92, [[R(title, 18, WHITE, True)], runs])
        y += 122
    text(s, 72, 1000, 1776, 60, [[R("Not included: ", 16, AMBER, True), R(
        "the MongoDB cluster (billed per hour, not per query) and the gateway's actual billing, which may differ from list "
        "price. Re-check every number with the validation script.", 16, MUTED)]])


if __name__ == "__main__":
    main()

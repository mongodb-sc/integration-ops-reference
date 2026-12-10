# Walkthrough — the Integration Ops Assistant, step by step

> **Reference architecture only — not for production use, and not supported.**
> This repository shows one way to build the pattern with MongoDB Atlas. It is not a MongoDB
> product, is not covered by any MongoDB support agreement or SLA, and is provided "as is" under
> the MIT license (no warranty). Review, test and harden anything you reuse — see *Production
> considerations* in the README.

A guided tour of the app (`./demo start`, http://localhost:8507) after `./demo setup`. Each
step says where to click, what you'll see and why; each section ends with what MongoDB does and
what the application does. `./demo rehearse` runs every step automatically and reports PASS/FAIL.

The quoted sentences are explanations you can use when showing it to someone.

Typical numbers for one night (they vary with the date): ~2,300 events → ~280 warnings/errors →
~220 filtered by rules → ~60 events in ~14 issues → ~9 need a person + ~5 judged noise by the LLM.

## 1. Start the day with the few issues that need a person — *less mental load*

Tab **Morning digest** (open on load).

1. Read the funnel left to right: **Events → Warnings / errors → Filtered by rules → Issues
   analysed → Noise (LLM) → Need a person**; the line under it adds them up (e.g. *283 = 221
   filtered by rules + 62 events in 14 issues → 9 need a person · 5 judged noise by the LLM*).
   "About 2,300 events become 9 things a person should look at.
   The first 80% of the noise never reaches the LLM — retries that succeeded, empty deltas,
   no file on days none is expected, vendor maintenance. Those are simple rules in code: they
   cost no LLM tokens, and the same event always gets the same answer — easy to audit."
2. **Needs action** cards: severity, error code × count, category, and a **new since
   yesterday** badge. "The 12 missing pay-group errors from one run are one issue, not 12."
3. Point at the **INT-REC-IN-US · FILE-404 · missing_file** card. "This message is word for word
   the same as dozens of 'No file found' warnings the rules filtered — on feeds that only run on
   weekdays, on a weekend. This feed runs **daily**, so it expects a file every day, Saturday and
   Sunday included: tonight it's a real missing file. That's context — the schedule lives next to
   the events."
4. Point at **INT-PAY-OUT-US · HTTP-401** with the **reused · validated** badge, and its cost line:
   green **reused · 0 LLM calls · 0 tokens · $0** — *saved ~1,400 tokens — reused the validated
   analysis of the same issue from the night of …*. Compare with any other card: **analysed
   tonight · 1 LLM call · ~1,500 tokens · $0.0003**. "We saw this credential expiry earlier in the
   week and a person validated the analysis — tonight it cost nothing."
   The line above the cards totals the night: **Tonight's LLM use: ~10 calls · ~16k tokens ·
   ~$0.003 · reused 4 → saved ~5.5k tokens · the ~220 rule-filtered events cost 0 tokens.**
5. Expand **Noise**: per category, the events the **rules** filtered and the issues the **LLM**
   judged noise — listed below the table (e.g. "Connection reset … reconnected and completed on
   attempt 2", "Request rate exceeded … queued and completed"). "The rules caught ~220 known noise
   patterns for free; the LLM caught five more the rules didn't recognise — reworded retries — and
   said why. Each one opens with **Troubleshoot**, so nothing is hidden."
6. **Troubleshoot** on the **INT-PAY-IN-US · VAL-1301 × 12** card → the issue's page: the card on
   top; **Run the fix: Reprocess the failed rows** (click it — a timestamped request appears;
   "in the demo it only records the request; in production it would launch the reprocess in the
   integration platform"); **Details** — schedule and owner, 7-day run history, the runbook the
   analysis used, earlier nights of the same issue; then **Event messages — 12**, each expandable to
   the full message and event. "From the 8 am list to the evidence and the fix in one click."
   **Back to the morning digest.**

**What MongoDB does / what the app does**
- **MongoDB:** events, schedules and analyses in one database; the digest's counts are queries.
- **MongoDB:** the four noise rules and the grouping are one aggregation (`$lookup` the schedule,
  `$switch` the rules, `$group` by integration + normalized message).
- **App:** the normalized message (computed when an event is written), the rules' definitions, the digest, the cost line on each card and
  the troubleshooting page (the **Run the fix** button is a stub that records the request in
  `fix_actions`).
- **MongoDB (troubleshooting page):** the issue, its events, schedule, run history, the runbook
  versions it used and its earlier nights are all lookups in the same database.

## 2. Why the answers are right — the context behind each one — *accuracy*

Tab **Issues**.

1. The table: one row per issue — verdict, category, severity, confidence, **cache** (miss =
   analysed tonight, reuse = validated earlier analysis), **answer key** ✓/✗.
2. Click the **INT-PAY-OUT-US · HTTP-401** row in the table (the checkbox at the row's left edge),
   or pick it in the **Details** dropdown under the table. Show the log lines, then the analysis JSON:
   `real_issue`, `category`, `fix`, `confidence`, `last_confirmed`.
3. Say what the LLM was given for a new issue — all from one MongoDB database:
   - the integration's **schedule and owner**, its **7-day run history** (one aggregation);
   - **similar past incidents and runbooks**, retrieved with **hybrid search**: vector (meaning,
     embeddings created by Atlas) + full text (exact codes and names) + **recency** (newest
     first), fused with `$rankFusion` and reranked with `$rerank` — one query.
   - the team's **category taxonomy**, also stored in MongoDB.

**What MongoDB does / what the app does**
- **MongoDB:** the run-history aggregation; Automated Embedding; Vector Search + Atlas Search fused
  by `$rankFusion` with a recency input; `$rerank`; filters on any field — one query, on the
  collections the triage writes to.
- **App:** what to search for, the weights, the 0.40 relevance cutoff, and assembling the prompt.

## 3. Pay for a problem once — reuse that stays correct — *cost per day*

Left pane, **Demo actions**.

1. **Re-run this night (cache warm)** → toast (also in the caption under the buttons):
   *14 issues · LLM calls 0 · reused 14 · $0.0000*.
   "Same night again: every analysis is reused — no LLM calls. Reuse only happens when it's
   safe: the same integration, direction and error code (for file errors also weekday vs
   weekend), a **validated** analysis, and **no older than 7 days**."
2. **Publish runbook v2: rotate ISU credential** (a newer version of one runbook), then
   **Re-run this night** again → toast: *reused 13 · revalidated 1*. In **Issues**, the payroll
   credential row now says **revalidate**. "Only the analysis that used that runbook was
   checked again — the LLM got the old analysis and the new runbook. Everything else is
   still current."
3. Freshness, in one breath: "Recent incidents rank higher in retrieval, the cache expires
   after 7 days or when a source changes, and the instructions tell the model to prefer the
   most recent validated fix and say when it was last confirmed."

**What MongoDB does / what the app does**
- **MongoDB:** the cache entry as a document — answer, status, guard fields and the knowledge
  versions it used, next to its embedding; filtered vector search; versioned runbooks; TTL.
- **App:** **the reuse rules** — validated only, same integration/direction/code, ≤ 7 days, a newer
  source → revalidate (`cache_policy.py`). Not a MongoDB feature: say so if asked.

## 4. Ask the assistant — answers that change when the facts do — *trust, faster fixes*

Tab **Ask the assistant**.

1. **Ask preset:** *"What failed overnight that needs action?"* → a short list. Expand
   **Context layers used**: **Last night's analyses** (amber — every issue of the night with its
   verdict, from a plain query), **Related earlier incidents** (blue — hybrid search with each
   item's vector/text/recency ranks and rerank score) and the runbooks. "Exact facts by query,
   similar history by search — both from the same database, in one request."
2. **Ask preset:** *"Which integrations failed overnight and need action?"* (reworded) →
   **cache hit · semantic**, 0 tokens. "Same question, other words — matched by Atlas Vector
   Search." Ask it **about a minute after** the first question (look at the context layers in
   between): a new answer is searchable once Atlas has embedded it (~15–60 s); asked sooner it
   goes to the LLM.
3. **Ask preset:** *"Does the Recruiting inbound US 'No file found' alert need action, or is it noise?"* → **real — needs
   action**: a daily feed expects a file every day, and none arrived; contact the vendor.
4. A reviewer learns something new: tab **Issues** → click the **INT-REC-IN-US · FILE-404** row (or
   pick it in **Details**) → scroll to the **Reviewer** box → **Mark as noise** (the note says the vendor paused the feed for the holiday).
   Back to **Ask the assistant** → ask the same preset again → **revalidated · sources changed
   since it was answered** → now **noise**, with the reviewer's reason. "The cached answer knew which
   analyses it was built on. One changed, so it was checked again — it doesn't repeat
   yesterday's answer."
5. *(Optional)* **Ask preset** *"What failed overnight that needs action?"* again → also
   **revalidated**, and no longer lists the Recruiting file.

**What MongoDB does / what the app does**
- **MongoDB:** conversation memory as LangGraph checkpoints (MongoDBSaver); tonight's analyses by
  plain query; earlier incidents by hybrid search; the cached answer and the analyses it depends
  on in the same database.
- **App:** the context layers and their token budgets, recording each analysis's revision with the
  answer, the reviewer's correction, and the "is it still current?" check.

## 5. Accuracy and cost per day

Tab **Accuracy & cost**.

1. The four numbers on top, all nights, first pass (before any reviewer correction):
   **Accuracy, every warning/error** (~99.8%, against the 80% target) — every one of ~2,000
   warnings/errors graded, the rule-filtered ones included; **Issues the LLM analysed** (e.g.
   *62/63*) — the fair measure of the model, because reused analyses were validated by a reviewer;
   **Real problems missed** (0) and **False alarms** (a few events). "Your two failure modes, counted
   separately: we didn't miss a real problem, and the one false alarm was on the first night,
   before there was any history — the morning review corrected it and it didn't come back."
   (Check the table under the chart for which night it was.)
   *If asked "isn't the review cheating?":* "The simulated reviewer uses the answer key, so we
   also ran it with no review at all: the model alone got 94.5% of the issues it saw for the
   first time, still missed no real problem, and raised 10 false-alarm events in a week." (All
   numbers: `VALIDATION.md`.)
2. **Cost / accuracy ladder** — every row graded on the **same** ~280 warnings/errors of last
   night; each row adds one step to the previous (validated over 7 regenerations, gpt-4o-mini —
   `VALIDATION.md`; row 1 depends on the weekday: ~68% on a Monday, ~87–90% on a Sunday):

   | Step | Accuracy | Missed | False alarms | LLM calls | $ / day |
   |---|---|---|---|---|---|
   | LLM on every warning/error | 68–90% | 0–2 | 18–101 | ~280 | ~$0.06 |
   | + noise filter (rules) | 97–100% | 0–4 | 0 | ~60 | ~$0.013 |
   | + group duplicates | 98–100% | 0 | 0 | ~14 | ~$0.003 |
   | + context (hybrid + rerank) | 100% | 0 | 0 | ~14 | ~$0.004 |
   | + answer cache | 100% | 0 | 0 | ~10 | ~$0.003 |

   "Sending everything to the LLM is the most expensive and the least accurate — dozens of false
   alarms. The rules remove those for free; grouping lets the model see 35 identical errors as
   one problem instead of guessing at each. Context costs a little more per call: on the verdict
   alone it adds little here, its value is the cause and the fix — the right runbook, when it was
   last confirmed. The cache takes the cost back down."
   *Why row 1 swings by weekday:* seeing each event alone, the model calls most "0 records,
   nothing to process" deltas real on a Monday (it expects data) and few on a Sunday. The rules
   remove exactly those for free.
3. "Cost per day is a dial: how much reaches the LLM, how much context, the cache — and the
   model you choose (a larger model scales these numbers by its price)."

**What MongoDB does / what the app does**
- **MongoDB:** `token_ledger`, `turns` and `incidents` in one database; the ladder and cost per day
  are aggregations.
- **App:** capturing tokens per call, the list-price table, comparing with the answer key, the
  ladder's five configurations.

## 6. Near real time — the same cost logic per event

"Overnight is what you need today. Here's closer to real time, on the same data and the same
steps." Tab **Live (near real time)** → **Start live feed (~26 s)**. Talk while it runs:

1. "A **change stream** on the events collection hands each new warning or error to a worker —
   the moment it's written. Successes are filtered out by the stream itself, on the server."
2. Watch the counters: **Filtered by rules** grows (no LLM), **Grouped** grows (repeats of an
   issue already open today: count + 1, no LLM).
3. Cards appear: **INT-PAY-IN-US VAL-1301** and **INT-TAX-OUT-US TLS-090** → **reused · 0 LLM
   calls · $0**, verdict about **0.2 s** after the event — "validated last night, so today it's
   answered from the cache".
4. **INT-TIM-IN-US VAL-1405** (a locked pay period — never seen before) → **analysed now · 1 LLM
   call**, verdict about **3 s** after the event; then its count climbs to **× 6** with no more
   LLM calls.
5. Final counters: ~120 events → 4 issues → **1 LLM call**. Optional: expand **Event stream**
   — every warning/error and the step that handled it.

**What MongoDB does / what the app does**
- **MongoDB:** the change stream (filtered on the server), the resume token stored in MongoDB, the
  atomic "count + 1" on today's open issue, and the same cache and retrieval as overnight.
- **App:** the worker loop (`live.py`, ~100 lines); the feed is simulated for the demo.

## 7. Near real time from the terminal

`./demo live` runs the same feed and change-stream worker as the Live tab and prints each event
with the step that handled it.

## Resetting

`./demo setup` regenerates the data, removes corrections, the runbook v2 and the caches.

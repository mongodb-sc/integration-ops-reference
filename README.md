# Integration Ops Assistant — a reference architecture with MongoDB Atlas as the context layer

> **Reference architecture only — not for production use, and not supported.**
> This repository shows one way to build the pattern with MongoDB Atlas. It is not a MongoDB
> product, is not covered by any MongoDB support agreement or SLA, and is provided "as is" under
> the MIT license (no warranty). Review, test and harden anything you reuse — see *Production
> considerations* in the README.

An assistant that reads the night's integration events (synthetic, Workday-style HR-system
integrations), filters the false positives, groups what's left into issues, explains each real
one with a likely cause and fix, and writes the 8 am digest — with **MongoDB Atlas as the
context layer**: events, past analyses, the team's runbooks and taxonomy, reusable LLM answers,
the token ledger and the evaluation all in one database, searched and aggregated where they live.

- **How it connects to MongoDB, feature by feature:** [`ARCHITECTURE.md`](ARCHITECTURE.md)
- **What to change to adapt it (prompts, rules, thresholds, environment):** [`CONFIGURATION.md`](CONFIGURATION.md)
- **A guided tour of the app:** [`WALKTHROUGH.md`](WALKTHROUGH.md)
- **How every number was checked:** [`VALIDATION.md`](VALIDATION.md)
- **Slides:** [`docs/slides/`](docs/slides) — architecture: use case, swim lane, connection points,
  MongoDB objects (collections, indexes, search), configuration map (`architecture-slides.pptx`, editable; regenerate with `make_architecture_slides.py`);
  overview and how the numbers are computed (`integration-ops-slides.pptx`)

![Architecture](docs/slides/architecture-morning-digest.png)

## Quickstart

Prerequisites:
- **MongoDB Atlas** cluster, MongoDB **8.3+** (native `$rerank`; `$rankFusion` needs 8.0+), with
  **Automated Embedding** (GA on Atlas; on M10+ enable storage auto-scaling) and Atlas Search.
  A dedicated database user with readWrite on the database you choose.
- An **LLM**: OpenAI, any OpenAI-compatible gateway, or **Azure OpenAI** (see below).
- Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env          # fill in MONGODB_URI and the LLM settings
./demo doctor                 # checks MongoDB (version) and the LLM
./demo setup                  # synthetic data + 7 nights of triage + the cost/accuracy ladder (~5 min)
./demo start                  # the app on http://localhost:8507
./demo live                   # near real time in the terminal: feed + change-stream worker (~30 s)
./demo rehearse               # every walkthrough step through the real UI, PASS/FAIL (~10 min)
./demo validate               # recompute every number the app shows (115 checks)
```

`./demo setup --weekend` (or `--last-night YYYY-MM-DD`) makes the newest night a Sunday or a date.
Everything is written to one database (`OPS_DB_NAME`, default `integration_ops`); `./demo setup`
regenerates it.

### Choosing the LLM (OpenAI, a gateway, or Azure OpenAI)

The provider is configuration (`context_layer/llm.py`, `.env.example`):

| `LLM_PROVIDER` | Settings |
|---|---|
| `openai` | `LLM_API_KEY`, `LLM_MODEL` |
| `gateway` — any OpenAI-compatible endpoint, e.g. **Azure API Management** in front of Azure OpenAI | `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_API_KEY_HEADER` (e.g. `api-key`; omit for `Authorization: Bearer`), `LLM_MODEL` |
| `azure_openai` — **Azure OpenAI directly** | `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`, `AZURE_OPENAI_API_VERSION`, and `LLM_API_KEY` — or Microsoft Entra ID: `AZURE_OPENAI_USE_ENTRA_ID=true` after `uv sync --extra azure` (uses `DefaultAzureCredential`: `az login`, managed identity, …) |

`LLM_MODEL` is also the name used to price tokens (`context_layer/ledger.py`, list prices — edit
`PRICES` for your contract). The measurements in this repo used **gpt-4o-mini through an
OpenAI-compatible gateway**; the Azure OpenAI path uses LangChain's `AzureChatOpenAI` and was not
run against a live Azure resource by the authors — run `./demo doctor` to check yours.

### Synthetic data

50 HR-system integrations (EIBs, Core Connectors and Studio-style integrations to payroll,
benefits, banks and other vendors), about 2,300 events a night (~70,000 a month), with a
hidden answer key used only for measuring accuracy. To use your own events, write them to
`integration_runs` with the same fields (see the data model) and set `signature` at write time
with `integration_ops/ingest.py`.

## Goals and how they're measured

| Goal | Measure | Where |
|---|---|---|
| At least **80% accuracy** | Share of issues whose verdict (real issue or noise) and category match the answer key, **before** any reviewer correction | Accuracy & cost tab; `incidents.correct` |
| Less **mental load** on ~70,000 events/month | Events → warnings/errors → filtered by rules (events) + issues → "needs a person" + "judged noise by the LLM"; the numbers add up on screen | Morning digest tab |
| **Cost per day** | LLM list-price cost of the night, from the token ledger | Accuracy & cost tab; `turns`, `token_ledger` |
| Overnight is enough; **closer to real time** is a bonus | The same steps per event from a MongoDB change stream: seconds from event to verdict, LLM calls only for new issues | Live (near real time) tab; `./demo live` |

Measured on the synthetic data (gpt-4o-mini through an OpenAI-compatible gateway), first pass — before any
reviewer correction — and **validated** over 7 regenerations with different data and weekdays
(details, method and limits: [`VALIDATION.md`](VALIDATION.md); re-check any time with
`./demo validate`):

- **Every warning/error graded** (~2,000 over 7 nights, rule-filtered ones included):
  **99.75–99.95%** correct; **0 real problems missed** in every run; **1–5 false-alarm events** a week.
- **Issues the LLM analysed on their night** (not reused): **62/63–63/64 (98.4%)** with the morning
  review loop; **94.5% (69/73) with no review at all** — the model alone.
- About **$0.003 per night**. Near real time: **0.1–0.2 s** for a known issue, **2.3–3.3 s** for a new one.

Cost / accuracy ladder on the last night — every row graded on the **same ~280 warnings/errors**:

| Configuration (each step keeps the previous) | Accuracy | Missed (events) | False alarms (events) | LLM calls | $ / day |
|---|---|---|---|---|---|
| 1. LLM on every warning/error | 68–70% (Mon) – 87–90% (Sun) | 0–2 | 18–101 | ~283 | $0.060 |
| 2. + noise filter (rules, no LLM) | 97–100% | 0–4 | 0 | ~62 | $0.013 |
| 3. + group duplicates | 98–100% | 0 | 0 | 14 | $0.003 |
| 4. + context (hybrid search + rerank) | 100% | 0 | 0 | 14 | $0.004 |
| 5. + answer cache (validated, ≤ 7 days) | 100% | 0 | 0 | 10 | $0.003 |

How it's graded: every event has a hidden answer-key label (real or noise, and for a real problem
its category). A rule-filtered event is correct if it's noise; an event inside an analysed issue is
correct if the issue's verdict (and, for a real problem, its category) matches that event's label.
Every row runs on the whole night — no sampling. Numbers vary run to run (the LLM isn't
deterministic). The absolute dollars are small because the model is small (gpt-4o-mini list
prices); a larger model scales them by its price. Context's main value is the quality of the
cause and fix (right runbook, last confirmed), which verdict-level grading doesn't measure.

## Data model (database `integration_ops`)

| Collection | One document per | Notes |
|---|---|---|
| `integrations` | integration | system, vendor, direction, type, region, **schedule** (daily / weekdays / monthly), owner |
| `integration_runs` | event | day, time, integration, status, code, message, `signature` (normalized message, set at write time), records; `_truth` = answer key (never sent to the LLM); `live: true` = today's near-real-time events |
| `incidents` | analysed issue per night | signature, count, sample log lines, the LLM's JSON analysis (and `original_analysis` if a reviewer corrected it), status (candidate → validated), `rev` (revision counter), cache decision, tokens, cost, `correct` (issue) and `events_correct` / `events_missed` / `events_false_alarm` (every event against its own label); embedded (Automated Embedding — GA on Atlas) and full-text indexed — **the memory of past incidents**. A `$jsonSchema` validator rejects an analysis without the expected shape (verdict, category, severity, summary, confidence 0–1); the triage then stores it as "needs review" |
| `knowledge` | knowledge entry version | the **category taxonomy** (terms), runbooks, known issues, guidelines; versioned; seeded / proposed / approved |
| `semantic_cache` | cached analysis or answer | guard fields, status, `as_of` (produced / last validated), deps (knowledge versions used); vector index pre-filters on scope, status and `as_of`, so only usable, fresh answers are candidates |
| `nights` | night | `rev`: goes up when the night's set of issues or their verdicts change |
| `token_ledger`, `turns` | LLM call, analysis/turn | tokens and cost; `turns.data_day` = the night analysed |
| `triage_runs`, `ladder_runs` | run | counts, accuracy, cost per configuration |
| `fix_actions` | "Run the fix" request | demo stub: what was requested, by whom, when (nothing is executed) |
| `live_state`, `live_log` | live worker, processed event | near real time: counters + the change stream's **resume token**; one entry per warning/error with the step that handled it |
| `conversation_checkpoints` | chat user | the chat conversation (LangGraph + MongoDBSaver, latest checkpoint only) |
| `checkpoints`, `reviews` | (human review) | LangGraph workflow state, review queue |

## The pipeline (one night, cheapest steps first)

1. **Signature (no LLM, at write time).** `ingest.py` strips worker IDs, cost centers, dates,
   file names, hosts and numbers from each message when the event is written and stores it as
   `integration_runs.signature`, so "Cost_Center_ID 'CC-4821' not found for worker W123456"
   and the same error for 34 other workers look identical. (MQL can match a regex but not
   replace with one, so this one step is done once at ingestion rather than at every read.)
2. **Noise filter + 3. Group — one aggregation (no LLM).** `Triage.issues_pipeline`: a `$facet`
   counts the night, `$lookup`s each event's integration (its schedule), evaluates the noise
   rules as one `$switch` (a retry that succeeded, a zero-record delta, "no file" on a day the
   schedule doesn't expect one, a 503 inside the vendor's maintenance window — ~80% of
   warnings/errors stop here) and `$group`s the rest by (integration, signature): 35 events
   become one issue. The same rule expression classifies each event in live mode.
4. **Answer cache.** An earlier analysis of the *same* issue is reused if a person
   validated it and it's ≤ 7 days old. "Same" is enforced by **guard fields** —
   integration, direction and error code must match (and, for file errors, weekday vs
   weekend) — so "no file on Saturday" (noise) never answers "no file on Tuesday" (missing
   file). An older analysis,
   or one built on a runbook that has a newer version, is **revalidated**: the LLM gets
   the old analysis and the newer context and confirms or updates it.
5. **Context.** For a new or stale issue: the integration's schedule and owner, its 7-day
   run history (one aggregation), similar **past incidents** and the most relevant
   **runbooks / known issues / guidelines** — retrieved with `$rankFusion` (vector +
   full text + **recency**) and reranked with `$rerank`, newest first.
6. **LLM.** One call per issue; structured JSON: real_issue, category, severity, summary,
   likely_cause, fix, confidence, evidence, last_confirmed, new_category.
7. **Store.** The analysis becomes an incident (searchable tomorrow night); the call and
   its cost go to the ledger.
8. **Morning review (feedback loop).** A person validates or corrects each analysis
   (in the demo: "Simulate morning review", which uses the answer key). Validated
   analyses are what the cache reuses; corrections teach tomorrow's context.
9. **Digest.** Real issues first (severity, then volume), "new since yesterday" flags, and
   the noise summary — the 8 am email. Each card opens a **troubleshooting page**
   (`troubleshoot.py`): the card, a **Run the fix** action (a demo stub that records the request in
   `fix_actions`), the schedule, 7-day run history, the runbooks the analysis used
   (`incidents.knowledge_used`), earlier nights of the same issue, and every event message of the
   issue, expandable to the full event (the answer key is never shown).
10. **Ask the assistant.** Chat answers are grounded in **every analysis of the night** (a plain
    query — "what failed overnight" must see all of them, each with an explicit NEEDS ACTION / NO
    ACTION verdict), **related earlier incidents** (hybrid search over earlier nights) and the
    **runbooks** (only runbooks: the verdicts already applied the guidelines, so general guidance
    can't contradict them). Answers are cached per night. A cached answer records the
    analyses it used (id + revision) and the night's revision; if a reviewer corrects one or
    a re-run changes it, the answer is **revalidated** instead of repeated. Revisions are
    counters on the documents (`incidents.rev`, `nights.rev`, `$inc` on every change), so the
    check is two indexed `$in` queries. A reworded question is matched by **Atlas Vector
    Search** only (no application-side text matching): calibrated thresholds 0.74 (reuse) and
    0.72 (revalidate); a new cached answer becomes searchable 15–60 s after it's written
    (Automated Embedding is asynchronous) — see VALIDATION.md §6.

## Near real time (`live.py`, tab **Live**, `./demo live`)

The same steps run **per event** instead of once a night. A **change stream** on
`integration_runs` delivers each new warning/error to a worker (successes are dropped by the
stream's own `$match`, on the server); per event, cheapest first:

1. **Noise rule** → counted, no LLM.
2. **Group** → same integration + signature as an issue already open today: `count + 1`,
   new sample line, no LLM (`find_one_and_update` on the open incident).
3. **Answer cache** → a validated analysis of the same issue (guard fields as overnight) is
   reused: verdict in well under a second, $0.
4. **LLM** → only for an issue it hasn't seen, with the same context as the overnight run
   (schedule, run history, past incidents, runbooks): verdict in ~3 seconds.

The demo feed writes ~120 events in ~26 s: successes, noise, two problems that were analysed
and validated last night (reused), a known connectivity failure (reused, then grouped) and one
problem that never occurs in the overnight data (`VAL-1405`, a locked pay period: analysed by
the LLM, then its 5 repeats grouped). Measured: 4 issues, 1 LLM call; verdicts 0.1–0.2 s
after the event for reused issues and ~3 s for the new one.

The worker stores the stream's **resume token** in `live_state` after each event, so a
restarted worker continues after the last event it processed (`LiveRunner.start(resume=True)`).
The trade-off: LLM calls spread over the day instead of one batch — with the cache, the extra
cost is only for issues that are actually new.

**Where the worker runs in production** — the demo runs it as a thread in the app. Options, all
reading the same change stream:

| Option | Fits when | Notes |
|---|---|---|
| A small service (container / Azure Container Apps / Functions with a long-running host) running `LiveRunner` | You want the Python pipeline as is | You operate it; it keeps its resume token in MongoDB, so restarts and redeploys lose nothing |
| **Atlas Trigger** (database trigger on `integration_runs` insert) | Serverless, no service to run | Runs JavaScript Atlas Functions: the rules and grouping port directly (they're MQL); the LLM call is an HTTPS request from the function. Atlas manages the change stream and its resume point |
| **Atlas Stream Processing** | Events arrive on Kafka / Azure Event Hubs (Kafka endpoint) before MongoDB | Filters and windows the stream (e.g. drop successes, group repeats in a time window) and writes to MongoDB; the LLM step still runs in a service or trigger |

## The instructions the LLM gets

The prompt is in `triage.py` (`SYSTEM_PROMPT`). Walk through it in this order; each part
answers a question teams usually ask.

**1. "How does it know what's noise?"** The rules catch the obvious noise *before* the LLM
(cheaper and deterministic). The prompt states the team's definition of noise for what's
left — transient errors that recovered, no data on a day none was expected, maintenance
windows — and the exceptions that make it hard: *"No file found" on a day the schedule
expects a file is a real missing file*; *a certificate expiring within 60 days is real
even though tonight's run completed.* Those sentences are **team policy, written down**:
in testing, the model's accuracy on certificate warnings went from wrong to right when the
policy was added to the instructions and to a shared guideline.

**2. "Who decides the categories?" — creating the taxonomy.** MongoDB stores and embeds
the taxonomy; it doesn't invent it. The categories are `term` entries in the shared
`knowledge` collection (seeded by the team: authentication, data_validation, missing_file,
certificate, …, plus the noise categories). The prompt gives the model the current
taxonomy and tells it to *pick a category from it, or set "other" and propose a new term —
a short key and a one-sentence definition, general enough to reuse — and never one that
already exists*. A proposal is stored as `proposed`; it's used only after a person approves
it (Knowledge tab), when it becomes the newest version. So the taxonomy grows from real
incidents, under human control, and every analysis uses the same words — which is what
makes grouping, the cache and the digest consistent.

**3. "How do you keep it from giving yesterday's answer?" — the bias toward freshness.**
Freshness is enforced in three places, so it doesn't depend on the model alone:
- **Retrieval** ranks recent incidents higher (a recency input in `$rankFusion`, with its
  own weight) and shows the model each past incident's date, age and status, newest first.
- **The cache** reuses only validated analyses ≤ 7 days old whose runbooks haven't changed;
  anything else is revalidated with the newer context.
- **The prompt** tells the model to *prefer the most recent validated fix and say when it
  was last confirmed; to flag a fix older than 30 days as possibly outdated; when past
  incidents disagree, to trust the newest and mention the change; and to prefer the current
  runbook version over old incident notes.* Demo: "Publish runbook v2" → re-run the night →
  the credential analysis is revalidated against v2.

**4. "Can I trust it?"** The prompt limits the model to the evidence it's given (log lines,
schedule, history, past incidents, knowledge), asks it to say what the logs don't confirm,
and to return a confidence. The answer key measures accuracy every night; the morning
review closes the loop. Structured JSON (not prose) is what makes the verdict, category
and severity measurable and the digest sortable.

**5. "What does severity mean?"** Defined in the prompt — high: payroll/banking/tax money
or many workers; medium: one vendor feed blocked; low: a warning or preventive — so the
digest order means the same thing every morning.

## Files

| File | What |
|---|---|
| `data.py` | integrations catalog, error templates with the answer key, the generator, planted incidents, seed knowledge (taxonomy, runbooks, guidelines) |
| `ingest.py` | what's computed when an event is written: the normalized message (`signature`) |
| `triage.py` | the pipeline: noise rules + grouping (one aggregation), cache, context, LLM prompt, incidents (with a `$jsonSchema` validator), revisions, review simulation, digest, chat context |
| `live.py` | near real time: simulated feed + change-stream worker |
| `troubleshoot.py` | the per-issue troubleshooting page |
| `run.py` | CLI: setup, 7 nights with review, cost/accuracy ladder |
| `app.py` | the web app (port 8507) |
| `WALKTHROUGH.md` | a guided tour of the app, step by step |
| `scripts/rehearse.py` | `./demo rehearse`: every walkthrough step through the real UI, PASS/FAIL |
| `scripts/validate.py` | `./demo validate`: recomputes every number from MongoDB |
| `context_layer/` | the reusable context-layer library: cache policy, hybrid retrieval, knowledge, token ledger, conversation memory, context assembly |

## MongoDB features used, and what's application code

Reviewed 2026-12-10 against the MongoDB features teams most often rebuild themselves
(embeddings, hybrid search, rerank, TTL, versioning, change streams, checkpoints). Native:

| Need | MongoDB feature used |
|---|---|
| Embeddings | Automated Embedding (Voyage), GA on Atlas — no embedding code |
| Similar incidents, runbooks | `$vectorSearch` + `$search`, fused by `$rankFusion` with a recency pipeline, then `$rerank` |
| Reworded chat questions | `$vectorSearch` on cached answers, pre-filtered on scope, status and freshness |
| Noise rules, grouping, funnel counts | one aggregation (`$facet`, `$lookup`, `$switch` with `$regexMatch`, `$group`, `$firstN`) |
| 7-day run history, accuracy, cost per day | aggregations |
| Revisions for cache dependencies | counters on the documents (`$inc`), checked with `$in` |
| Knowledge versions | multi-document transaction + unique partial index (one latest version per key) |
| Shape of LLM output | `$jsonSchema` validator on `incidents` |
| Expiry | TTL indexes (cache, conversations) |
| Near real time | change streams (server-side `$match`), resume token stored in MongoDB |
| Live grouping | atomic `find_one_and_update` (`$inc`, `$push` with `$slice`) |
| Chat memory, durable review | LangGraph `MongoDBSaver` |

Application code, deliberately: the normalized message (`ingest.signature` — needs regex
replace), the noise rules' *definitions* (team policy, expressed as MQL), the cache reuse rules
(validated only, guard fields, age), the prompt, review flow, digest layout, price table.
Not native yet: `MongoDBSaver.prune` isn't implemented in `langgraph-checkpoint-mongodb` 0.5,
so older conversation checkpoints are deleted with one query (the code calls `prune` first and
falls back).

## Production considerations — what this reference does not do

This is a reference architecture for learning and evaluation, **not production software, and
unsupported** (no support commitment, SLA or maintenance promise; issues and pull requests may
not be answered). If you build on it, at least:

- **Security**: add authentication and authorization to the app (it has none, and a single demo
  user); keep secrets in a secret store, not `.env`; use least-privilege database users, private
  networking (Private Link / peering) and TLS; review the prompts for prompt-injection exposure.
- **Data**: replace the synthetic generator with your own ingestion; decide retention (TTL, Online
  Archive) and what may be sent to the LLM; the answer key and `_truth` fields exist only for evaluation.
- **Reliability**: run the nightly job and the live worker as managed services with retries,
  monitoring and alerting (the demo runs the worker as a thread in the app); size the cluster and
  search nodes for your volume; handle LLM rate limits and outages.
- **Quality**: label a sample of your own events and measure with `./demo validate` before trusting
  any accuracy number; recalibrate the vector-score thresholds for your data and embedding model.
- **Operations**: pin dependencies, scan them for vulnerabilities, and keep MongoDB, drivers and
  LangChain/LangGraph versions current; "Run the fix" is a stub.

## Limits

- The data and its answer key are synthetic, so the absolute accuracy (and the 100% of the noise
  rules) won't transfer as is — see VALIDATION.md §4. To measure on real logs: label a sample,
  load it, and run the same `./demo validate`.
- Severity, cause and fix text aren't graded; the "Run the fix" button only records the request.
- This is a reference, not a product: no authentication, one demo user, a local Streamlit app, no support.

## License

MIT — see [`LICENSE`](LICENSE). Third-party dependency licenses: [`BACKEND_LICENSES.md`](BACKEND_LICENSES.md).

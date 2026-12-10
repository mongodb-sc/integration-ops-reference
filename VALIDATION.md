# Validation of the numbers — Integration Ops Assistant

> Reference architecture only — not for production use and not supported. All numbers come from
> synthetic data; see §4 for what they do and don't say.

Every number the app, `WALKTHROUGH.md`, `README.md` and the slides show was recomputed
independently and repeated on different data. Validated 2026-12-08 on MongoDB Atlas 9.0.9,
gpt-4o-mini through an OpenAI-compatible gateway.

```bash
./demo validate                    # recompute every displayed number + compare with the app
./demo validate variance --dates 2026-12-07 --seed 11 [--reps N] [--no-review]
./demo validate live --runs 3      # near-real-time latency
./demo validate cache              # chat cache: vector-search scores + indexing delay
```

Results are stored in `integration_ops.validation_runs` (`./demo setup` doesn't clear them).

## 1. Recompute and compare — 115 of 115 checks pass

`scripts/validate.py numbers` starts from the raw events and their answer-key labels — not
from the triage's counters — and checks, for each of the 7 nights:

| Check | How |
|---|---|
| Every warning/error is accounted for once | each event is either inside exactly one issue (same integration, code and normalized message) or was filtered by a rule; issue counts equal their events |
| Events, warnings/errors, rule-filtered, issues | counted from `integration_runs` / `incidents`, compared with the stored run |
| Accuracy, missed, false alarms | every event graded against its own label, using the **first-pass** analysis (`original_analysis` when a reviewer corrected it) |
| LLM-analysed issues correct | issues analysed by the LLM that night (not reused), against each issue's majority label |
| Cost | LLM calls of the nightly run read from `token_ledger`, re-priced from the provider-reported tokens and the price table, compared with the stored cost; every call has provider-reported input and output tokens |
| Saved tokens (reused cards) | equal the tokens of the earlier analysis that was reused |
| Ladder | every row graded on the same events; row 1 = one call per warning/error, row 2 = warnings − rule-filtered, rows 3–4 = one call per issue, row 5 = the nightly run |
| The app | Streamlit AppTest reads the Morning digest and Accuracy & cost metrics and compares them with the recomputed values |

Night by night it also confirmed: no issue mixes events with different labels (0 of 73), and
the rule-filtered events are all noise — **by construction** of the synthetic data (see §4).

## 2. Repeated on different data

Each line is a full regeneration: 7 nights of data, the nightly triage with the simulated morning
review, the ladder. `seed` = the data generator seed (same seed = same events);
"last night" = the newest night.

| Data | Last night | Every warning/error | Missed | False alarms (events) | Issues the LLM analysed | Real issues caught | $ / night |
|---|---|---|---|---|---|---|---|
| seed 7 | Mon 12-07 (3 runs) | 99.75% (all 3) | 0 | 5 | 62/63 | 38/38 | $0.0027–0.0028 |
| seed 7 | Sun 12-06 | 99.90% | 0 | 2 | 62/63 | 38/38 | $0.0028 |
| seed 11 | Mon 12-07 | 99.81% | 0 | 4 | 63/64 | 38/38 | $0.0028 |
| seed 23 | Sun 12-06 | 99.95% | 0 | 1 | 63/64 | 38/38 | $0.0027 |
| seed 7, **no review** | Mon 12-07 | 99.50% | 0 | 10 | **69/73 (94.5%)** | 38/38 | $0.0032 |

Ladder (last night, every row graded on the same warnings/errors):

| Configuration | Monday nights | Sunday nights |
|---|---|---|
| 1. LLM on every warning/error | 67.5–69.6%, 86–101 false alarms | 86.6–90.5%, 18–36 false alarms |
| 2. + noise filter (rules) | 100%, 0 false alarms | 97.1–98.6%, 0 false alarms, up to 4 missed |
| 3. + group duplicates | 100% | 98.2–100% |
| 4. + context (hybrid search + rerank) | 100% | 100% |
| 5. + answer cache | 100% | 100% |

**Why row 1 differs so much by weekday.** With no rules and no grouping, the LLM sees each
event alone. On a Monday it called 81 of 91 *"Delta file … contains 0 records; nothing to
process"* events real (it expects data on a weekday) and all 5 "No file found" events from
monthly feeds; on a Sunday only 18 of 80 empty deltas. It's the night's mix and the weekday, not
randomness: repeat runs on the same data move by about 2 points.

**Run-to-run variation** (same data, same night): 0 points on the headline accuracy, about 2
points on ladder row 1 on Mondays and about 4 points on Sundays.

## 3. Near real time (live feed, 3 runs each)

| | Verdict after the event |
|---|---|
| Known issue, reused from a validated analysis | 0.1–0.2 s (9 issues) |
| New issue, analysed by the LLM | 2.3–3.3 s (15 issues, median 2.8–3.0 s) |

Each feed: 120 events → 3 filtered by rules, 9 grouped, 4 issues → 3 reused and 1 LLM call (with
the review); with no validated analyses (no-review data), 4 LLM calls.

## 6. Chat cache: vector search only (2026-12-10)

Reworded chat questions are matched by Atlas Vector Search alone (the application-side lexical
"near" tier was removed). `./demo validate cache` stores the six chat presets as cached
answers, waits until they're searchable, and scores seven rewordings against all of them
(voyage-4 Automated Embedding, vector search score), twice:

| | Score |
|---|---|
| A rewording vs the question it rewords (7) | 0.754–0.832 |
| A rewording vs a different question (35) | at most 0.706 |
| New cached answer searchable after | 25–32 s (single probes: 17–54 s) |

Thresholds in `run.py`: **reuse at ≥ 0.74**, **revalidate at 0.72–0.74** (the LLM checks the
earlier answer). The overnight analyses keep 0.84 (they're matched exactly by normalized
question anyway). Trade-off: a reworded question asked within about a minute of the first one
is a miss, because the first answer isn't embedded yet; the demo rehearsal waits for it. The
exact tier (same normalized question) is a plain indexed query and is consistent immediately.

The overnight pipeline after moving noise rules and grouping into one aggregation reproduced
the same funnel on the same data (e.g. 2,316 → 283 → 221 filtered → 14 issues) and
`./demo validate` passed 115/115.

## 4. What the numbers do and don't say

- **The answer key is synthetic.** Every event comes from a template with a known verdict. The
  rules were written for the noise templates, so the rule-filtered events are 100% correct by
  construction. On real logs, label a sample and run the same harness.
- **The simulated morning review uses the answer key.** It validates correct analyses and
  corrects wrong ones, and later nights reuse those validated analyses (and see them as past
  incidents). That's the feedback loop working as designed — but it means reused issues are
  correct *by construction*. Judge the model by **issues the LLM analysed**: 98.4% with the review
  loop, **94.5% without any review** (the model alone, first time it sees each issue).
- **Grading.** An event is correct if the verdict (real or noise) matches its label and, for a
  real problem, the category matches. The category of a noise verdict isn't graded — in the
  validated data all 34 noise issues also had the right noise category, so it doesn't inflate
  the score. A group could mix labels; in the data none did, and each event is graded against
  its own label anyway.
- **Severity, cause and fix text aren't graded.** Context's main value is there (right runbook,
  last confirmed); verdict grading doesn't measure it.
- **Cost** is list price for gpt-4o-mini ($0.15 / $0.60 / $0.075 per 1M input / output / cached
  input tokens, OpenAI list price) applied to the tokens the provider reported. The gateway's
  actual billing may differ. MongoDB cluster cost is separate (billed per hour, not per query).
- **Saved tokens** on a reused card = what the original analysis cost, not an estimate of what
  tonight's analysis would have cost.
- **Volume:** 2,308 events a night on average (~69,000 a month); 81.9% of the warnings/errors are
  filtered by rules ("~80%").

## 5. Claims checked against these results

| Claim (where) | Validated value |
|---|---|
| ~2,300 events a night, ~70,000 a month (script, README, slides) | 2,300–2,335 a night; 2,308 average × 30 = 69,236 |
| ~80% of warnings/errors filtered by rules (script, slides) | 77–85% per night, 81.9% overall |
| ~14 issues, ~9 need a person, ~5 judged noise by the LLM, last night (script) | 14 / 9 / 5 (Monday, seed 7) |
| Above the 80% target (script) | 99.5–99.95% of every warning/error; 94.5–98.4% of LLM-analysed issues |
| 0 real problems missed (script, README) | 0 in every run |
| False alarms "a few events" (script) | 1–5 events with review, 10 without |
| ~$0.003 a night (script, README) | $0.0027–0.0028 with review, $0.0032 without |
| Reused card: ~1,400 tokens saved, ~1,600 tokens / $0.0003 per new analysis (script) | payroll card 1,427 saved (reused cards 1,282–1,427); new analyses 1,015–1,784 tokens (median 1,461), ~$0.0003 |
| Night total: ~10 calls, ~16k tokens, ~$0.003, reused 4 → ~5.5k saved (script) | 10 calls, 15,760 tokens, $0.0032, 4 reused, 5,482 saved |
| Live: ~0.2 s reused, ~3 s new (script, README) | 0.1–0.2 s and 2.3–3.3 s |
| Ladder table (script, README) | ranges in §2 |

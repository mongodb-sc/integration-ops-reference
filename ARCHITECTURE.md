# Architecture — where the application connects to MongoDB

> **Reference architecture only — not for production use, and not supported.**
> This repository shows one way to build the pattern with MongoDB Atlas. It is not a MongoDB
> product, is not covered by any MongoDB support agreement or SLA, and is provided "as is" under
> the MIT license (no warranty). Review, test and harden anything you reuse — see *Production
> considerations* in the README.

The Integration Ops Assistant has three parts with clear ownership:

- **MongoDB Atlas remembers and computes**: every event, analysis, runbook, cached answer and
  LLM call is a document; search, embeddings, reranking, aggregation, change streams, expiry
  and validation run in the database.
- **The application orchestrates**: the order of the steps, the team's rules (what's noise,
  when an earlier answer may be reused), the prompt, and the screens. It keeps no state of its own.
- **The LLM reasons** about one issue at a time — only when nothing cheaper can answer.

![Architecture](docs/slides/architecture-morning-digest.png)

This document lists every **connection point**: what the application asks MongoDB to do, the
code that does it, and why it's done in the database. File references are to this repository.

## 1. Collections (one database, `OPS_DB_NAME`)

| Collection | One document per | Written by | Read by |
|---|---|---|---|
| `integrations` | integration (schedule, owner, direction) | data generator | the noise rules (`$lookup`), context, troubleshooting |
| `integration_runs` | event (status, code, message, **`signature`**) | data generator / live feed, via `ingest.prepare` | the triage aggregation, run history, change stream, troubleshooting |
| `incidents` | analysed issue per night (LLM JSON, status, `rev`, tokens, cost, grading) | `Triage._store_incident` | digest, chat context, past-incident search, troubleshooting, accuracy |
| `knowledge` | version of a runbook / known issue / guideline / taxonomy term | `KnowledgeStore.upsert`, `approve` | context retrieval, cache dependencies |
| `semantic_cache` | reusable LLM answer (status, guard fields, `as_of`, deps) | `MemoryStore.cache_store`, `cache_validate` | `MemoryStore.cache_decide` |
| `token_ledger`, `turns` | LLM call, analysed issue or chat turn | `LedgerCallback`, `Ledger.record_turn` | cost per day, the ladder, validation |
| `triage_runs`, `ladder_runs`, `nights` | nightly run, ladder, night revision | `Triage.run_day`, `run.ladder`, `Triage.bump_night` | Accuracy & cost tab, chat dependencies |
| `conversation_checkpoints`, `conversation_writes` | chat thread (LangGraph checkpoint) | `MongoDBSaver` via `Conversation.ask` | the chat's history window |
| `live_state`, `live_log`, `fix_actions` | live worker state (resume token), processed event, "Run the fix" request | `LiveRunner`, troubleshooting page | Live tab, troubleshooting page |

### Indexes, search indexes and other MongoDB objects

Slide: [`docs/slides/mongodb-objects.png`](docs/slides/mongodb-objects.png).

| Collection | Indexes | Atlas Vector Search / Search | Other |
|---|---|---|---|
| `integration_runs` | `day+status` · `integration+ts` · `day+integration+signature` | — | change stream (live mode) |
| `incidents` | `day+integration` · `run_id` | `incidents_vector_index` (autoEmbed voyage-4 on `text`; filters `integration`, `status`, `real_issue`, `code`) · `incidents_text_index` | `$jsonSchema` validator |
| `knowledge` | `kind+key+version` · `status+created_at` · `one_latest_per_key` (unique, partial on `is_latest: true`) | `knowledge_vector_index` (filters `kind`, `status`, `is_latest`) · `knowledge_text_index` | writes in transactions |
| `semantic_cache` | TTL `created_at` 14 d · `user_id+norm` · `scope+norm` | `semantic_cache_vector_index` (filters `user_id`, `scope`, `status`, `as_of`) | — |
| `token_ledger`, `turns` | `turn_id+call_index` · `created_at` · `day+agent` · `user_id+created_at` | — | — |
| `conversation_checkpoints`, `conversation_writes` | unique thread/checkpoint · TTL `created_at` 90 d | — | created by `MongoDBSaver` |
| `short_term_memory`, `long_term_memory` | TTL 7 d · `user_id` · `user_id+norm` (unique, partial) | vector (autoEmbed) + text index on each | library features |

Totals: 19 collections, 9 Atlas Search / Vector Search indexes, 4 TTL indexes, 2 unique partial
indexes, 1 schema validator. The other collections (`integrations`, `triage_runs`, `ladder_runs`,
`nights`, `validation_runs`, `live_state`, `live_log`, `fix_actions`, `agent_metadata`) are small and
use only `_id`.

## 2. Connection points

### Ingestion — `integration_ops/ingest.py`
- **`prepare(event)`** stores `signature`, the message with IDs, numbers, dates, hosts and file
  names removed. MQL can *match* a regular expression but not *replace* with one, so this is
  done once when the event is written, not at every read. Everything after this is MongoDB.

### Noise filter + grouping — one aggregation
- **`Triage.issues_pipeline`** (`integration_ops/triage.py`) — `$match` the night → `$facet`:
  - `total`: `$count`
  - `noise` / `issues`: `$lookup` the integration (its schedule) → `$set` day of week / month
    (`$dateFromString`, `$dayOfWeek`) → **`$switch`** over the noise rules (`NOISE_RULES`, written
    as MQL: `$regexMatch`, `$eq`, `$in`) → rule-filtered events, and **`$group`** by
    (integration, signature) with `$sum`, `$firstN` (sample lines), `$min` / `$max` (times).
- **`classify_stages`** is the same rule expression; live mode runs it on one event.
- Why in MongoDB: 2,300 events become ~14 issues without leaving the database; the rules are
  data-shaped (they need the schedule), so `$lookup` + `$switch` is the natural place.

### Context for the LLM — `Triage.context_block`
- **Run history**: `Triage.run_history` — `$match` integration + 7 days → `$group` by day and code.
- **Similar past incidents**: `Triage.past_incidents` → **`hybrid_search`** (`context_layer/retrieval.py`):
  ```
  $rankFusion { vector: $vectorSearch (Automated Embedding, query text),
                text:   $search (Atlas Search, exact codes and names),
                recent: $match + $sort by date }            weights per input
  → $rerank (Voyage rerank-2.5 on the fused candidates) → $limit
  ```
  one query on the live `incidents` collection; tonight's incidents are searchable as soon as
  their embeddings exist (no indexer, no copy).
- **Runbooks and guidelines**: `KnowledgeStore.search` — the same hybrid query on `knowledge`,
  pre-filtered on `is_latest` and status; only entries the reranker scores ≥ 0.40 go into the
  prompt and are recorded as **dependencies** of the analysis.
- **Embeddings**: Automated Embedding indexes (`MemoryStore._ensure_autoembed_index`,
  `type: autoEmbed`, model voyage-4). There is no embedding code in the application.

### Reusing earlier answers — `MemoryStore.cache_decide` (`context_layer/memory.py`)
- Candidates are filtered **in the query**: scope, `status ∈ reuse statuses`, `as_of ≥ now −
  horizon` — first a plain indexed lookup on the normalized question, then **`$vectorSearch`**
  on the question with the same conditions as pre-filters.
- The reuse **rules** are application code (`context_layer/cache_policy.py`, `decide`): guard
  fields must match (integration, direction, code, weekday/weekend for file errors), only
  validated answers for overnight analyses, older than 7 days → re-check, a dependency changed →
  re-check. MongoDB holds the metadata next to the answer, so the check needs no second system.
- **Dependencies**: knowledge entries → `KnowledgeStore.all_current` (one `count_documents`
  with `$in` on `is_latest`); incidents and nights → **`ops_deps_current`** compares the
  `rev` counters (`$inc`-ed on every change) with two `$in` queries.
- Thresholds (vector score, voyage-4): chat reuse ≥ 0.74, re-check 0.72–0.74; overnight 0.84.
  A new answer is searchable after its embedding exists (~15–60 s) — VALIDATION.md §6.

### Storing analyses — `Triage._store_incident`
- `find_one_and_replace` with `upsert` (a stable `_id` per night + integration + signature, so
  re-running a night updates in place and search indexes don't churn).
- A **`$jsonSchema` validator** (`INCIDENT_SCHEMA`, set in `Triage.setup`) enforces the shape of
  the LLM's analysis (verdict, category, severity enum, summary, confidence 0–1); a rejected
  analysis (error 121) is stored as "needs review".
- `rev` goes up only when the analysis changes; `nights.rev` when the night's verdicts change.

### Shared knowledge — `context_layer/knowledge.py`
- **`upsert` / `approve`** run in a **multi-document transaction**: the current version is
  retired and the new one written together. A **unique partial index** (`one_latest_per_key`,
  `is_latest: true`) guarantees one current version per entry.

### Cost and accuracy — `context_layer/ledger.py`, `integration_ops/triage.py`
- Every LLM call is written to `token_ledger` when it ends (provider-reported tokens, list-price
  cost); every analysed issue or chat turn to `turns`.
- Cost per day, the Accuracy & cost tab and the ladder are **aggregations** (`Ledger.cost_per_day`,
  `nightly_runs`, `accuracy_report`), next to the outcomes they measure.

### Chat — `context_layer/agent.py` `MemoryAgent.chat`, `integration_ops/triage.py` `ops_layers`
- Tonight's issues by plain query (all of them, with verdicts), related earlier incidents by
  hybrid search, runbooks by hybrid search — assembled with a token budget per layer.
- Conversation memory: a one-node **LangGraph** graph checkpointed with **`MongoDBSaver`**
  (`context_layer/conversation.py`); TTL on idle threads; only the newest checkpoint is kept.

### Near real time — `integration_ops/live.py`
- **Change stream** on `integration_runs` with a server-side `$match` (new, not successful);
  the **resume token** is saved in `live_state` after each event.
- Per event: the noise rule (`classify_stages`), then an atomic **`find_one_and_update`**
  (`$inc` count, `$push` with `$slice`) into today's open issue, else the cache, else the LLM.
- Production options for the worker: a small service, an Atlas Trigger, or Atlas Stream
  Processing in front — see README "Near real time".

### Expiry and housekeeping
- **TTL indexes**: cached answers (`created_at`, 14 days), conversations (90 days).
- Search indexes are created and waited for by `MemoryStore.setup` / `wait_until_ready`.

## 3. Sequence of one night

```
integration_runs ──(1 aggregation: $lookup, $switch rules, $group)──► issues
   for each issue:
     semantic_cache ──(exact lookup / $vectorSearch, pre-filtered)──► reuse? ──yes──► incident ($0)
        │no
     integrations, integration_runs ──(aggregation: 7-day history)──┐
     incidents ──($rankFusion + $rerank)──────────────────────────────┤ prompt ─► LLM ─► JSON
     knowledge ──($rankFusion + $rerank, score ≥ 0.40)────────────────┘           │
                                                    token_ledger ◄── tokens, cost ┘
     incidents ◄── upsert ($jsonSchema validated, rev) ;  semantic_cache ◄── answer (candidate)
morning review ──► incidents (validated/corrected, rev++) ; semantic_cache (validated, as_of)
digest / chat / Accuracy & cost ──► queries and aggregations on the same collections
```

## 4. What stays application code (on any stack)

The normalized message (needs regex replace), the definitions of the noise rules (team policy,
expressed as MQL), the cache reuse rules, the prompt and the taxonomy instructions, the review
flow, the digest and the screens, the price table. These are about the same size whatever the
database; the difference MongoDB makes is that they run against **one copy of the data**, with
search, embeddings, reranking, streaming and metering built in.

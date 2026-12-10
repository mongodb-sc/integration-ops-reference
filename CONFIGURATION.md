# Configuration — what you can change, and where

> **Reference architecture only — not for production use, and not supported.**
> This repository shows one way to build the pattern with MongoDB Atlas. It is not a MongoDB
> product, is not covered by any MongoDB support agreement or SLA, and is provided "as is" under
> the MIT license (no warranty). Review, test and harden anything you reuse — see *Production
> considerations* in the README.

Everything domain-specific lives in a few named places. The MongoDB plumbing (collections,
indexes, aggregations, search) doesn't change when you adapt the rules to your own logs.
Slide version: [`docs/slides/configuration.png`](docs/slides/configuration.png).

## 1. Environment (`.env`, template in `.env.example`)

| Variable | Default | Meaning |
|---|---|---|
| `MONGODB_URI` | — (required) | Atlas connection string. Use a dedicated database user (see "Database user" below). |
| `OPS_DB_NAME` | `integration_ops` | Database everything is written to. `./demo setup` drops and regenerates its data. |
| `LLM_PROVIDER` | `openai` | `openai` · `gateway` (any OpenAI-compatible endpoint, e.g. Azure API Management) · `azure_openai` |
| `LLM_MODEL` | `gpt-4o-mini` | Model name sent to the provider, and the name used to price tokens. |
| `LLM_API_KEY` | — | Key for the provider (not needed for `azure_openai` with Entra ID). |
| `LLM_BASE_URL` | — | `gateway` only: the OpenAI-compatible `/v1` URL. |
| `LLM_API_KEY_HEADER` | `Authorization: Bearer` | `gateway` only: header name for the key, e.g. `api-key`. |
| `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT` | — | `azure_openai` only. |
| `AZURE_OPENAI_API_VERSION` | `2024-10-21` | `azure_openai` only. |
| `AZURE_OPENAI_USE_ENTRA_ID` | `false` | `true` = `DefaultAzureCredential` instead of a key (`uv sync --extra azure`). |

Code: `context_layer/llm.py`. Not tested by the authors against a live Azure OpenAI resource.

## 2. What the LLM is told

| What | Where | Notes |
|---|---|---|
| Triage instructions | `integration_ops/triage.py` · `SYSTEM_PROMPT` | Noise policy (incl. "no file on an expected day is real", certificate rule), taxonomy pick-or-propose, freshness rules, evidence only, severity, the JSON fields. Changing the JSON fields means changing `INCIDENT_SCHEMA` too. |
| What goes into each triage prompt | `triage.py` · `Triage.context_block`, `Triage.analyse` | Schedule, 7-day run history, up to 4 past incidents, up to 3 runbooks/guidelines with rerank score ≥ `RELEVANT`, the taxonomy, up to 3 sample log lines. |
| Chat persona | `integration_ops/run.py` · `PERSONA` | How the assistant answers; "the overnight analyses are the source of truth". |
| Chat context | `triage.py` · `ops_layers`; `run.py` · `make_agent(layer_budgets=…)` | Tonight's issues (budget 2,500 tokens), related earlier incidents (800), runbooks only (500, `knowledge_kinds=("runbook",)`, `knowledge_limit=2`). |
| Chat preset questions | `integration_ops/app.py` · `PRESETS` | |
| Other library prompts | `context_layer/agent.py` (fact extraction, session summary, knowledge proposals) | General-purpose agent features; see "Recommended changes" in the README. |

## 3. The team's rules

| What | Where | Default |
|---|---|---|
| Normalized message | `integration_ops/ingest.py` · `_SIG_RULES` | Regexes for URLs, worker IDs (`W` + 6 digits), cost centers (`CC-…`), file names, dates, ISU names, hosts, numbers — **written for the synthetic data; adapt to your formats**. |
| Noise rules | `triage.py` · `NOISE_RULES`, `_OFFDAY` | Retry succeeded · zero-record delta (`FILE-000`) · no file (`FILE-404`) on a day the schedule doesn't expect one · 503 in the Saturday maintenance window. MQL expressions in one `$switch`. |
| Guard fields (what "the same issue" means) | `triage.py` · `Triage._guards` | integration, direction, error code; plus weekday/weekend for `FILE-*` codes. |
| Overnight reuse | `triage.py` · `TriageConfig`, `Triage.analyse` | Only `validated` answers, ≤ 7 days, vector score ≥ 0.84 (re-check 0.80–0.84), knowledge versions unchanged. |
| Knowledge relevance | `triage.py` · `RELEVANT` | 0.40 rerank score: below it a runbook isn't used or recorded as a dependency. |
| Chat reuse | `run.py` · `make_agent` | Vector score ≥ 0.74 reuse, 0.72–0.74 re-check, guard field = the night, ≤ 7 days (horizon 14). Calibrated for voyage-4 on this domain — recalibrate with `./demo validate cache`. |
| Severity scale | `SYSTEM_PROMPT` + `INCIDENT_SCHEMA` | high / medium / low / none. |
| "Run the fix" actions | `integration_ops/troubleshoot.py` · `FIX_ACTIONS` | One action per category; a **stub** that records the request in `fix_actions`. Wire it to your integration platform's API. |

## 4. Retrieval, models, storage — `context_layer/config.py` · `MemoryConfig`

| Setting | Default here | Notes |
|---|---|---|
| `embedding_model` | `voyage-4` | Automated Embedding model in every vector index. Changing it rebuilds (re-embeds) the indexes. |
| `rerank_model` | `rerank-2.5` | `$rerank` model. |
| `fusion_weights` | vector 1.0 · text 1.0 · recent 0.5 (incidents: recent 1.0) | `$rankFusion` input weights. |
| `semantic_cache_ttl_days` | 14 | TTL index on cached answers. |
| `conversation_ttl_days`, `conversation_limit`, `conversation_max_messages` | 90 · 8 · 40 | Chat history: TTL, messages sent to the model, messages kept. |
| `TriageConfig.workers` | 6 | Parallel LLM calls per night (mind your rate limits). |
| Index names | `incidents_vector_index`, `incidents_text_index`, `knowledge_*_index`, `semantic_cache_vector_index` | Created by `./demo setup` (`Triage.setup`, `MemoryStore.setup`). |
| Analysis shape | `triage.py` · `INCIDENT_SCHEMA` | `$jsonSchema` validator on `incidents`. |
| Prices | `context_layer/ledger.py` · `PRICES` | List prices per 1M tokens (input, output, cached input). Edit for your contract. |

## 5. Data, knowledge, evaluation

| What | Where | Notes |
|---|---|---|
| Integrations catalog, schedules | `integration_ops/data.py` · `SYSTEMS`, `integrations()` | Synthetic. |
| Error templates + answer key | `data.py` · `TEMPLATES`, `SUBTLE_NOISE`, `MISSING_FILE` | Each template has the true verdict and category (`_truth` on the event). |
| Planted story | `data.py` · `PLANTED` | The incidents the walkthrough relies on. |
| Taxonomy, runbooks, guidelines (seed) | `data.py` · `CATEGORIES`, `SEED_KNOWLEDGE` | At run time they live in `knowledge` (versioned; the app approves / rejects proposals). |
| Ladder configurations | `run.py` · `LADDER` | The cost/accuracy steps. |
| Live feed | `integration_ops/live.py` · `SCRIPT`, `FEED_SECONDS` | Simulated events for the Live tab. |

## Look and feel — `.streamlit/config.toml`

The dark MongoDB theme (colors, fonts, badge palette) and toolbar settings. Streamlit reads it from
the folder the app is started in — `./demo start` starts it from the repo root. Without it the app
falls back to Streamlit's light theme under the app's dark custom CSS. `./demo doctor` checks it's
there; `tests/test_ui_conventions.py` checks it's the dark theme and that Markdown text escapes `$`
(two unescaped `$` in one string render as LaTeX).

## Database user

`./demo setup` creates collections, search indexes and a validator (`collMod`), so it needs a user
with **dbAdmin + readWrite** on `OPS_DB_NAME` (or Atlas "Read and write to any database" plus
search index management). The running app (`./demo start`) only needs **readWrite**.

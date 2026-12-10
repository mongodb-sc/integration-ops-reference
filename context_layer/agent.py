"""MemoryAgent built on LangChain with MongoDB Atlas as the memory layer.

The agent uses LangChain primitives end to end:

- The LLM is a LangChain chat model (OpenAI, an OpenAI-compatible gateway or Azure OpenAI — see ``llm.py``).
- Conversation memory is LangGraph persistence: a one-node chat graph checkpointed
  in MongoDB with ``MongoDBSaver`` (see ``conversation.py``).
- Long-term and short-term memory use ``MongoDBAtlasVectorSearch`` with Atlas
  Automated Embedding (``AutoEmbeddings``) — keyless, server-side embeddings.

Higher-level behaviors (automatic fact extraction, dynamic personas, and
multi-agent collaboration) are implemented on top of those primitives.
"""

import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from bson import ObjectId

from . import cache_policy as CP
from .config import AgentConfig, MemoryConfig
from .context import Layer, assemble
from .ledger import Ledger, LedgerCallback
from .llm import get_chat_model
from .memory import MemoryStore, format_source

logger = logging.getLogger(__name__)


def _strip_code_fences(text: str) -> str:
    """Remove ```json ... ``` fences an LLM may wrap around JSON output."""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1] if "\n" in t else t
        if t.endswith("```"):
            t = t[: -3]
        if t.lstrip().lower().startswith("json"):
            t = t.lstrip()[4:]
    return t.strip()


class MemoryAgent:
    """An AI agent with MongoDB-backed memory, powered by LangChain."""

    # Default summarization cadence; overridden by MemoryConfig.summary_every_n_turns.
    SUMMARY_EVERY_N_TURNS = 3

    def __init__(
        self,
        name: str,
        persona: str,
        mongo_uri: str,
        llm_api_key: str,
        llm_provider: str = "openai",
        llm_model: Optional[str] = None,
        collaborators: Optional[list[str]] = None,
        memory_config: Optional[MemoryConfig] = None,
        embedding_model: str = "voyage-4",
        show_sources: bool = True,
    ):
        if memory_config is None:
            memory_config = MemoryConfig(embedding_model=embedding_model)

        self._config = AgentConfig(
            name=name,
            persona=persona,
            mongo_uri=mongo_uri,
            llm_api_key=llm_api_key,
            llm_provider=llm_provider,
            llm_model=llm_model,
            collaborators=collaborators or [],
            embedding_model=embedding_model,
        )

        self.name = name
        self.persona = persona
        self.collaborators = list(self._config.collaborators)
        # When True, memory provenance is annotated in the system prompt.
        self.show_sources = show_sources
        # Stored memories (with source labels) injected into the last chat turn.
        self.last_context: list[dict] = []
        # True if the most recent chat() answer came from the semantic cache.
        self.last_cache_hit: bool = False
        # "exact" | "semantic" | None — how the last cache hit was matched.
        self.last_cache_hit_kind: Optional[str] = None
        # How often to summarize (aggressive summarization keeps prompts small).
        self._summary_every = getattr(
            memory_config, "summary_every_n_turns", self.SUMMARY_EVERY_N_TURNS
        )

        self._llm = get_chat_model(llm_provider, llm_api_key, llm_model)
        self._memory = MemoryStore(
            mongo_uri=mongo_uri,
            db_name=self._config.db_name,
            config=memory_config,
        )
        self._turns: dict[str, int] = {}
        # Context-layer features (see MemoryConfig): ledger, cache v2, layers.
        self.model_name = getattr(self._llm, "model_name", None) or llm_model or ""
        self.ledger: Optional[Ledger] = None
        self._cb: Optional[LedgerCallback] = None
        if self._memory.config.ledger_enabled:
            self.ledger = Ledger(self._memory.db, self.name)
            self._cb = LedgerCallback(self.ledger, default_model=self.model_name)
        self.guardrails = None
        if self._memory.config.guardrails_enabled:
            from .governance import GuardrailStore
            self.guardrails = GuardrailStore(self._memory.db)
        self.last_governance: dict = {}
        self.last_held_answer: Optional[str] = None
        self.last_turn: Optional[dict] = None
        self.last_cache_decision: Optional[dict] = None
        self.last_layers: list[dict] = []
        self._last_deps: list = []
        self._last_question: dict[str, tuple[str, Optional[str]]] = {}

        self._setup()

    # ------------------------------------------------------------------ setup
    def _setup(self):
        status = self._memory.setup()
        if self.ledger is not None:
            self.ledger.setup()
        if self.guardrails is not None:
            self.guardrails.setup()
        model_name = getattr(self._llm, "model_name", None) or self._config.llm_model or ""
        self._memory.save_agent_metadata(
            name=self.name,
            persona=self.persona,
            llm_provider=self._config.llm_provider,
            llm_model=model_name,
            collaborators=self.collaborators,
        )

        failed = [s for s in status if s.get("status") in ("failed", "update_failed")]
        ok = [s for s in status if s.get("status") in ("created", "exists", "updated")]
        print(f"Agent: {self.name} → database '{self._config.db_name}'")
        if failed:
            print(f"  Vector indexes: {len(ok)}/{len(status)} configured. FAILED:")
            for f in failed:
                print(f"    - {f['name']}: {f.get('error')}")
        else:
            print(
                f"  Vector indexes: {len(ok)}/{len(status)} configured "
                f"(autoEmbed, model={self._memory.config.embedding_model}; "
                "may take ~1-2 min to finish building)"
            )
        print(
            "  Memory: conversation (LangGraph + MongoDBSaver checkpoints) + "
            "long/short-term (MongoDBAtlasVectorSearch, autoEmbed)"
        )

    # -------------------------------------------------------------- context
    @property
    def memory(self) -> MemoryStore:
        return self._memory

    @property
    def knowledge(self):
        """The shared knowledge store (None unless knowledge_enabled)."""
        return self._memory.knowledge

    def _layers(self, user_id: str, query: str, extra_layers: Optional[list] = None) -> list[Layer]:
        """Retrieve every context layer for this question (hybrid retrieval when on)."""
        layers: list[Layer] = []
        items = []
        for d in self._memory.search_long_term(user_id, query):
            meta = d.metadata or {}
            items.append({"text": self._annotate(d.page_content, meta), "raw": d.page_content,
                          "label": format_source(meta.get("source"), meta.get("source_ref")),
                          "meta": {"source": meta.get("source"), "source_ref": meta.get("source_ref"),
                                   "retrieval": meta.get("_retrieval")}})
        layers.append(Layer("user_facts", "What you know about this user:", items))

        items = [{"text": d.page_content, "raw": d.page_content, "label": "session summary",
                  "meta": {"retrieval": (d.metadata or {}).get("_retrieval"),
                           "created_at": (d.metadata or {}).get("created_at")}}
                 for d in self._memory.search_short_term(user_id, query)]
        layers.append(Layer("summaries", "Recent interactions with this user:", items))

        if self.knowledge is not None and self._memory.config.knowledge_limit > 0:
            items = []
            for k in self.knowledge.search(query, kinds=self._memory.config.knowledge_kinds,
                                           limit=self._memory.config.knowledge_limit):
                updated = k.get("updated_at")
                day = updated.date().isoformat() if isinstance(updated, datetime) else ""
                label = f"shared {k.get('kind')} · v{k.get('version')} · {k.get('status')}" + (
                    f" · updated {day}" if day else "")
                items.append({"text": f"{k.get('title')}: {k.get('text')}  ({label})", "raw": k.get("text"),
                              "label": label,
                              "meta": {"source": "knowledge", "knowledge_id": k.get("_id"),
                                       "kind": k.get("kind"), "key": k.get("key"),
                                       "version": k.get("version"), "retrieval": k.get("_retrieval")}})
            layers.append(Layer("knowledge", "Shared knowledge (newest versions):", items))

        for collab in self.collaborators:
            items = []
            for m in self._memory.collaborator_long_term(collab, user_id, query):
                meta = {"source": "collaborator", "source_ref": {"agent": m.get("agent")}}
                items.append({"text": self._annotate(m["content"], meta), "raw": m["content"],
                              "label": format_source("collaborator", meta["source_ref"]), "meta": meta})
            layers.append(Layer("collaborators", f"Shared knowledge from {collab}:", items))
        layers.extend(extra_layers or [])
        return layers

    def _build_system_prompt(self, user_id: str, query: str, extra_layers: Optional[list] = None) -> str:
        # Reset the per-turn record of which stored memories informed the answer.
        self.last_context: list[dict] = []

        parts = [
            f"You are an AI agent named {self.name}.",
            "",
            self.persona,
            "",
            "You have access to memories about this user and past conversations.",
            "When you learn something significant about the user (their work, skills,"
            " preferences, etc.), naturally incorporate it into your responses.",
        ]
        budgets = self._memory.config.layer_budgets
        layers = self._layers(user_id, query, extra_layers)
        if budgets is None:  # original behaviour: everything retrieved goes in
            budgets = {layer.name: 10 ** 9 for layer in layers}
        lines, report = assemble(layers, budgets)
        parts.extend(lines)
        self.last_layers = report
        self._last_deps = []
        for r in report:
            for item in r["items"]:
                meta = item.get("meta") or {}
                raw = item.get("raw") or item["text"]
                self.last_context.append({
                    "content": raw, "source": meta.get("source") or r["layer"],
                    "source_ref": meta.get("source_ref"), "label": item.get("label") or "",
                    "layer": r["layer"], "retrieval": meta.get("retrieval")})
                if meta.get("knowledge_id") is not None:
                    self._last_deps.append(meta["knowledge_id"])
                if meta.get("dep") is not None:   # application data the answer used (see chat())
                    self._last_deps.append(meta["dep"])
        return "\n".join(parts)

    def _record_context(self, content: str, metadata: Optional[dict]):
        """Record a memory that was injected into the prompt, with its source label."""
        meta = metadata or {}
        self.last_context.append(
            {
                "content": content,
                "source": meta.get("source"),
                "source_ref": meta.get("source_ref"),
                "label": format_source(meta.get("source"), meta.get("source_ref")),
            }
        )

    def get_last_context(self) -> list[dict]:
        """Return the stored memories (with source labels) injected into the
        most recent chat's system prompt. Empty if the answer relied only on the
        in-session conversation history (e.g. a just-learned fact not yet
        retrievable via vector search)."""
        return getattr(self, "last_context", [])

    def _annotate(self, content: str, metadata: Optional[dict]) -> str:
        """Append a source label to a memory line when source visibility is on."""
        if not self.show_sources or not metadata:
            return content
        label = format_source(metadata.get("source"), metadata.get("source_ref"))
        return f"{content}  ({label})" if label else content

    # ----------------------------------------------------------------- chat
    def _invoke_llm(self, label: str, messages) -> Any:
        if self._cb is not None:
            self._cb.label = label
            return self._llm.invoke(messages, config={"callbacks": [self._cb]})
        return self._llm.invoke(messages)

    def cache_scope(self, user_id: str) -> Optional[str]:
        if not self._memory.config.cache_scope_model_persona:
            return None
        return CP.scope_key(user_id, self.name, self.model_name, self.persona)

    def chat(self, user_id: str, message: str, *, guard_fields: Optional[dict] = None,
             extra_layers: Optional[list] = None,
             deps_current: Optional[Callable[[dict], bool]] = None) -> str:
        """Send a message and get a response (conversation stored in MongoDB).

        Order of checks, cheapest first:

        1. **Input guardrails** (``guardrails_enabled``) — e.g. a prompt-injection
           block; nothing else runs.
        2. **Answer cache** (see ``cache_decide``): **reuse** a still-good earlier
           answer (no LLM call), **revalidate** it (one LLM call with the old answer
           as context), or **miss**. Output guardrails are re-applied to reused
           answers, so a rule added later covers old answers too.
        3. **Approved models** and the **daily token budget** — checked only when the
           LLM is actually needed (a cache hit costs no tokens).
        4. LLM call with the assembled context, then **output guardrails** before the
           answer is shown or cached: block (nothing cached), redact, or review (the
           answer is held — cached with status ``held`` — until a person releases it).

        ``guard_fields`` are structured fields that must match for cache reuse;
        ``extra_layers`` adds application context to the prompt with a budget. An item in
        an extra layer can carry ``meta["dep"]`` (e.g. a record id and revision); it's
        stored with the cached answer, and ``deps_current(cached_doc)`` — the application's
        check — decides whether that data is unchanged. If not, the answer is revalidated.
        """
        from . import governance as G

        t0 = time.time()
        cfg = self._memory.config
        turn_id = self.ledger.new_turn_id() if self.ledger else None
        if self._cb is not None:
            self._cb.start_turn(turn_id, user_id)
        scope = self.cache_scope(user_id)
        self._last_question[user_id] = (message, scope)
        self.last_held_answer = None
        self.last_governance = gov = {}
        rules = self.guardrails.rules() if self.guardrails is not None else []

        def refuse(text: str, why: str, decision=None) -> str:
            self.last_cache_hit, self.last_cache_hit_kind = False, None
            d = decision or CP.CacheDecision(action="miss", reason=why)
            self.last_cache_decision = d.public()
            self.last_context, self.last_layers = [], []
            gov["refused"] = why
            self._record_turn(turn_id, user_id, message, text, d, t0)
            return text

        # 1) Input guardrails.
        if rules:
            gin = G.apply_rules(message, rules, "input")
            if gin.hits:
                gov["input"] = gin.public()
            if gin.action == "block":
                return refuse(G.block_message(gin, "question"), "input guardrail")

        # 2) Answer cache.
        kn = self.knowledge

        def current(doc: dict) -> bool:
            deps = doc.get("deps") or []
            if kn is not None and not kn.all_current([d for d in deps if isinstance(d, ObjectId)]):
                return False
            return deps_current(doc) if deps_current is not None else True

        decision = self._memory.cache_decide(
            user_id, message, scope=scope, guard_fields=guard_fields,
            deps_current=current if (kn is not None or deps_current is not None) else None)
        self.last_cache_hit = decision.action == "reuse"
        self.last_cache_hit_kind = decision.kind if self.last_cache_hit else None
        self.last_cache_decision = decision.public()

        if decision.action == "reuse":
            response = decision.doc.get("response")
            if rules:
                gout = G.apply_rules(response, rules, "output")
                if gout.hits:
                    gov["output"] = gout.public()
                if gout.action == "block":
                    response = G.block_message(gout)
                elif gout.action == "review" and decision.status != "validated":
                    response = G.review_message(gout)
                else:
                    response = gout.text
            self.last_context, self.last_layers = [], []
            self._record_turn(turn_id, user_id, message, response, decision, t0,
                              baseline=(decision.doc.get("orig_tokens", 0), decision.doc.get("orig_cost_usd", 0.0)))
            return response

        # 3) Policies that only matter when the LLM is called. If the LLM was only needed to
        # *revalidate* an earlier answer, serve that answer as it is (flagged) rather than
        # refuse — the question was already answered.
        def stale_or_refuse(text: str, why: str) -> str:
            if decision.action == "revalidate" and decision.doc is not None and decision.doc.get("response"):
                gov["served_stale"] = why
                d = CP.CacheDecision(action="reuse", kind=decision.kind, score=decision.score,
                                     reason=f"{decision.reason}; not rechecked ({why})", doc=decision.doc,
                                     age_days=decision.age_days, status=decision.status,
                                     checks=decision.checks)
                self.last_cache_hit, self.last_cache_hit_kind = True, d.kind
                self.last_cache_decision = d.public()
                self.last_context, self.last_layers = [], []
                response = decision.doc["response"]
                self._record_turn(turn_id, user_id, message, response, d, t0,
                                  baseline=(decision.doc.get("orig_tokens", 0),
                                            decision.doc.get("orig_cost_usd", 0.0)))
                return response
            return refuse(text, why, decision)

        if not G.model_allowed(self.model_name, cfg.approved_models):
            return stale_or_refuse(f"The model {self.model_name} isn't on the approved-models list "
                                   f"({', '.join(cfg.approved_models)}), so it wasn't called.",
                                   "model not approved")
        if cfg.daily_token_budget and self.ledger is not None:
            used = G.tokens_used_today(self.ledger.turns, self.name, user_id)
            gov["budget"] = {"used": used, "limit": cfg.daily_token_budget}
            if used >= cfg.daily_token_budget:
                return stale_or_refuse(
                    f"Today's token budget is used up ({used:,} of {cfg.daily_token_budget:,} tokens). "
                    "Questions already answered are still served from the cache.", "token budget")

        # 4) Miss or revalidate — build context and call the LLM.
        system_prompt = self._build_system_prompt(user_id, message, extra_layers)
        revalidating = decision.action == "revalidate" and decision.doc is not None
        if revalidating:
            age = decision.age_days
            system_prompt += (
                "\n\nAn earlier answer to a similar question is below"
                + (f" (from {age:.0f} days ago" if age is not None else " (")
                + f", status {decision.status}). Check it against the context above: keep what is"
                " still correct, update anything that changed, and say briefly what changed, if"
                " anything.\n---\n" + str(decision.doc.get("response"))[:4000] + "\n---")

        # Conversation memory: a LangGraph chat graph checkpointed in MongoDB (thread = user).
        if self._cb is not None:
            self._cb.label = "revalidate" if revalidating else "answer"
        result = self._memory.conversation.ask(self._llm, user_id, message, system=system_prompt,
                                               callbacks=[self._cb] if self._cb is not None else None)
        response = getattr(result, "content", None) or str(result)
        answer_calls = list(self._cb.calls) if self._cb is not None else []

        # Output guardrails before the answer is shown or cached.
        status, to_cache = "candidate", response
        if rules:
            gout = G.apply_rules(response, rules, "output")
            if gout.hits:
                gov["output"] = gout.public()
            if gout.action == "block":
                response, to_cache = G.block_message(gout), None
            elif gout.action == "review":
                self.last_held_answer = gout.text
                response, to_cache, status = G.review_message(gout), gout.text, "held"
            else:
                response = to_cache = gout.text

        if to_cache is not None:
            self._memory.cache_store(
                user_id, message, to_cache, scope=scope, model=self.model_name, guard_fields=guard_fields,
                deps=list(self._last_deps) or None,
                orig_tokens=sum(c["total"] for c in answer_calls),
                orig_cost_usd=sum(c["cost_usd"] for c in answer_calls),
                revalidated_from=decision.doc.get("_id") if revalidating else None, status=status)

        self._extract_and_store_user_facts(user_id, message)

        self._turns[user_id] = self._turns.get(user_id, 0) + 1
        if self._turns[user_id] >= self._summary_every:
            self._update_short_term_summary(user_id)
            self._turns[user_id] = 0

        self._record_turn(turn_id, user_id, message, response, decision, t0)
        return response

    def _question(self, user_id: str, question: Optional[str]) -> Optional[tuple[str, Optional[str]]]:
        if question:
            return question, self.cache_scope(user_id)
        return self._last_question.get(user_id)

    def release_held(self, user_id: str, by: str = "reviewer", question: Optional[str] = None) -> Optional[str]:
        """A reviewer releases the answer held by a ``review`` guardrail (for
        ``question``, default this user's last question): it becomes validated
        (reusable) and is returned."""
        q = self._question(user_id, question)
        if not q or not self._memory.cache_validate(user_id, q[0], scope=q[1], by=by):
            return None
        doc = self._memory.cache_latest(user_id, q[0], scope=q[1])
        if doc and self._memory.config.knowledge_extraction:
            self.propose_knowledge(q[0], doc.get("response", ""))
        return (doc or {}).get("response")

    def _record_turn(self, turn_id, user_id, question, response, decision, t0, baseline=None) -> None:
        calls = list(self._cb.calls) if self._cb is not None else []
        tokens = sum(c["total"] for c in calls)
        cost = round(sum(c["cost_usd"] for c in calls), 8)
        modes = sorted({(c.get("retrieval") or {}).get("mode") for c in self.last_context
                        if (c.get("retrieval") or {}).get("mode")})
        turn = {
            "_id": turn_id, "user_id": user_id, "question": question, "answer": (response or "")[:4000],
            "model": self.model_name, "cache": decision.public(),
            "llm_calls": len(calls), "calls": [{k: c[k] for k in ("label", "model", "input", "output",
                                                                    "cached_input", "total", "cost_usd")}
                                               for c in calls],
            "tokens": tokens, "cost_usd": cost,
            "baseline_tokens": baseline[0] if baseline else tokens,
            "baseline_cost_usd": round(baseline[1], 8) if baseline else cost,
            "context_layers": [{k: r[k] for k in ("layer", "tokens", "budget", "dropped")} | {
                "count": len(r["items"])} for r in self.last_layers],
            "retrieval_modes": modes, "seconds": round(time.time() - t0, 2),
            "governance": getattr(self, "last_governance", {}) or {},
        }
        self.last_turn = turn
        if self.ledger is not None and turn_id:
            self.ledger.record_turn(turn)

    def deny_held(self, user_id: str, by: str = "reviewer", question: Optional[str] = None) -> bool:
        """A reviewer denies the held answer (for ``question``, default this user's last
        question): it's marked rejected and never shown or reused."""
        q = self._question(user_id, question)
        return bool(q) and self._memory.cache_set_status(user_id, q[0], "rejected", scope=q[1], by=by)

    def validate_last_answer(self, user_id: str, by: str = "reviewer") -> bool:
        """Mark the answer to this user's last question as validated (and, with
        ``knowledge_extraction``, let the LLM propose shared-knowledge entries from it)."""
        q = self._last_question.get(user_id)
        ok = bool(q) and self._memory.cache_validate(user_id, q[0], scope=q[1], by=by)
        if ok and self._memory.config.knowledge_extraction:
            doc = self._memory.cache_latest(user_id, q[0], scope=q[1])
            if doc:
                self.propose_knowledge(q[0], doc.get("response", ""))
        return ok

    def propose_knowledge(self, question: str, answer: str) -> list[dict]:
        """Ask the LLM which reusable, org-wide knowledge a validated answer contains,
        and store each item as ``proposed`` (a person approves it before it's used).
        MongoDB stores and embeds the knowledge; this is where it's *created*."""
        kn = self.knowledge
        if kn is None or not answer:
            return []
        existing = ", ".join(sorted({f"{d['kind']}:{d['key']}" for d in kn.list()}))[:1500]
        prompt = f"""A reviewer validated the answer below. Turn the reusable part of it into
entries for the team's shared knowledge base, so the next person (or the assistant) can use
it without asking again.

Question: {question}
Validated answer: {answer[:3000]}

Entries that already exist (kind:key): {existing or "none"}

Instructions:
- Propose 1 or 2 entries. Most validated answers contain at least one: a definition (term),
  a rule or best practice (guideline), a problem with its cause and fix (known_issue), or
  steps to do something (runbook). Return [] only if the answer is purely about one person
  or one moment (e.g. a greeting, a personal preference).
- Use only what the validated answer says. Don't add facts, numbers or commands it doesn't
  contain.
- key: 2-5 lowercase words naming the topic (e.g. "delete all documents"). If the topic
  already exists above, reuse its key — that proposes an update.
- text: 1-3 sentences; for a runbook, short numbered steps. Keep exact commands and numbers.
Return only a JSON array of objects with keys kind, key, title, text."""
        try:
            result = self._invoke_llm("knowledge extraction", [
                ("system", "You curate a team's shared knowledge base. Only output valid JSON arrays."),
                ("human", prompt)])
            items = json.loads(_strip_code_fences(getattr(result, "content", "") or ""))
        except Exception as e:  # noqa: BLE001 - proposals are best effort
            logger.warning("knowledge proposal failed (nothing proposed): %s", e)
            return []
        out = []
        for it in items if isinstance(items, list) else []:
            if not (isinstance(it, dict) and it.get("kind") in ("term", "guideline", "known_issue", "runbook")
                    and it.get("key") and it.get("text")):
                continue
            out.append(kn.propose(it["kind"], it["key"], it["text"], title=it.get("title") or it["key"],
                                  metadata={"from_question": question[:300]}))
        return out

    def _extract_and_store_user_facts(self, user_id: str, user_message: str):
        # Extract from the user's message only (not the assistant response), so
        # the model doesn't re-derive the same facts from its own echoes each turn.
        extraction_prompt = f"""Analyze this user message and extract any significant facts about the user.

User message: {user_message}

Extract facts about the user such as their job/role, company, skills, preferences,
interests, or projects. Return a JSON array of complete-sentence facts.
If there are no significant facts, return an empty array: [].
Only return the JSON array, nothing else."""

        try:
            result = self._invoke_llm(
                "fact extraction",
                [
                    ("system", "You are a fact extraction assistant. Only output valid JSON arrays."),
                    ("human", extraction_prompt),
                ],
            )
            text = _strip_code_fences(getattr(result, "content", "") or "")
            facts = json.loads(text)
            if not isinstance(facts, list):
                return
            source_ref = {
                "session_id": user_id,
                "message": user_message[:200],
                "turn": self._turns.get(user_id, 0),
                "captured_at": datetime.now(timezone.utc),
            }
            self._store_facts(
                user_id, facts, category="user_fact", source="conversation", source_ref=source_ref
            )
        except Exception as e:  # noqa: BLE001 - the answer was already given; facts are a bonus
            logger.warning("fact extraction failed (no facts stored this turn): %s", e)

    def _store_facts(
        self,
        user_id: str,
        facts: list,
        category: str,
        source: str,
        source_ref: Optional[dict] = None,
    ) -> int:
        """Store extracted facts with provenance, applying dedup. Returns count stored."""
        stored = 0
        for fact in facts:
            if not (isinstance(fact, str) and len(fact) > 10):
                continue
            # Secondary, best-effort semantic dedup (vector search; may lag).
            existing = self._memory.search_long_term(user_id, fact, limit=1, with_score=True)
            if existing and existing[0][1] >= 0.9:
                continue
            # Primary dedup is exact-match inside store_long_term (lag-proof).
            if self._memory.store_long_term(
                user_id, fact, category=category, source=source, source_ref=source_ref
            ):
                stored += 1
        return stored

    def _update_short_term_summary(self, user_id: str):
        history = self._memory.conversation_messages(user_id)
        if not history:
            return
        convo = "\n".join(f"{m.type.upper()}: {str(m.content)[:200]}" for m in history[-10:])

        summary_prompt = f"""Summarize this conversation session concisely.

{convo}

Return JSON with a single key "summary" whose value is a 1-2 sentence summary.
Only return valid JSON."""

        try:
            result = self._invoke_llm(
                "summary",
                [
                    ("system", "You are a conversation summarizer. Only output valid JSON."),
                    ("human", summary_prompt),
                ],
            )
            data = json.loads(_strip_code_fences(getattr(result, "content", "") or ""))
            summary = data.get("summary")
            if summary:
                self._memory.store_short_term(user_id, summary)
        except Exception as e:  # noqa: BLE001
            logger.warning("session summary failed (none stored): %s", e)

    # -------------------------------------------------------- public methods
    def set_persona(self, new_persona: str):
        self.persona = new_persona
        self._config.persona = new_persona
        self._memory.update_agent_persona(new_persona)
        print(f"Agent {self.name}'s persona updated.")

    def set_source_visibility(self, on: bool):
        """Toggle whether memory provenance is annotated in the system prompt."""
        self.show_sources = bool(on)
        print(f"Source visibility {'ON' if self.show_sources else 'OFF'}.")

    @property
    def cache_enabled(self) -> bool:
        """Whether the semantic cache is currently active for this agent."""
        return self._memory.config.semantic_cache_enabled

    def set_cache_enabled(self, on: bool):
        """Toggle the semantic cache (reuse prior answers to skip LLM calls)."""
        self._memory.config.semantic_cache_enabled = bool(on)
        print(f"Semantic cache {'ON' if self.cache_enabled else 'OFF'}.")

    def store_user_memory(self, user_id: str, content: str, category: str = "general"):
        """Manually store a fact about a user in long-term memory."""
        self._memory.store_long_term(
            user_id,
            content,
            category=category,
            source="manual",
            source_ref={"added_by": user_id},
        )
        print(f"Memory stored for user {user_id} in category '{category}'.")

    def store_document_facts(
        self,
        user_id: str,
        text: str,
        url: Optional[str] = None,
        title: Optional[str] = None,
        doc_id: Optional[str] = None,
    ) -> int:
        """Extract facts about a user from a document and store them with a
        document citation (URL / title / doc id) as their source.

        Returns the number of new facts stored.
        """
        extraction_prompt = f"""Analyze this document and extract any significant facts about the user.

Document:
{text[:4000]}

Extract facts about the user such as their job/role, company, skills, preferences,
interests, or projects. Return a JSON array of complete-sentence facts.
If there are no significant facts, return an empty array: [].
Only return the JSON array, nothing else."""

        try:
            result = self._invoke_llm(
                "document extraction",
                [
                    ("system", "You are a fact extraction assistant. Only output valid JSON arrays."),
                    ("human", extraction_prompt),
                ],
            )
            facts = json.loads(_strip_code_fences(getattr(result, "content", "") or ""))
            if not isinstance(facts, list):
                return 0
        except Exception as e:  # noqa: BLE001
            logger.warning("document fact extraction failed: %s", e)
            return 0

        source_ref = {"url": url, "title": title, "doc_id": doc_id, "captured_at": datetime.now(timezone.utc)}
        stored = self._store_facts(
            user_id, facts, category="user_fact", source="document", source_ref=source_ref
        )
        print(f"Stored {stored} fact(s) for user {user_id} from document.")
        return stored

    def get_user_memories(self, user_id: str, limit: int = 50) -> list[dict]:
        return self._memory.get_user_long_term(user_id, limit)

    def get_user_summaries(self, user_id: str, limit: Optional[int] = None) -> list[str]:
        """Recent short-term summary texts (compressed older conversation)."""
        return self._memory.get_user_short_term(user_id, limit)

    def get_user_stats(self, user_id: str) -> dict:
        return self._memory.get_user_stats(user_id)

    def get_metadata(self) -> Optional[dict]:
        return self._memory.get_agent_metadata()

    def end_session(self, user_id: str):
        self._update_short_term_summary(user_id)
        self._turns[user_id] = 0
        print(f"Session ended for {user_id}. Summary saved to short-term memory.")

    def clear_user_memories(self, user_id: str, memory_type: Optional[str] = None):
        if memory_type == "conversation":
            self._memory.clear_user_conversation(user_id)
        elif memory_type == "short_term":
            self._memory.clear_user_short_term(user_id)
        elif memory_type == "long_term":
            self._memory.clear_user_long_term(user_id)
        else:
            self._memory.clear_user_all(user_id)
        print(f"Cleared {memory_type or 'all'} memories for user {user_id}.")

    def __repr__(self) -> str:
        return f"MemoryAgent(name='{self.name}', provider='{self._config.llm_provider}')"

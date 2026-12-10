"""Memory storage for context_layer using LangChain + MongoDB Atlas.

Memory is backed by the official ``langchain-mongodb`` integration:

- Conversation history: a LangGraph chat graph checkpointed in MongoDB with
  ``MongoDBSaver`` (see ``conversation.py``), with a TTL on idle conversations.
- Long-term and short-term memory: ``MongoDBAtlasVectorSearch`` using Atlas
  Automated Embedding (``AutoEmbeddings``) — embeddings are generated and managed
  server-side, so no client-side embedding API key is required.
"""

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from pymongo import ASCENDING, MongoClient
from pymongo.errors import BulkWriteError, DuplicateKeyError, OperationFailure

logger = logging.getLogger(__name__)


def normalize_fact(text: str) -> str:
    """Normalize a fact for exact-match deduplication.

    Lowercases, collapses whitespace, and strips trailing sentence punctuation
    so trivially-different phrasings of the same fact compare equal.
    """
    t = (text or "").strip().lower()
    t = re.sub(r"\s+", " ", t)
    return t.rstrip(".!?").strip()


def format_source(source: Optional[str], source_ref: Optional[dict] = None) -> str:
    """Return a concise, human-readable provenance label for a memory.

    Maps the stored ``source`` kind (and optional ``source_ref`` details) to a
    short string suitable for annotating memories in prompts or listings, e.g.
    ``from chat (2026-08-10)``, ``added manually``, ``from doc "Onboarding"``,
    ``from alice``. Legacy values ("auto", "auto_extracted") map to chat.
    Returns "" when nothing meaningful is known.
    """
    ref = source_ref or {}

    # Legacy v1 values.
    if source in ("auto", "auto_extracted"):
        source = "conversation"

    if source == "conversation":
        captured = ref.get("captured_at")
        day = None
        if isinstance(captured, datetime):
            day = captured.date().isoformat()
        elif isinstance(captured, str) and captured:
            day = captured[:10]
        return f"from chat ({day})" if day else "from chat"

    if source == "manual":
        return "added manually"

    if source == "document":
        title = ref.get("title")
        url = ref.get("url")
        doc_id = ref.get("doc_id")
        if title:
            return f'from doc "{title}"'
        if url:
            return f"from doc {url}"
        if doc_id:
            return f"from doc {doc_id}"
        return "from document"

    if source == "collaborator":
        agent = ref.get("agent")
        return f"from {agent}" if agent else "from collaborator"

    return source or ""

from langchain_core.messages import BaseMessage
from langchain_mongodb import MongoDBAtlasVectorSearch
from langchain_mongodb.embeddings import AutoEmbeddings

from langchain_core.documents import Document

from . import cache_policy as CP
from .config import AgentConfig, MemoryConfig
from .conversation import Conversation
from .knowledge import KnowledgeStore
from .retrieval import ensure_text_index, hybrid_search


class MemoryStore:
    """Handles all memory operations with MongoDB via LangChain."""

    CONVERSATION = "conversation_history"   # legacy (RunnableWithMessageHistory); cleared, not written
    SHORT_TERM = "short_term_memory"
    LONG_TERM = "long_term_memory"
    AGENT_METADATA = "agent_metadata"
    SEMANTIC_CACHE = "semantic_cache"

    LONG_TERM_INDEX = "long_term_vector_index"
    SHORT_TERM_INDEX = "short_term_vector_index"
    SEMANTIC_CACHE_INDEX = "semantic_cache_vector_index"
    # Atlas Search (full-text) indexes used by hybrid retrieval.
    LONG_TERM_TEXT_INDEX = "long_term_text_index"
    SHORT_TERM_TEXT_INDEX = "short_term_text_index"

    # Field that holds the embeddable text (and is autoEmbed-indexed).
    TEXT_KEY = "text"
    SESSION_KEY = "SessionId"

    def __init__(
        self,
        mongo_uri: str,
        db_name: str,
        config: Optional[MemoryConfig] = None,
    ):
        self.mongo_uri = mongo_uri
        self.db_name = db_name
        self.config = config or MemoryConfig()

        self._client = MongoClient(mongo_uri)
        self._db = self._client[db_name]

        self._conversation = self._db[self.CONVERSATION]
        self._short_term = self._db[self.SHORT_TERM]
        self._long_term = self._db[self.LONG_TERM]
        self._agent_metadata = self._db[self.AGENT_METADATA]
        self._semantic_cache = self._db[self.SEMANTIC_CACHE]

        # Conversation: LangGraph checkpoints in MongoDB (conversation_checkpoints / _writes).
        self.conversation = Conversation(self._client, db_name, history_limit=self.config.conversation_limit,
                                         max_messages=self.config.conversation_max_messages,
                                         ttl_days=self.config.conversation_ttl_days)

        self._embeddings = AutoEmbeddings(self.config.embedding_model)
        self._lt_store: Optional[MongoDBAtlasVectorSearch] = None
        self._st_store: Optional[MongoDBAtlasVectorSearch] = None
        self._sc_store: Optional[MongoDBAtlasVectorSearch] = None
        self.knowledge: Optional[KnowledgeStore] = None
        if self.config.knowledge_enabled:
            self.knowledge = KnowledgeStore(
                self._db, self._ensure_autoembed_index, hybrid=self.config.hybrid_retrieval,
                rerank=self.config.rerank, rerank_model=self.config.rerank_model,
                weights=self.config.fusion_weights)

    @property
    def db(self):
        return self._db

    def cache_policy(self) -> CP.CachePolicy:
        c = self.config
        return CP.CachePolicy(
            guards=c.cache_guards, extra_guard_words=tuple(c.cache_extra_guard_words),
            reuse_statuses=tuple(c.cache_reuse_statuses), max_age_days=c.cache_max_age_days,
            revalidate_threshold=c.cache_revalidate_threshold,
            hit_threshold_semantic=c.semantic_cache_threshold,
            horizon_days=c.cache_horizon_days)

    # ------------------------------------------------------------------ setup
    def _required_vector_indexes(self) -> list[tuple]:
        """(collection, index_name, filter_paths) for each vector index we need."""
        reqs = [
            (self._long_term, self.LONG_TERM_INDEX, ["user_id", "category", "source"]),
            (self._short_term, self.SHORT_TERM_INDEX, ["user_id"]),
        ]
        if self.config.semantic_cache_enabled:
            reqs.append((self._semantic_cache, self.SEMANTIC_CACHE_INDEX, ["user_id", "scope", "status", "as_of"]))
        return reqs

    def _vector_indexes_ready(self) -> bool:
        """True only if every required vector index already exists with all the
        expected filter fields (so a missing index or a needed migration falls
        through to the full setup path)."""
        for collection, name, filters in self._required_vector_indexes():
            try:
                found = next(
                    (idx for idx in collection.list_search_indexes() if idx.get("name") == name),
                    None,
                )
            except OperationFailure as e:
                logger.warning("couldn't list search indexes on %s: %s", collection.name, e)
                return False
            if not found:
                return False
            definition = found.get("latestDefinition") or found.get("definition") or {}
            current = {f.get("path") for f in definition.get("fields", []) if f.get("type") == "filter"}
            if any(f not in current for f in filters):
                return False
        return True

    def _wire_vector_stores(self) -> None:
        self._lt_store = self._vector_store(self._long_term, self.LONG_TERM_INDEX)
        self._st_store = self._vector_store(self._short_term, self.SHORT_TERM_INDEX)
        if self.config.semantic_cache_enabled:
            self._sc_store = self._vector_store(self._semantic_cache, self.SEMANTIC_CACHE_INDEX)

    def setup(self) -> list[dict]:
        """Create collections, TTL indexes, and autoEmbed vector search indexes.

        Fast path: if all collections and vector indexes already exist (with the
        expected filter fields), skip (re)building anything and just wire up the
        vector stores.
        """
        existing = self._db.list_collection_names()
        collections = [self.SHORT_TERM, self.LONG_TERM, self.AGENT_METADATA]
        if self.config.semantic_cache_enabled:
            collections.append(self.SEMANTIC_CACHE)

        # Already provisioned? Don't rebuild indexes at startup.
        if set(collections).issubset(set(existing)) and self._vector_indexes_ready():
            self._wire_vector_stores()
            return [
                {"name": name, "status": "exists"}
                for _, name, _ in self._required_vector_indexes()
            ] + self._setup_extras()

        for coll in collections:
            if coll not in existing:
                self._db.create_collection(coll)

        # TTL indexes on created_at (the conversation checkpoints get theirs from MongoDBSaver).
        self._short_term.create_index(
            "created_at", expireAfterSeconds=self.config.short_term_ttl_days * 86400
        )
        if self.config.semantic_cache_enabled:
            self._semantic_cache.create_index(
                "created_at", expireAfterSeconds=self.config.semantic_cache_ttl_days * 86400
            )
            # Fast, lag-proof exact-match lookups on the normalized query.
            self._semantic_cache.create_index([("user_id", ASCENDING), ("norm", ASCENDING)])
        # Helpful scalar indexes for direct lookups.
        self._long_term.create_index([("user_id", ASCENDING)])
        self._short_term.create_index([("user_id", ASCENDING)])
        # Enforce fact-level dedup: a user can't have two facts with the same
        # normalized text. Partial filter so legacy docs without `norm` are exempt.
        self._long_term.create_index(
            [("user_id", ASCENDING), ("norm", ASCENDING)],
            unique=True,
            partialFilterExpression={"norm": {"$exists": True}},
            name="uniq_user_norm",
        )

        status = [
            self._ensure_autoembed_index(
                self._long_term, self.LONG_TERM_INDEX, filters=["user_id", "category", "source"]
            ),
            self._ensure_autoembed_index(
                self._short_term, self.SHORT_TERM_INDEX, filters=["user_id"]
            ),
        ]
        if self.config.semantic_cache_enabled:
            status.append(
                self._ensure_autoembed_index(
                    self._semantic_cache, self.SEMANTIC_CACHE_INDEX, filters=["user_id", "scope", "status", "as_of"]
                )
            )

        self._wire_vector_stores()
        return status + self._setup_extras()

    def _setup_extras(self) -> list[dict]:
        """Indexes for the context-layer features (idempotent, cheap when present)."""
        status: list[dict] = []
        if self.config.hybrid_retrieval:
            status.append(ensure_text_index(self._long_term, self.LONG_TERM_TEXT_INDEX, self.TEXT_KEY,
                                            {"user_id": "token", "category": "token", "source": "token"}))
            status.append(ensure_text_index(self._short_term, self.SHORT_TERM_TEXT_INDEX, self.TEXT_KEY,
                                            {"user_id": "token"}))
        if self.config.semantic_cache_enabled:
            self._semantic_cache.create_index([("scope", ASCENDING), ("norm", ASCENDING)])
            # `as_of` = when the answer was produced or last validated (freshness filter).
            self._semantic_cache.update_many({"as_of": {"$exists": False}},
                                             [{"$set": {"as_of": {"$ifNull": ["$validated_at", "$created_at"]}}}])
        if self.knowledge is not None:
            status.extend(self.knowledge.setup())
        return status

    def wait_until_ready(self, timeout: float = 180, poll: float = 5) -> bool:
        """Block until every Atlas Search / Vector Search index this store uses is
        queryable (new indexes take ~1 minute to build). True if ready in time."""
        import time as _t
        cols = [self._long_term, self._short_term] + (
            [self._semantic_cache] if self.config.semantic_cache_enabled else []) + (
            [self.knowledge.col] if self.knowledge is not None else [])
        deadline = _t.time() + timeout
        while True:
            try:
                pending = [f"{c.name}.{i.get('name')}" for c in cols for i in c.list_search_indexes()
                           if not i.get("queryable")]
            except OperationFailure as e:
                logger.debug("couldn't list search indexes yet: %s", e)
                pending = ["?"]
            if not pending:
                return True
            if _t.time() >= deadline:
                return False
            _t.sleep(poll)

    def _hybrid_docs(self, collection, vector_index: str, text_index: str, query: str,
                     filters: dict, limit: int) -> list[Document]:
        docs, _ = hybrid_search(
            collection, query, vector_index=vector_index, text_index=text_index,
            path=self.TEXT_KEY, filters=filters, limit=limit, weights=self.config.fusion_weights,
            recency_field="created_at", rerank=self.config.rerank, rerank_model=self.config.rerank_model)
        out = []
        for d in docs:
            text = d.pop(self.TEXT_KEY, "") or ""
            d.pop("embedding", None)
            out.append(Document(page_content=text, metadata=d))
        return out

    def _build_index_fields(self, filters: list[str]) -> list[dict]:
        fields = [
            {
                "type": "autoEmbed",
                "modality": "text",
                "path": self.TEXT_KEY,
                "model": self.config.embedding_model,
            }
        ]
        for f in filters:
            fields.append({"type": "filter", "path": f})
        return fields

    def _ensure_autoembed_index(self, collection, index_name: str, filters: list[str]) -> dict:
        existing = None
        try:
            for idx in collection.list_search_indexes():
                if idx.get("name") == index_name:
                    existing = idx
                    break
        except OperationFailure as e:
            logger.warning("couldn't list search indexes on %s: %s", collection.name, e)

        fields = self._build_index_fields(filters)

        if existing is not None:
            # Migrate the index if new filter paths were added (e.g. v1 -> v2
            # added "source"). autoEmbed definitions are nested under
            # `latestDefinition` (falling back to `definition`).
            definition = existing.get("latestDefinition") or existing.get("definition") or {}
            current_filters = {
                f.get("path")
                for f in definition.get("fields", [])
                if f.get("type") == "filter"
            }
            missing = [f for f in filters if f not in current_filters]
            if not missing:
                return {"name": index_name, "status": "exists"}
            try:
                collection.update_search_index(index_name, {"fields": fields})
                return {"name": index_name, "status": "updated", "added_filters": missing}
            except (OperationFailure, TypeError) as e:
                msg = getattr(e, "details", {}).get("errmsg") if hasattr(e, "details") else None
                return {
                    "name": index_name,
                    "status": "update_failed",
                    "error": msg or str(e),
                    "added_filters": missing,
                }

        try:
            collection.create_search_index(
                {"name": index_name, "type": "vectorSearch", "definition": {"fields": fields}}
            )
            return {"name": index_name, "status": "created"}
        except OperationFailure as e:
            msg = getattr(e, "details", {}).get("errmsg") if hasattr(e, "details") else None
            msg = msg or str(e)
            if "already exists" in msg.lower():
                return {"name": index_name, "status": "exists"}
            return {"name": index_name, "status": "failed", "error": msg}

    def _vector_store(self, collection, index_name: str) -> MongoDBAtlasVectorSearch:
        return MongoDBAtlasVectorSearch(
            collection=collection,
            embedding=self._embeddings,
            index_name=index_name,
            text_key=self.TEXT_KEY,
            embedding_key=None,  # required for AutoEmbeddings (server-side vectors)
            relevance_score_fn=None,  # required for AutoEmbeddings
            auto_create_index=False,  # we create the autoEmbed index ourselves
        )

    # ---------------------------------------------------------- conversation
    def conversation_messages(self, session_id: str) -> list[BaseMessage]:
        """The stored conversation for a user/session, oldest first."""
        return self.conversation.messages(session_id)

    # ------------------------------------------------------------ long-term
    def store_long_term(
        self,
        user_id: str,
        content: str,
        category: str = "general",
        source: str = "conversation",
        source_ref: Optional[dict] = None,
    ) -> bool:
        """Store a user fact, skipping exact-duplicate facts for the same user.

        ``source`` records the provenance *kind* ("conversation", "manual",
        "document", "collaborator"); ``source_ref`` optionally carries the
        details for that kind (e.g. originating message/session, or a document
        URL/title). Deduplication uses the normalized text (a plain query on
        ``norm``), which reflects writes immediately — unlike vector search,
        which is eventually consistent under Atlas autoEmbed. Returns True if a
        new fact was stored.
        """
        norm = normalize_fact(content)

        # Immediate, lag-proof exact-match dedup.
        if self._long_term.find_one({"user_id": user_id, "norm": norm}):
            return False

        metadata = {
            "user_id": user_id,
            "category": category,
            "source": source,
            "norm": norm,
            "created_at": datetime.now(timezone.utc),
        }
        if source_ref:
            metadata["source_ref"] = source_ref

        try:
            self._lt_store.add_texts([content], metadatas=[metadata])
            return True
        except (DuplicateKeyError, BulkWriteError):
            # Lost a race against the unique {user_id, norm} index — already stored.
            return False

    def search_long_term(self, user_id: str, query: str, limit: Optional[int] = None, with_score: bool = False):
        limit = limit or self.config.long_term_limit
        pre_filter = {"user_id": {"$eq": user_id}}
        if self.config.hybrid_retrieval and not with_score:
            try:
                return self._hybrid_docs(self._long_term, self.LONG_TERM_INDEX, self.LONG_TERM_TEXT_INDEX,
                                         query, {"user_id": user_id}, limit)
            except Exception as e:  # noqa: BLE001 - fall back to plain vector search
                logger.warning("hybrid search on long-term memory failed, using vector search: %s", e)
        try:
            if with_score:
                return self._lt_store.similarity_search_with_score(query, k=limit, pre_filter=pre_filter)
            return self._lt_store.similarity_search(query, k=limit, pre_filter=pre_filter)
        except Exception as e:  # noqa: BLE001 - e.g. the index is still building
            logger.warning("vector search on long-term memory failed (no facts used this turn): %s", e)
            return []

    def get_user_long_term(self, user_id: str, limit: int = 50) -> list[dict]:
        cursor = self._long_term.find({"user_id": user_id}).sort("created_at", -1).limit(limit)
        return [
            {
                "content": d.get(self.TEXT_KEY),
                "category": d.get("category"),
                "source": d.get("source"),
                "source_ref": d.get("source_ref"),
                "created_at": d.get("created_at"),
                # Kept for backward compatibility with v1 callers.
                "metadata": {"source": d.get("source")},
            }
            for d in cursor
        ]

    def collaborator_long_term(self, agent_name: str, user_id: str, query: str, limit: int = 3) -> list[dict]:
        """Read a collaborator agent's long-term memories about a user.

        Returns a list of dicts ``{"content": str, "agent": agent_name}`` so
        callers can attribute each shared memory to the agent it came from.
        """
        db_name = AgentConfig._sanitize_db_name(agent_name)
        collection = self._client[db_name][self.LONG_TERM]
        try:
            store = self._vector_store(collection, self.LONG_TERM_INDEX)
            docs = store.similarity_search(query, k=limit, pre_filter={"user_id": {"$eq": user_id}})
            results = [{"content": d.page_content, "agent": agent_name} for d in docs]
            if results:
                return results
        except Exception as e:  # noqa: BLE001
            logger.warning("vector search on %s's memory failed, reading it directly: %s", agent_name, e)
        # Fallback: plain read (e.g., vector index not ready yet).
        return [
            {"content": d.get(self.TEXT_KEY), "agent": agent_name}
            for d in collection.find({"user_id": user_id}).limit(limit)
        ]

    # ----------------------------------------------------------- short-term
    def store_short_term(self, user_id: str, summary: str):
        self._st_store.add_texts(
            [summary],
            metadatas=[{"user_id": user_id, "created_at": datetime.now(timezone.utc)}],
        )

    def search_short_term(self, user_id: str, query: str, limit: Optional[int] = None):
        limit = limit or self.config.short_term_limit
        if self.config.hybrid_retrieval:
            try:
                return self._hybrid_docs(self._short_term, self.SHORT_TERM_INDEX, self.SHORT_TERM_TEXT_INDEX,
                                         query, {"user_id": user_id}, limit)
            except Exception as e:  # noqa: BLE001
                logger.warning("hybrid search on summaries failed, using vector search: %s", e)
        try:
            return self._st_store.similarity_search(query, k=limit, pre_filter={"user_id": {"$eq": user_id}})
        except Exception as e:  # noqa: BLE001
            logger.warning("vector search on summaries failed (no summaries used this turn): %s", e)
            return []

    def get_user_short_term(self, user_id: str, limit: Optional[int] = None) -> list[str]:
        """Return recent short-term summary texts for a user (most recent first)."""
        limit = limit or self.config.short_term_limit
        cursor = (
            self._short_term.find({"user_id": user_id})
            .sort("created_at", -1)
            .limit(limit)
        )
        return [d.get(self.TEXT_KEY) for d in cursor if d.get(self.TEXT_KEY)]

    # ------------------------------------------------------- semantic cache
    def cache_lookup(self, user_id: str, query: str) -> tuple[Optional[str], Optional[str]]:
        """Backward-compatible lookup: ``(response, kind)`` for a reusable answer, else
        ``(None, None)``. See ``cache_decide`` for the full decision (cache v2)."""
        d = self.cache_decide(user_id, query)
        if d.action == "reuse" and d.doc is not None:
            return d.doc.get("response"), d.kind
        return None, None

    def _scope_filter(self, user_id: str, scope: Optional[str]) -> dict:
        return {"scope": scope} if (scope and self.config.cache_scope_model_persona) else {"user_id": user_id}

    def cache_decide(self, user_id: str, query: str, scope: Optional[str] = None,
                     guard_fields: Optional[dict] = None,
                     deps_current: Optional[Callable[[dict], bool]] = None,
                     policy: Optional[CP.CachePolicy] = None) -> CP.CacheDecision:
        """Find the best earlier answer and decide: reuse, revalidate, or miss.

        Answers are scoped per user (and, with ``cache_scope_model_persona``, per
        agent + model + persona) because they're personalized by that user's memory
        and shaped by that prompt and model. Three tiers, cheapest first:

          1. **Exact** — the normalized question (a plain, lag-proof query).
          2. **Near** — lexical similarity over the scope's recent questions
             (lag-proof; guarded when ``cache_guards`` is on).
          3. **Semantic** — Atlas Vector Search on the question (autoEmbed),
             eventually consistent.

        Each candidate goes through ``cache_policy.decide``: guards, status,
        strength, freshness and whether its sources are still current. The first
        ``reuse`` wins; otherwise the best ``revalidate``; otherwise a miss with the
        reason.
        """
        if not self.config.semantic_cache_enabled or self._sc_store is None:
            return CP.CacheDecision(reason="cache off")
        policy = policy or self.cache_policy()   # a caller (e.g. a batch job) can pass its own
        sf = self._scope_filter(user_id, scope)
        fields = {self.TEXT_KEY: 1, "response": 1, "status": 1, "created_at": 1, "validated_at": 1, "as_of": 1,
                  "guard_fields": 1, "deps": 1, "orig_tokens": 1, "orig_cost_usd": 1, "model": 1}
        # Only answers that could be used at all are candidates — filtered in the query itself
        # (status, and age within the horizon), not afterwards in application code.
        cand: dict = {**sf, "status": {"$in": list(policy.reuse_statuses)}}
        horizon = policy.horizon()
        if horizon is not None:
            cand["as_of"] = {"$gte": datetime.now(timezone.utc) - timedelta(days=horizon)}
        candidates: list[tuple[str, float, dict]] = []

        # 1. Exact: the normalized question (a plain indexed query; consistent immediately).
        exact = self._semantic_cache.find_one({**cand, "norm": normalize_fact(query)}, fields,
                                              sort=[("as_of", -1)])
        if exact and exact.get("response") is not None:
            candidates.append(("exact", 1.0, exact))
        else:
            # 2. Semantic: Atlas Vector Search on the question (Automated Embedding), with the
            #    scope, status and freshness as pre-filters. Eventually consistent: a new answer
            #    becomes searchable after its embedding is created (seconds to about a minute).
            try:
                vfilter = {k: (v if isinstance(v, dict) else {"$eq": v}) for k, v in cand.items()}
                hits = list(self._semantic_cache.aggregate([
                    {"$vectorSearch": {"index": self.SEMANTIC_CACHE_INDEX, "path": self.TEXT_KEY,
                                       "query": {"text": query}, "numCandidates": 50, "limit": 3,
                                       "filter": vfilter}},
                    {"$set": {"_score": {"$meta": "vectorSearchScore"}}},
                    {"$project": {**fields, "_score": 1}},
                ]))
            except Exception as e:  # noqa: BLE001 - e.g. the index is still building
                logger.warning("semantic cache vector search failed (exact tier still used): %s", e)
                hits = []
            for h in hits:
                if h.get("response") is not None:
                    candidates.append(("semantic", float(h.pop("_score", 0.0)), h))

        best_reval, last = None, CP.CacheDecision(reason="no earlier answer in scope")
        for kind, score, doc in candidates:
            current = deps_current(doc) if (deps_current and doc.get("deps")) else True
            d = CP.decide(kind, score, doc, query, policy, deps_current=current, guard_fields=guard_fields)
            if d.action == "reuse":
                return d
            if d.action == "revalidate" and (best_reval is None or score > (best_reval.score or 0)):
                best_reval = d
            last = d
        return best_reval or last

    def cache_store(self, user_id: str, query: str, response: str, *, scope: Optional[str] = None,
                    model: Optional[str] = None, guard_fields: Optional[dict] = None,
                    deps: Optional[list] = None, orig_tokens: int = 0, orig_cost_usd: float = 0.0,
                    status: str = "candidate", revalidated_from=None) -> bool:
        """Store a question + its LLM answer for future reuse (status ``candidate``
        until validated). ``deps`` lists the knowledge entries the answer used, so a
        newer version of any of them makes the answer non-current."""
        if not self.config.semantic_cache_enabled or self._sc_store is None:
            return False
        now = datetime.now(timezone.utc)
        meta = {"user_id": user_id, "response": response, "norm": normalize_fact(query),
                "created_at": now, "as_of": now, "status": status,
                "orig_tokens": int(orig_tokens), "orig_cost_usd": float(orig_cost_usd)}
        for k, v in (("scope", scope), ("model", model), ("guard_fields", guard_fields),
                     ("deps", deps), ("revalidated_from", revalidated_from)):
            if v:
                meta[k] = v
        try:
            self._sc_store.add_texts([query], metadatas=[meta])
            return True
        except Exception as e:  # noqa: BLE001 - the answer is still returned, just not cached
            logger.warning("couldn't store the answer in the cache: %s", e)
            return False

    def cache_validate(self, user_id: str, query: str, scope: Optional[str] = None,
                       by: str = "reviewer") -> bool:
        """Mark the latest cached answer to this question as validated (a person or an
        evaluation confirmed it). Validated answers can be reused even when a
        deployment only trusts validated answers."""
        sf = self._scope_filter(user_id, scope)
        doc = self._semantic_cache.find_one({**sf, "norm": normalize_fact(query)}, sort=[("created_at", -1)])
        if not doc:
            return False
        now = datetime.now(timezone.utc)
        self._semantic_cache.update_one({"_id": doc["_id"]}, {"$set": {
            "status": "validated", "validated_at": now, "as_of": now, "validated_by": by}})
        return True

    def cache_latest(self, user_id: str, query: str, scope: Optional[str] = None) -> Optional[dict]:
        sf = self._scope_filter(user_id, scope)
        return self._semantic_cache.find_one({**sf, "norm": normalize_fact(query)}, sort=[("created_at", -1)])

    def cache_set_status(self, user_id: str, query: str, status: str, scope: Optional[str] = None,
                         by: str = "reviewer") -> bool:
        """Set the status of the latest cached answer to this question (e.g. ``rejected``:
        never reused, because rejected isn't in ``cache_reuse_statuses``)."""
        sf = self._scope_filter(user_id, scope)
        doc = self._semantic_cache.find_one({**sf, "norm": normalize_fact(query)}, sort=[("created_at", -1)])
        if not doc:
            return False
        self._semantic_cache.update_one({"_id": doc["_id"]}, {"$set": {
            "status": status, "status_by": by, "status_at": datetime.now(timezone.utc)}})
        return True

    def clear_user_cache(self, user_id: str):
        self._semantic_cache.delete_many({"user_id": user_id})

    # -------------------------------------------------------- agent metadata
    def save_agent_metadata(self, name: str, persona: str, llm_provider: str, llm_model: str, collaborators: list[str]) -> dict:
        now = datetime.now(timezone.utc)
        existing = self._agent_metadata.find_one({"_id": "agent_config"})
        doc = {
            "_id": "agent_config",
            "name": name,
            "persona": persona,
            "llm_provider": llm_provider,
            "llm_model": llm_model,
            "collaborators": collaborators,
            "updated_at": now,
            "created_at": existing.get("created_at", now) if existing else now,
        }
        self._agent_metadata.replace_one({"_id": "agent_config"}, doc, upsert=True)
        return doc

    def update_agent_persona(self, persona: str) -> bool:
        result = self._agent_metadata.update_one(
            {"_id": "agent_config"},
            {"$set": {"persona": persona, "updated_at": datetime.now(timezone.utc)}},
        )
        return result.modified_count > 0

    def get_agent_metadata(self) -> Optional[dict]:
        return self._agent_metadata.find_one({"_id": "agent_config"})

    # ---------------------------------------------------------------- utils
    def clear_user_conversation(self, user_id: str):
        self.conversation.clear(user_id)
        self._conversation.delete_many({self.SESSION_KEY: user_id})   # legacy messages, if any

    def clear_user_short_term(self, user_id: str):
        self._short_term.delete_many({"user_id": user_id})

    def clear_user_long_term(self, user_id: str):
        self._long_term.delete_many({"user_id": user_id})

    def clear_user_all(self, user_id: str):
        self.clear_user_conversation(user_id)
        self.clear_user_short_term(user_id)
        self.clear_user_long_term(user_id)
        self.clear_user_cache(user_id)

    def get_user_stats(self, user_id: str) -> dict:
        return {
            "conversation_count": self.conversation.count(user_id),
            "short_term_count": self._short_term.count_documents({"user_id": user_id}),
            "long_term_count": self._long_term.count_documents({"user_id": user_id}),
            "semantic_cache_count": self._semantic_cache.count_documents({"user_id": user_id}),
        }

    def close(self):
        self._client.close()

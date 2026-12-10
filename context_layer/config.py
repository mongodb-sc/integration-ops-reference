"""Configuration classes for context_layer."""

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class AgentConfig:
    """Configuration for a MemoryAgent.

    Attributes:
        name: Agent name (becomes the MongoDB database name)
        persona: The agent's personality/system prompt
        mongo_uri: MongoDB Atlas connection string
        llm_api_key: API key for the chosen LLM provider
        llm_provider: LLM provider ("openai", "gateway" or "azure_openai")
        llm_model: Specific model to use (uses provider default if None)
        collaborators: List of agent names this agent can read memories from
        embedding_model: Voyage AI model used by Atlas autoEmbed (default: "voyage-4")
    """

    name: str
    persona: str
    mongo_uri: str
    llm_api_key: str
    llm_provider: str = "openai"
    llm_model: Optional[str] = None
    collaborators: list[str] = field(default_factory=list)
    embedding_model: str = "voyage-4"

    def __post_init__(self):
        """Validate configuration after initialization."""
        valid_providers = {"openai", "gateway", "azure_openai"}
        if self.llm_provider not in valid_providers:
            raise ValueError(
                f"Invalid llm_provider '{self.llm_provider}'. "
                f"Must be one of: {', '.join(sorted(valid_providers))}"
            )

        if not self.name:
            raise ValueError("Agent name cannot be empty")

        if not self.mongo_uri:
            raise ValueError("MongoDB URI cannot be empty")

        # Sanitize agent name for use as database name
        self.db_name = self._sanitize_db_name(self.name)

    @staticmethod
    def _sanitize_db_name(name: str) -> str:
        """Sanitize an agent name for use as a MongoDB database name.

        MongoDB database names cannot contain: /\\. "$*<>:|?
        and should be lowercase for consistency.
        """
        invalid_chars = '/\\. "$*<>:|?'
        sanitized = name.lower()
        for char in invalid_chars:
            sanitized = sanitized.replace(char, "_")
        return sanitized


@dataclass
class MemoryConfig:
    """Configuration for memory storage.

    Attributes:
        conversation_ttl_days: TTL for conversation history (default: 90 days)
        short_term_ttl_days: TTL for short-term summaries (default: 7 days)
        short_term_limit: Max short-term summaries to retrieve
        long_term_limit: Max long-term memories to retrieve via vector search
        conversation_limit: Max conversation messages replayed into the prompt.
            Kept small so summarization (not full-history replay) carries older
            context — this keeps per-turn token usage from ballooning.
        conversation_max_messages: Max messages kept in the stored conversation (the
            LangGraph checkpoint); older ones are removed — summaries carry them.
        summary_every_n_turns: How often to roll recent turns into a short-term
            summary. Lower = more aggressive summarization = smaller prompts.
        embedding_model: Voyage AI model used by Atlas autoEmbed
        semantic_cache_enabled: Reuse a prior LLM answer for a semantically
            equivalent question, skipping the LLM call entirely (saves tokens/cost)
        semantic_cache_ttl_days: TTL for cached answers
        semantic_cache_threshold: Min similarity (0-1) for a *semantic* (vector)
            cache hit

    The remaining fields switch on the context-layer features (token ledger, cache
    v2, hybrid retrieval + rerank, shared knowledge, per-layer budgets). They all
    default to off, so existing agents behave exactly as before. ``context_layer()``
    returns a config with all of them on.
    """

    @classmethod
    def context_layer(cls, **overrides) -> "MemoryConfig":
        """Every context-layer feature on, with the demo's defaults (validated-or-
        candidate answers reused for 7 days, revalidation band 0.75–0.84). Score thresholds
        depend on the embedding model and the domain — calibrate them (see the
        integration_ops example's VALIDATION.md)."""
        base = dict(ledger_enabled=True, cache_guards=True, cache_scope_model_persona=True,
                    cache_max_age_days=7, cache_revalidate_threshold=0.75,
                    hybrid_retrieval=True, rerank=True, knowledge_enabled=True,
                    layer_budgets={}, guardrails_enabled=True, knowledge_extraction=True)
        base.update(overrides)
        return cls(**base)

    conversation_ttl_days: int = 90
    short_term_ttl_days: int = 7
    short_term_limit: int = 5
    long_term_limit: int = 5
    conversation_limit: int = 8
    conversation_max_messages: int = 40
    summary_every_n_turns: int = 3
    embedding_model: str = "voyage-4"
    semantic_cache_enabled: bool = True
    semantic_cache_ttl_days: int = 14
    semantic_cache_threshold: float = 0.84

    # ---- Context-layer features (all off by default = original behaviour) ----
    # A1 — persist every LLM call (token_ledger) and every turn (turns) with cost.
    ledger_enabled: bool = False
    # A2 — cache v2.
    cache_guards: bool = False              # look-alike questions must match on guard tokens
    cache_extra_guard_words: tuple = ()     # vertical vocabulary, e.g. ("inbound", "outbound")
    cache_scope_model_persona: bool = False  # scope answers by user + model + persona
    cache_reuse_statuses: tuple = ("candidate", "validated")  # ("validated",) = only approved answers
    cache_max_age_days: Optional[float] = None    # older answers are revalidated (or missed)
    cache_revalidate_threshold: Optional[float] = None  # semantic score band that triggers revalidation
    # Answers older than this are never candidates (filtered inside $vectorSearch). None =
    # max age when revalidation is off, else 2 × max age.
    cache_horizon_days: Optional[float] = None
    # A4 — hybrid retrieval: $rankFusion(vector + text + recency) then $rerank.
    hybrid_retrieval: bool = False
    rerank: bool = False
    rerank_model: str = "rerank-2.5"
    fusion_weights: dict = field(default_factory=lambda: {"vector": 1.0, "text": 1.0, "recent": 0.5})
    # A5 — shared, versioned knowledge (terms, known issues, runbooks).
    knowledge_enabled: bool = False
    knowledge_limit: int = 3
    knowledge_kinds: Optional[tuple] = None   # e.g. ("runbook",); None = every kind
    # A3 — per-layer token budgets for the assembled context (None = no budgets).
    layer_budgets: Optional[dict] = None
    # A6 — application-level governance (rules live in the `guardrails` collection).
    guardrails_enabled: bool = False
    approved_models: Optional[tuple] = None   # e.g. ("gpt-4o-mini",); None = any model
    daily_token_budget: Optional[int] = None  # per user per UTC day; cache hits still answer
    # A5 — when an answer is validated, ask the LLM to propose shared-knowledge entries
    # (stored as "proposed"; a person approves them).
    knowledge_extraction: bool = False

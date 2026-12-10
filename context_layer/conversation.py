"""Conversation memory as a LangGraph graph checkpointed in MongoDB.

LangChain's ``RunnableWithMessageHistory`` is deprecated; its replacement is LangGraph
persistence. The chat is a one-node graph (``respond``) compiled with a **MongoDBSaver**
checkpointer (``langgraph-checkpoint-mongodb``):

- ``thread_id`` = the user/session id; the graph state holds the conversation messages.
- Each turn, the node sends the model: the turn's system context (passed as runtime
  context, so it's *not* persisted), the last ``history_limit`` messages, and the new
  question. The question and the answer are appended to the state.
- The state keeps at most ``max_messages`` messages (older ones are removed; session
  summaries carry the older conversation), and only the latest checkpoint per thread is
  kept, so storage stays small. A TTL index expires idle conversations.

Collections (in the agent's database): ``conversation_checkpoints`` and
``conversation_writes`` — separate from the human-review workflow's ``checkpoints``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Annotated, Optional, TypedDict

from langchain_core.messages import AnyMessage, BaseMessage, HumanMessage, RemoveMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.mongodb import MongoDBSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.runtime import Runtime

logger = logging.getLogger(__name__)

CHECKPOINTS = "conversation_checkpoints"
WRITES = "conversation_writes"


class ChatState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


@dataclass
class ChatContext:
    """Per-turn runtime context (not stored in the checkpoint)."""
    system: str = ""


class Conversation:
    """Chat history for every user of one agent, in MongoDB via LangGraph persistence."""

    def __init__(self, client, db_name: str, *, history_limit: int = 8, max_messages: int = 40,
                 ttl_days: Optional[int] = 90, checkpointer=None):
        self.db = client[db_name] if client is not None else None
        self.history_limit = history_limit
        self.max_messages = max(max_messages, history_limit + 2)
        # ``checkpointer`` is for tests (e.g. LangGraph's InMemorySaver); MongoDBSaver otherwise.
        self.checkpointer = checkpointer or MongoDBSaver(
            client, db_name=db_name, checkpoint_collection_name=CHECKPOINTS, writes_collection_name=WRITES,
            ttl=int(ttl_days * 86400) if ttl_days else None)
        self._graphs: dict[int, object] = {}

    # ------------------------------------------------------------------ graph
    def graph(self, llm):
        """The compiled chat graph for this chat model (built once per model)."""
        g = self._graphs.get(id(llm))
        if g is not None:
            return g
        history_limit, max_messages = self.history_limit, self.max_messages

        def respond(state: ChatState, config: RunnableConfig, runtime: Runtime[ChatContext]) -> dict:
            msgs = state["messages"]
            history, question = msgs[:-1][-history_limit:] if history_limit else [], msgs[-1]
            system = runtime.context.system if runtime.context else ""
            prompt = ([SystemMessage(system)] if system else []) + list(history) + [question]
            answer = llm.invoke(prompt, config)
            overflow = len(msgs) + 1 - max_messages
            removed = [RemoveMessage(id=m.id) for m in msgs[:overflow]] if overflow > 0 else []
            return {"messages": removed + [answer]}

        builder = StateGraph(ChatState, context_schema=ChatContext)
        builder.add_node("respond", respond)
        builder.add_edge(START, "respond")
        builder.add_edge("respond", END)
        g = builder.compile(checkpointer=self.checkpointer)
        self._graphs[id(llm)] = g
        return g

    @staticmethod
    def _config(thread_id: str, callbacks: Optional[list] = None) -> dict:
        cfg: dict = {"configurable": {"thread_id": thread_id}}
        if callbacks:
            cfg["callbacks"] = callbacks
        return cfg

    def ask(self, llm, thread_id: str, question: str, system: str = "",
            callbacks: Optional[list] = None) -> BaseMessage:
        """One chat turn: returns the model's answer; question + answer are persisted."""
        out = self.graph(llm).invoke({"messages": [HumanMessage(question)]}, self._config(thread_id, callbacks),
                                     context=ChatContext(system=system))
        self._keep_latest(thread_id)
        return out["messages"][-1]

    # ------------------------------------------------------------------ reads
    def messages(self, thread_id: str) -> list[BaseMessage]:
        """The stored conversation (oldest first)."""
        tup = self.checkpointer.get_tuple(self._config(thread_id))
        if tup is None:
            return []
        return list((tup.checkpoint.get("channel_values") or {}).get("messages") or [])

    def count(self, thread_id: str) -> int:
        return len(self.messages(thread_id))

    # ------------------------------------------------------------ maintenance
    def _keep_latest(self, thread_id: str) -> None:
        """Keep only the newest checkpoint of the thread (the conversation is fully in it).

        Uses the checkpointer's own ``prune(strategy="keep_latest")`` when it implements it.
        ``langgraph-checkpoint-mongodb`` 0.5 doesn't (the base class raises
        NotImplementedError), so we then delete the older checkpoints and writes with one query
        each — safe here because this graph has no DeltaChannel (the messages channel is
        stored whole in every checkpoint)."""
        try:
            try:
                self.checkpointer.prune([thread_id], strategy="keep_latest")
                return
            except NotImplementedError:
                pass
            if self.db is None:
                return
            tup = self.checkpointer.get_tuple(self._config(thread_id))
            if tup is None:
                return
            q = {"thread_id": thread_id, "checkpoint_id": {"$ne": tup.config["configurable"]["checkpoint_id"]}}
            self.db[CHECKPOINTS].delete_many(q)
            self.db[WRITES].delete_many(q)
        except Exception as e:  # noqa: BLE001 - housekeeping must not break a turn
            logger.warning("couldn't prune old conversation checkpoints for %s: %s", thread_id, e)

    def clear(self, thread_id: str) -> None:
        self.checkpointer.delete_thread(thread_id)

"""Context layer - LangChain agents with MongoDB Atlas as the memory layer.

Conversation memory is LangGraph persistence (a chat graph checkpointed in MongoDB with
``MongoDBSaver``); long-term and short-term memory use ``MongoDBAtlasVectorSearch`` with Atlas
Automated Embedding (``autoEmbed``) — no client-side embedding management or key.
"""

from .agent import MemoryAgent
from .config import AgentConfig, MemoryConfig
from .llm import get_chat_model
from .memory import MemoryStore

__version__ = "0.3.0"

__all__ = [
    "MemoryAgent",
    "AgentConfig",
    "MemoryConfig",
    "get_chat_model",
    "MemoryStore",
]

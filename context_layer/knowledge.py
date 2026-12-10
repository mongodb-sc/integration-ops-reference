"""Shared knowledge: an org-wide, versioned collection of terms, known issues and runbooks.

This is the "shared context" layer every agent and user can draw on, as opposed to
per-user memory. MongoDB stores it, Atlas Automated Embedding makes it searchable by
meaning, and hybrid retrieval finds it — but MongoDB doesn't *write* it. Entries come
from a curated seed (status ``seeded``) or are proposed by the application, e.g. by an
LLM from a validated answer (status ``proposed``). A proposal sits beside the current
entry without replacing it; when a person approves it, it becomes the new latest
version (``approved``).

Every change creates a new version; the previous one stays for history with
``is_latest: false``. Retrieval only uses the latest seeded/approved version, and a
cached answer that depended on an entry is no longer "current" once that entry has a
newer version (see ``all_current``).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Iterable, Optional

from pymongo import ASCENDING, ReturnDocument

from .cache_policy import normalize
from .retrieval import ensure_text_index, hybrid_search

KNOWLEDGE = "knowledge"
VECTOR_INDEX = "knowledge_vector_index"
TEXT_INDEX = "knowledge_text_index"
USABLE = ("seeded", "approved")


class KnowledgeStore:
    def __init__(self, db, ensure_vector_index: Callable, *, hybrid: bool = True, rerank: bool = True,
                 rerank_model: str = "rerank-2.5", weights: Optional[dict] = None):
        self.col = db[KNOWLEDGE]
        self._ensure_vector_index = ensure_vector_index
        self.hybrid, self.rerank, self.rerank_model, self.weights = hybrid, rerank, rerank_model, weights

    def setup(self) -> list[dict]:
        # Proposals have no version until approved, so (kind, key, version) isn't unique.
        for ix in self.col.list_indexes():
            if ix.get("name") == "kind_1_key_1_version_1" and ix.get("unique"):
                self.col.drop_index("kind_1_key_1_version_1")
        self.col.create_index([("kind", ASCENDING), ("key", ASCENDING), ("version", ASCENDING)])
        self.col.create_index([("status", ASCENDING), ("created_at", ASCENDING)])
        self.col.create_index([("kind", ASCENDING), ("key", ASCENDING)], unique=True,
                              partialFilterExpression={"is_latest": True}, name="one_latest_per_key")
        status = [self._ensure_vector_index(self.col, VECTOR_INDEX, ["kind", "status", "is_latest"])]
        if self.hybrid:
            status.append(ensure_text_index(self.col, TEXT_INDEX, "text",
                                            {"kind": "token", "status": "token", "is_latest": "boolean"}))
        return status

    # ----------------------------------------------------------------- writes
    def _txn(self, fn):
        """Run ``fn(session)`` in a multi-document transaction: retiring the current version
        and writing the new one happen together or not at all (no moment with zero or two
        latest versions). The unique index ``one_latest_per_key`` enforces it as well."""
        with self.col.database.client.start_session() as session:
            return session.with_transaction(fn)

    def upsert(self, kind: str, key: str, text: str, *, status: str = "seeded", title: str = "",
               source: str = "seed", metadata: Optional[dict] = None) -> dict:
        """Write a new version of (kind, key). Unchanged text and status → no new version."""
        key_n = normalize(key)

        def write(session):
            now = datetime.now(timezone.utc)
            cur = self.col.find_one({"kind": kind, "key": key_n, "is_latest": True}, session=session)
            if cur and cur.get("text") == text and cur.get("status") == status:
                return cur
            if cur:
                self.col.update_one({"_id": cur["_id"]}, {"$set": {"is_latest": False, "superseded_at": now}},
                                    session=session)
            doc = {"kind": kind, "key": key_n, "title": title or key, "text": text, "status": status,
                   "version": (cur or {}).get("version", 0) + 1, "is_latest": True, "source": source,
                   "metadata": metadata or {}, "created_at": now, "updated_at": now}
            doc["_id"] = self.col.insert_one(doc, session=session).inserted_id
            return doc
        return self._txn(write)

    def propose(self, kind: str, key: str, text: str, *, source: str = "llm", title: str = "",
                metadata: Optional[dict] = None) -> dict:
        """Store a proposal beside the current entry. It isn't retrievable (``is_latest``
        false, status ``proposed``) and doesn't replace anything until approved."""
        now = datetime.now(timezone.utc)
        doc = {"kind": kind, "key": normalize(key), "title": title or key, "text": text,
               "status": "proposed", "version": None, "is_latest": False, "source": source,
               "metadata": metadata or {}, "created_at": now, "updated_at": now}
        doc["_id"] = self.col.insert_one(doc).inserted_id
        return doc

    def approve(self, proposal_id, by: str = "reviewer") -> Optional[dict]:
        """Promote a proposal to the new latest version of its (kind, key)."""
        def write(session):
            prop = self.col.find_one({"_id": proposal_id, "status": "proposed"}, session=session)
            if not prop:
                return None
            now = datetime.now(timezone.utc)
            cur = self.col.find_one({"kind": prop["kind"], "key": prop["key"], "is_latest": True}, session=session)
            if cur:
                self.col.update_one({"_id": cur["_id"]}, {"$set": {"is_latest": False, "superseded_at": now}},
                                    session=session)
            return self.col.find_one_and_update({"_id": proposal_id}, {"$set": {
                "status": "approved", "is_latest": True, "version": (cur or {}).get("version", 0) + 1,
                "approved_by": by, "approved_at": now, "updated_at": now}},
                return_document=ReturnDocument.AFTER, session=session)
        return self._txn(write)

    def reject(self, proposal_id, by: str = "reviewer") -> Optional[dict]:
        return self.col.find_one_and_update(
            {"_id": proposal_id, "status": "proposed"},
            {"$set": {"status": "rejected", "rejected_by": by, "rejected_at": datetime.now(timezone.utc)}},
            return_document=ReturnDocument.AFTER)

    def proposed(self) -> list[dict]:
        return list(self.col.find({"status": "proposed"}).sort("created_at", -1))

    # ------------------------------------------------------------------ reads
    def search(self, query: str, kinds: Optional[Iterable[str]] = None, limit: int = 3) -> list[dict]:
        filters: dict = {"is_latest": True, "status": list(USABLE)}
        if kinds:
            filters["kind"] = list(kinds)
        docs, _ = hybrid_search(
            self.col, query, vector_index=VECTOR_INDEX,
            text_index=TEXT_INDEX if self.hybrid else None, filters=filters, limit=limit,
            weights=self.weights, recency_field="updated_at", rerank=self.rerank,
            rerank_model=self.rerank_model,
            post_filter={"is_latest": True, "status": {"$in": list(USABLE)}})
        return docs

    def all_current(self, ids: Iterable) -> bool:
        """True if every referenced entry is still the latest version (no newer version
        replaced it since). Used to invalidate cached answers built on old knowledge."""
        ids = list(ids or [])
        if not ids:
            return True
        return self.col.count_documents({"_id": {"$in": ids}, "is_latest": True}) == len(ids)

    def list(self, kind: Optional[str] = None, latest_only: bool = True) -> list[dict]:
        q = {**({"kind": kind} if kind else {}), **({"is_latest": True} if latest_only else {})}
        return list(self.col.find(q).sort([("kind", 1), ("key", 1)]))

    def count(self) -> int:
        return self.col.count_documents({"is_latest": True})

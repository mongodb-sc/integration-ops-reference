"""Hybrid retrieval on MongoDB: vector + full text + recency, fused, then reranked.

One aggregation does the whole thing:

    $rankFusion (Reciprocal Rank Fusion) over three ranked inputs
      - vector : $vectorSearch on the Atlas Automated Embedding index (meaning)
      - text   : $search on an Atlas Search index (exact words, codes, names)
      - recent : $match + $sort on a date field (bias toward fresh information)
    → $rerank (Voyage reranker, native in MongoDB 8.3+) on the fused candidates

Weights decide how much each input counts; ``scoreDetails`` shows each document's
rank in each input, so the UI can say *why* something was retrieved.

Fallbacks keep a demo running on clusters without these features: hybrid + rerank
→ hybrid → vector only. The mode actually used is returned with every result.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from pymongo.errors import OperationFailure

logger = logging.getLogger(__name__)

DEFAULT_WEIGHTS = {"vector": 1.0, "text": 1.0, "recent": 0.5}
_UNAVAILABLE: set[str] = set()  # features that failed on this cluster (process-wide)


def _mql_filter(filters: Optional[dict]) -> dict:
    out = {}
    for k, v in (filters or {}).items():
        out[k] = {"$in": list(v)} if isinstance(v, (list, tuple, set)) else {"$eq": v}
    return out


def _search_filter(filters: Optional[dict]) -> list[dict]:
    out = []
    for k, v in (filters or {}).items():
        if isinstance(v, (list, tuple, set)):
            out.append({"in": {"path": k, "value": list(v)}})
        else:
            out.append({"equals": {"path": k, "value": v}})
    return out


def text_index_definition(path: str, filter_types: dict[str, str]) -> dict:
    """Atlas Search index: the text field (standard analyzer) + filterable fields.
    filter_types: field -> "token" (strings) | "boolean" | "date" | "number"."""
    fields: dict[str, Any] = {path: {"type": "string"}}
    for f, t in filter_types.items():
        fields[f] = {"type": t}
    return {"mappings": {"dynamic": False, "fields": fields}}


def ensure_text_index(collection, name: str, path: str, filter_types: dict[str, str]) -> dict:
    definition = text_index_definition(path, filter_types)
    try:
        existing = next((i for i in collection.list_search_indexes() if i.get("name") == name), None)
        if existing:
            cur = (existing.get("latestDefinition") or {}).get("mappings", {}).get("fields", {})
            if set(definition["mappings"]["fields"]) - set(cur):
                collection.update_search_index(name, definition)
                return {"name": name, "status": "updated"}
            return {"name": name, "status": "exists"}
        collection.create_search_index({"name": name, "type": "search", "definition": definition})
        return {"name": name, "status": "created"}
    except OperationFailure as e:
        if "already exists" in str(e).lower():
            return {"name": name, "status": "exists"}
        return {"name": name, "status": "failed", "error": str(e)[:300]}


def _explain(details: Optional[dict]) -> dict:
    """{input name: rank} from $rankFusion scoreDetails (defensive about shape)."""
    out: dict[str, Any] = {}
    for d in (details or {}).get("details") or []:
        name = d.get("inputPipelineName") or d.get("name")
        rank = d.get("rank")
        if name and isinstance(rank, int):  # inputs that didn't return the doc report "NA"
            out[name] = rank
    return out


def hybrid_search(
    collection,
    query: str,
    *,
    vector_index: str,
    text_index: Optional[str] = None,
    path: str = "text",
    filters: Optional[dict] = None,
    limit: int = 5,
    candidates: int = 20,
    weights: Optional[dict] = None,
    recency_field: Optional[str] = "created_at",
    rerank: bool = True,
    rerank_model: str = "rerank-2.5",
    num_candidates: int = 100,
    post_filter: Optional[dict] = None,
) -> tuple[list[dict], str]:
    """Return (documents, mode). Each document carries ``_retrieval``:
    {"mode", "ranks": {input: rank}, "fusion_score", "rerank_score", "vector_score"}.

    ``post_filter`` is a plain $match applied after fusion. Search indexes are
    eventually consistent, so a field that just changed (e.g. ``is_latest`` on a
    superseded version) can still match the index filter for a few seconds; the
    post-filter reads the documents themselves and is exact."""
    post = [{"$match": post_filter}] if post_filter else []
    weights = {**DEFAULT_WEIGHTS, **(weights or {})}
    vs = {"$vectorSearch": {"index": vector_index, "path": path, "query": {"text": query},
                            "numCandidates": num_candidates, "limit": candidates}}
    mql = _mql_filter(filters)
    if mql:
        vs["$vectorSearch"]["filter"] = mql

    def vector_only() -> tuple[list[dict], str]:
        try:
            docs = list(collection.aggregate([
                vs, *post, {"$limit": limit},
                {"$set": {"_retrieval": {"mode": "vector", "vector_score": {"$meta": "vectorSearchScore"}}}},
            ]))
            return docs, "vector"
        except OperationFailure as e:
            logger.warning("vector search failed: %s", e)
            return [], "none"

    if not text_index or "rankFusion" in _UNAVAILABLE:
        return vector_only()

    pipelines: dict[str, list] = {"vector": [vs]}
    ts: dict = {"index": text_index, "text": {"query": query, "path": path}}
    sf = _search_filter(filters)
    if sf:
        ts = {"index": text_index, "compound": {"must": [{"text": {"query": query, "path": path}}], "filter": sf}}
    pipelines["text"] = [{"$search": ts}, {"$limit": candidates}]
    if recency_field and weights.get("recent", 0) > 0:
        pipelines["recent"] = [{"$match": mql} if mql else {"$match": {}},
                               {"$sort": {recency_field: -1}}, {"$limit": candidates}]
    fusion = {"$rankFusion": {"input": {"pipelines": pipelines},
                              "combination": {"weights": {k: weights.get(k, 1.0) for k in pipelines}},
                              "scoreDetails": True}}
    explain = {"$set": {"_retrieval": {"details": {"$meta": "scoreDetails"}}}}

    if rerank and "rerank" not in _UNAVAILABLE:
        for attempt in range(2):
            try:
                docs = list(collection.aggregate([
                    fusion, explain, *post, {"$limit": candidates},
                    {"$rerank": {"query": {"text": query}, "model": rerank_model,
                                 "numDocsToRerank": candidates, "path": path}},
                    {"$limit": limit},
                    {"$set": {"_retrieval.rerank_score": {"$meta": "score"}}},
                ]))
                return [_finish(d, "hybrid+rerank") for d in docs], "hybrid+rerank"
            except OperationFailure as e:
                if _unsupported(e):   # the cluster can't rerank: stop trying in this process
                    logger.warning("$rerank not supported here, using fusion only: %s", str(e)[:200])
                    _UNAVAILABLE.add("rerank")
                    break
                # transient (e.g. a network error reaching the reranker): retry once, then
                # fall back for this call only
                logger.warning("$rerank failed (attempt %d): %s", attempt + 1, str(e)[:200])
    try:
        docs = list(collection.aggregate([fusion, explain, *post, {"$limit": limit}]))
        return [_finish(d, "hybrid") for d in docs], "hybrid"
    except OperationFailure as e:
        logger.warning("$rankFusion failed, using vector only: %s", str(e)[:200])
        if _unsupported(e):
            _UNAVAILABLE.add("rankFusion")
        return vector_only()


def _unsupported(e: OperationFailure) -> bool:
    """True for "this server can't do that" errors (old version, feature off), as opposed
    to transient ones (network, timeouts) that deserve a retry."""
    msg = str(e).lower()
    return any(k in msg for k in ("unrecognized pipeline stage", "not supported", "not enabled",
                                  "not allowed", "requires", "unknown stage"))


def _finish(doc: dict, mode: str) -> dict:
    r = doc.get("_retrieval") or {}
    details = r.pop("details", None)
    r.update({"mode": mode, "ranks": _explain(details),
              "fusion_score": (details or {}).get("value")})
    doc["_retrieval"] = r
    return doc


def reset_feature_cache() -> None:
    """Forget detected-unavailable features (tests, or after a cluster upgrade)."""
    _UNAVAILABLE.clear()

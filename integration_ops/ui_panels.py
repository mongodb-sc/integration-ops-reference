"""Small UI helpers: cache-decision chips and context-layer chips."""

from __future__ import annotations

import streamlit as st

EXTRA_CSS = """
<style>
  .hit-revalidate { color: #ffb703; background: rgba(255, 183, 3, 0.12); }
  .hit-miss { color: #7fa8bc; background: rgba(127, 168, 188, 0.10); }
  .source-chip.layer-knowledge { background: rgba(157, 78, 221, 0.14); border-color: rgba(157, 78, 221, 0.45); }
  .source-chip.layer-knowledge .source-label { color: #c77dff; }
  .source-chip.layer-summaries { background: rgba(0, 180, 216, 0.12); border-color: rgba(0, 180, 216, 0.40); }
  .source-chip.layer-summaries .source-label { color: #48cae4; }
  .why { color: #7fa8bc; font-size: 0.72rem; font-family: 'JetBrains Mono', monospace; }
</style>
"""


def _esc(s) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def decision_chip(decision: dict | None) -> str:
    """One line: what the cache decided for this answer, and why."""
    if not decision:
        return ""
    action, kind = decision.get("action"), decision.get("kind")
    if action == "reuse":
        cls, text = f"hit-{kind or 'semantic'}", f"cache hit · {kind}"
    elif action == "revalidate":
        cls, text = "hit-revalidate", f"revalidated · {kind}"
    else:
        cls, text = "hit-miss", "cache miss"
    bits = []
    if decision.get("status") and action != "miss":
        bits.append(decision["status"])
    if decision.get("age_days") is not None and action != "miss":
        bits.append(f"{decision['age_days']:.1f} d old")
    if decision.get("score") is not None and action != "miss":
        bits.append(f"score {decision['score']:.2f}")
    if decision.get("reason"):
        bits.append(decision["reason"])
    tail = f" <span class='why'>· {_esc(' · '.join(bits))}</span>" if bits else ""
    return f'<span class="hit-chip {cls}">{_esc(text)}</span>{tail}'


def retrieval_note(r: dict | None) -> str:
    """'hybrid+rerank · vector #1 · text #2 · recent #4 · rerank 0.91'."""
    if not r:
        return ""
    bits = [r.get("mode", "")]
    for name, rank in (r.get("ranks") or {}).items():
        if rank is not None:
            bits.append(f"{name} #{rank}")
    if r.get("rerank_score") is not None:
        bits.append(f"rerank {r['rerank_score']:.2f}")
    if r.get("vector_score") is not None:
        bits.append(f"vector {r['vector_score']:.2f}")
    return " · ".join(b for b in bits if b)


def render_sources(context: list[dict]) -> None:
    """Context-layer chips: content, provenance label, and why it was retrieved."""
    if not context:
        st.caption("No stored memories retrieved for this reply "
                   "(answered from this session; new facts may still be indexing).")
        return
    with st.expander(f":material/source: Context layers used ({len(context)})", expanded=False):
        st.html("".join(
            f'<div class="source-chip layer-{_esc(c.get("layer") or "user_facts")}">'
            f'<span class="source-text">{_esc(c["content"])}'
            + (f'<br><span class="why">{_esc(retrieval_note(c.get("retrieval")))}</span>'
               if c.get("retrieval") else "")
            + f'</span><span class="source-label">{_esc(c.get("label") or c.get("layer") or "")}</span></div>'
            for c in context))


LAYER_TITLES = {"user_facts": "User facts (private)", "summaries": "Session summaries",
                "knowledge": "Shared knowledge", "collaborators": "From collaborating agents",
                "operational": "Last night's analyses", "history": "Related earlier incidents"}



def render_sources_grouped(context: list[dict], layers: list[dict] | None) -> None:
    """Context chips grouped by layer, with each layer's tokens and budget."""
    if not context:
        render_sources(context)
        return
    info = {r["layer"]: r for r in (layers or [])}
    with st.expander(f":material/source: Context layers used ({len(context)})", expanded=False):
        for layer in dict.fromkeys(c.get("layer") or "user_facts" for c in context):
            r = info.get(layer, {})
            extra = (f" · {r.get('tokens', 0)}/{r.get('budget')} tok"
                     + (f" · {r['dropped']} dropped" if r.get("dropped") else "")) if r else ""
            st.caption(f"**{LAYER_TITLES.get(layer, layer)}**{extra}")
            st.html("".join(
                f'<div class="source-chip layer-{_esc(layer)}"><span class="source-text">{_esc(c["content"])}'
                + (f'<br><span class="why">{_esc(retrieval_note(c.get("retrieval")))}</span>'
                   if c.get("retrieval") else "")
                + f'</span><span class="source-label">{_esc(c.get("label") or "")}</span></div>'
                for c in context if (c.get("layer") or "user_facts") == layer))

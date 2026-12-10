"""UI conventions that AppTest can't see (it checks behaviour, not looks).

1. The Streamlit theme file exists at the repo root and is the dark MongoDB theme — without it the
   app silently falls back to Streamlit's light theme (light widgets on our dark custom CSS).
2. No unescaped "$" in text Streamlit renders as Markdown — two dollar signs in one string turn
   the text between them into LaTeX ("$0.0032 · … $0.0011" renders as a math block). Write "\\$".
"""

import ast
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIRS = [d for d in ("integration_ops", "examples/verticals/integration_ops", "examples/web") if (ROOT / d).is_dir()]
# Streamlit calls whose text arguments are Markdown (st.html, st.code, st.json, dataframes are not).
MARKDOWN_CALLS = {"markdown", "caption", "toast", "info", "warning", "success", "error", "write", "subheader",
                  "header", "title", "expander", "tabs", "button", "toggle", "checkbox", "selectbox", "radio",
                  "text_input", "chat_input", "metric", "status", "spinner"}
MARKDOWN_KWARGS = {"help", "label", "placeholder"}


def test_dark_theme_config():
    cfg = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text())
    theme = cfg["theme"]
    assert theme["base"] == "dark"
    assert theme["primaryColor"].lower() == "#00ed64"
    assert theme["backgroundColor"].lower() == "#001e2b"


def _strings(node):
    """String constants inside an expression (f-string parts included)."""
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            yield n


def _unescaped_dollar(s: str) -> bool:
    return any(c == "$" and (i == 0 or s[i - 1] != "\\") for i, c in enumerate(s))


def test_no_unescaped_dollar_in_markdown():
    bad = []
    for d in APP_DIRS:
        for f in sorted((ROOT / d).glob("*.py")):
            tree = ast.parse(f.read_text())
            for call in ast.walk(tree):
                if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                        and call.func.attr in MARKDOWN_CALLS):
                    continue
                # st.metric(label, value, ...): only the label (first arg) is Markdown, the value isn't.
                args = call.args[:1] if call.func.attr == "metric" else call.args
                exprs = list(args) + [k.value for k in call.keywords if k.arg in MARKDOWN_KWARGS]
                for e in exprs:
                    for s in _strings(e):
                        if _unescaped_dollar(s.value):
                            bad.append(f"{f.relative_to(ROOT)}:{s.lineno}: {s.value[:60]!r}")
    assert not bad, "Escape $ as \\$ in Markdown text:\n" + "\n".join(bad)

"""./demo — run the Integration Ops reference.

Reference architecture only — not for production use, and not supported.

    ./demo doctor      check .env, MongoDB (version, features) and the LLM
    ./demo setup       synthetic data + 7 nights of triage + the cost/accuracy ladder (~4 min)
                       (--weekend, or --last-night YYYY-MM-DD, sets the newest night)
    ./demo start       open the app on http://localhost:8507
    ./demo live        near real time in the terminal: feed + change-stream worker (~30 s)
    ./demo rehearse    every walkthrough step through the real UI, PASS/FAIL (~10 min; leaves fresh data)
    ./demo validate    recompute every number the app shows from MongoDB (see VALIDATION.md)
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parent.parent
OPS = ROOT / "integration_ops"
sys.path[:0] = [str(ROOT)]
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")


def ok(s): print(f"  \033[32m✓\033[0m {s}")
def bad(s): print(f"  \033[31m✗\033[0m {s}")


def doctor() -> bool:
    print("Integration Ops reference — prerequisites  (reference architecture only: not for production, unsupported)")
    good = True
    theme = ROOT / ".streamlit" / "config.toml"
    dark = theme.exists() and 'base = "dark"' in theme.read_text()
    (ok if dark else bad)(".streamlit/config.toml (dark theme) present")
    good &= dark
    for k in ("MONGODB_URI", "LLM_PROVIDER"):
        (ok if os.environ.get(k) else bad)(f"{k} set")
        good &= bool(os.environ.get(k))
    try:
        from pymongo import MongoClient
        c = MongoClient(os.environ["MONGODB_URI"], serverSelectionTimeoutMS=8000)
        v = c.server_info()["version"]
        major = tuple(int(x) for x in v.split(".")[:2])
        (ok if major >= (8, 0) else bad)(f"MongoDB {v} ($rankFusion needs 8.0+, native $rerank 8.3+)")
        good &= major >= (8, 0)
    except Exception as e:  # noqa: BLE001
        bad(f"MongoDB: {e}")
        good = False
    try:
        from context_layer.llm import get_chat_model
        m = get_chat_model(os.environ.get("LLM_PROVIDER", "openai"), os.environ.get("LLM_API_KEY"),
                           os.environ.get("LLM_MODEL") or None)
        m.invoke("Reply OK.")
        ok(f"LLM works ({os.environ.get('LLM_PROVIDER')}, {os.environ.get('LLM_MODEL') or 'gpt-4o-mini'})")
    except Exception as e:  # noqa: BLE001
        bad(f"LLM: {str(e)[:200]}")
        good = False
    return good


def run(*args) -> int:
    return subprocess.run([sys.executable, *map(str, args)], cwd=ROOT).returncode


def main() -> None:
    ap = argparse.ArgumentParser(prog="./demo", description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["doctor", "setup", "start", "live", "rehearse", "validate"])
    a, extra = ap.parse_known_args()
    if a.cmd == "doctor":
        sys.exit(0 if doctor() else 1)
    if a.cmd == "setup":
        sys.exit(run(OPS / "run.py", "all", *extra))
    if a.cmd == "live":
        sys.exit(run(OPS / "live.py"))
    if a.cmd == "rehearse":
        sys.exit(run(ROOT / "scripts" / "rehearse.py", *extra))
    if a.cmd == "validate":
        sys.exit(run(ROOT / "scripts" / "validate.py", *extra))
    print("Opening the Integration Ops Assistant on http://localhost:8507 (Ctrl-C to stop)")
    print("Reference architecture only — not for production use, and not supported.")
    os.execvp(sys.executable, [sys.executable, "-m", "streamlit", "run", str(OPS / "app.py"), "--server.port", "8507"])


if __name__ == "__main__":
    main()

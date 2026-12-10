"""Ingestion: what's computed once, when an integration event is written.

The **signature** normalizes an event message — worker IDs, cost centers, file names, dates,
hosts, numbers removed — so the same error on different records looks the same. It's stored
on the event (`integration_runs.signature`) so grouping and the noise rules can run as one
MongoDB aggregation (MQL has regex *matching* but no regex *replace*, so the normalization is
done here, at write time, instead of in application loops at read time).

In production this runs wherever events are written (the log shipper, the integration
platform's webhook, or an Atlas Trigger on insert).
"""

from __future__ import annotations

import re

_SIG_RULES = [
    (re.compile(r"https?://[^\s;)]+"), "<url>"),
    (re.compile(r"\bW\d{6}\b"), "<worker>"),
    (re.compile(r"\bCC-\d+\b"), "<cost_center>"),
    (re.compile(r"\b[A-Z]{3}_\d{8}\.csv\b"), "<file>"),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}\b"), "<date>"),
    (re.compile(r"\bISU_[A-Z_]+\b"), "<isu>"),
    (re.compile(r"[a-z0-9.-]+\.example\.net"), "<host>"),
    (re.compile(r"\d+"), "<n>"),
]


def signature(message: str) -> str:
    s = message
    for rx, rep in _SIG_RULES:
        s = rx.sub(rep, s)
    return re.sub(r"\s+", " ", s).strip()


def prepare(event: dict) -> dict:
    """Add the write-time fields to an event before it's inserted."""
    if event.get("status") != "Completed":
        event["signature"] = signature(event["message"])
    return event

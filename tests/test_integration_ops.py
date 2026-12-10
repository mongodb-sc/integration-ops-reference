"""Deterministic parts of the Integration Ops pipeline (no database, no LLM)."""

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration_ops"))

import os  # noqa: E402

import pytest  # noqa: E402

from data import BY_TID, integrations, is_offday  # noqa: E402
from ingest import signature  # noqa: E402
from triage import _is_correct, classify_stages  # noqa: E402

SAT, TUE = datetime(2026, 11, 28), datetime(2026, 12, 1)
WEEKDAYS = {"schedule": "weekdays"}
DAILY = {"schedule": "daily"}


def test_signature_groups_the_same_error():
    a = signature("Validation error: Cost_Center_ID 'CC-4821' not found for worker W123456 (row 17)")
    b = signature("Validation error: Cost_Center_ID 'CC-0007' not found for worker W654321 (row 3990)")
    assert a == b and "<worker>" in a and "<cost_center>" in a
    assert signature("Request rate exceeded at x.example.net; queued 12s and completed") == \
        signature("Request rate exceeded at y.example.net; queued 7s and completed")


@pytest.mark.skipif(not os.environ.get("MONGODB_URI"), reason="needs MongoDB (the rules are an aggregation)")
def test_noise_rules():
    """The noise rules run in MongoDB ($switch over the event + its integration's schedule)."""
    from pymongo import MongoClient
    db = MongoClient(os.environ["MONGODB_URI"])["integration_ops"]
    ints = integrations()
    daily = next(i["_id"] for i in ints if i["schedule"] == "daily")
    weekdays = next(i["_id"] for i in ints if i["schedule"] == "weekdays")

    def rule(code, msg, integ, day):
        ev = {"integration": integ, "code": code, "message": msg, "day": day, "status": "Failed"}
        out = list(db.aggregate([{"$documents": [ev]}, *classify_stages(), {"$project": {"_rule": 1}}]))
        return (out[0].get("_rule") or [None, None])[1]
    sat, tue = SAT.strftime("%Y-%m-%d"), TUE.strftime("%Y-%m-%d")
    assert rule("NET-504", "timed out; retry 1 succeeded", daily, tue) == "transient_recovered"
    assert rule("FILE-000", "Delta file contains 0 records", daily, tue) == "no_data_expected"
    assert rule("FILE-404", "No file found", weekdays, sat) == "no_data_expected"
    assert rule("FILE-404", "No file found", weekdays, tue) is None      # expected file → LLM
    assert rule("FILE-404", "No file found", daily, sat) is None         # daily feed: a file every day
    assert rule("HTTP-503", "during scheduled maintenance", daily, sat) == "maintenance_window"
    assert rule("NET-104", "reconnected and completed on attempt 2", daily, tue) is None  # LLM's job


def test_offday():
    assert is_offday("weekdays", SAT) and not is_offday("weekdays", TUE) and not is_offday("daily", SAT)


def test_scoring_against_the_answer_key():
    cert = BY_TID["cert_expiring"]
    assert _is_correct({"real_issue": True, "category": "certificate"}, cert)
    assert not _is_correct({"real_issue": False, "category": "certificate"}, cert)
    noise = BY_TID["throttle_queued"]
    assert _is_correct({"real_issue": False, "category": "anything"}, noise)   # noise: verdict is enough


def test_event_grades_mixed_group():
    from triage import _event_grades
    real = {"real_issue": True, "category": "authentication"}
    noise = {"real_issue": False, "category": "transient_recovered"}
    # 3 events: 2 real auth failures + 1 recovered retry in the same group
    g = _event_grades(real, {"auth_expired": 2, "timeout_recovered": 1})
    assert g == {"events_total": 3, "events_correct": 2, "events_real": 2, "events_missed": 0,
                 "events_false_alarm": 1}
    g = _event_grades(noise, {"auth_expired": 2, "timeout_recovered": 1})
    assert (g["events_correct"], g["events_missed"], g["events_false_alarm"]) == (1, 2, 0)

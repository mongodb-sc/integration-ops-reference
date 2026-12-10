"""Synthetic HR-system integration logs (Workday-style) with an answer key.

Nothing here comes from a real tenant: integration names, IDs, hosts and messages are
generated. The shape follows a typical HR-system integration estate — inbound and
outbound EIBs, Core Connectors and Studio integrations to payroll, benefits, banks,
background-check and learning vendors — running overnight, about 2,300 events a day
(~70,000 a month).

Every non-success event comes from an error *template* with a ground truth: is it a real
issue, which category, the cause and the fix. The pipeline never sees the answer key;
the evaluation compares the assistant's analysis against it.

    from data import generate
    stats = generate(db, days=7)
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from ingest import prepare

# ------------------------------------------------------------------ catalog
SYSTEMS = [
    # (system, vendor-ish target, direction, type, schedule)
    ("Payroll", "PayrollProvider", "outbound", "Core Connector", "daily"),
    ("Payroll", "PayrollProvider", "inbound", "EIB", "daily"),
    ("Benefits", "BenefitsCarrier", "outbound", "Core Connector", "daily"),
    ("Benefits", "BenefitsCarrier", "inbound", "EIB", "weekdays"),
    ("Time Tracking", "TimeClock", "inbound", "Studio", "daily"),
    ("Banking", "BankFeed", "outbound", "Studio", "weekdays"),
    ("Background Check", "ScreeningVendor", "outbound", "Core Connector", "daily"),
    ("Learning", "LearningPlatform", "outbound", "EIB", "daily"),
    ("Recruiting", "JobBoard", "inbound", "Studio", "daily"),
    ("Expenses", "ExpenseTool", "inbound", "EIB", "weekdays"),
    ("Directory", "IdentityProvider", "outbound", "Studio", "daily"),
    ("Pension", "PensionAdmin", "outbound", "EIB", "monthly"),
    ("Tax", "TaxFiling", "outbound", "Core Connector", "weekdays"),
    ("Stock Plan", "EquityAdmin", "outbound", "EIB", "weekdays"),
    ("Compensation", "CompSurvey", "outbound", "EIB", "weekdays"),
]
REGIONS = ["US", "UK", "CA", "DE", "SG"]

CATEGORIES = {
    "authentication": "Credentials or tokens rejected or expired (401/403 from the endpoint).",
    "data_validation": "A record fails a business rule or references a value that doesn't exist.",
    "missing_required_field": "A required field is empty for one or more records.",
    "duplicate_record": "The target already has the record (same key) and rejects it.",
    "file_format_change": "The file's columns or layout don't match what the integration expects.",
    "missing_file": "An expected file didn't arrive on a day it should have.",
    "permissions": "The integration user can't read or write a location (SFTP, folder, API scope).",
    "certificate": "A TLS certificate is expiring or expired.",
    "connectivity": "Timeouts or refused connections that didn't recover on retry.",
    # noise categories (not real issues)
    "transient_recovered": "A timeout or throttle that succeeded on automatic retry.",
    "no_data_expected": "No file / zero records on a day none was expected.",
    "maintenance_window": "Service unavailable during a scheduled maintenance window.",
}
NOISE_CATEGORIES = {"transient_recovered", "no_data_expected", "maintenance_window"}


@dataclass
class Template:
    tid: str
    status: str            # Failed | Completed with Warnings | Error
    code: str
    message: str           # with {placeholders}
    category: str
    real: bool
    cause: str
    fix: str
    weight: float          # relative frequency among non-success events


TEMPLATES = [
    Template("auth_expired", "Failed", "HTTP-401",
             "401 Unauthorized: OAuth access token expired for endpoint https://{host}/api/v2/{res} "
             "(integration user ISU_{sys_id})",
             "authentication", True, "The integration system user's OAuth refresh token or password expired.",
             "Rotate the ISU credential / regenerate the refresh token in the integration's security "
             "settings, then re-run the integration.", 3),
    Template("cost_center", "Error", "VAL-1102",
             "Validation error: Cost_Center_ID '{cc}' not found for worker {wid} (row {row})",
             "data_validation", True, "Workers reference a cost center that was renamed or inactivated.",
             "Update the cost center mapping (or reactivate the cost center), then reprocess the "
             "failed rows.", 5),
    Template("invalid_worker", "Error", "VAL-1203",
             "Worker ID {wid} does not exist or is terminated as of {date}",
             "data_validation", True, "The file references terminated or unknown workers.",
             "Remove terminated workers from the vendor file or fix the worker ID crosswalk; reprocess.", 4),
    Template("missing_paygroup", "Error", "VAL-1301",
             "Required field 'Pay_Group' missing for worker {wid}",
             "missing_required_field", True, "New hires were loaded without a pay group.",
             "Assign the pay group on the new hires' job data, then re-run.", 4),
    Template("duplicate", "Error", "TGT-409",
             "409 Conflict: Employee {wid} already exists in target system",
             "duplicate_record", True, "The record was already sent in an earlier run (re-run or overlap).",
             "Switch the integration to update-on-match or exclude records already sent; reprocess.", 3),
    Template("schema_change", "Failed", "FMT-2001",
             "Unexpected column 'Benefit_Plan_Code_v2' in inbound file {file}; expected 24 columns, got 25",
             "file_format_change", True, "The vendor added a column to the file layout without notice.",
             "Update the inbound file mapping (or ask the vendor to revert), then re-run.", 1.5),
    Template("sftp_denied", "Failed", "SFTP-550",
             "SFTP 550 Permission denied writing to /outbound/{dir}/ on {host}",
             "permissions", True, "The integration user lost write permission on the vendor SFTP folder.",
             "Ask the vendor to restore write permission for the integration user; re-run.", 1.5),
    Template("cert_expiring", "Completed with Warnings", "TLS-090",
             "TLS certificate for {host} expires in {n} days",
             "certificate", True, "The endpoint's certificate is close to expiry.",
             "Renew the certificate (or ask the vendor to) and update the trust store before it expires.", 1),
    Template("timeout_hard", "Failed", "NET-504",
             "Request timed out after 300s calling https://{host}/api/v2/{res}; 3 retries exhausted",
             "connectivity", True, "The endpoint is down or unreachable and retries didn't recover.",
             "Check the vendor's status page / network path; re-run once the endpoint responds.", 1.5),
    # ---- noise -------------------------------------------------------------
    Template("timeout_recovered", "Completed with Warnings", "NET-504",
             "Request timed out after 300s calling https://{host}/api/v2/{res}; retry 1 succeeded",
             "transient_recovered", False, "A transient timeout; the automatic retry succeeded.",
             "No action needed unless it keeps happening.", 8),
    Template("throttled_recovered", "Completed with Warnings", "HTTP-429",
             "429 Too Many Requests from {host}; backed off {n}s, retry succeeded",
             "transient_recovered", False, "Rate limiting; the back-off and retry succeeded.",
             "No action needed; consider spreading schedules if it grows.", 6),
    Template("no_file_offday", "Completed with Warnings", "FILE-404",
             "No file found in /inbound/{dir}/ matching {pattern}",
             "no_data_expected", False, "No file is expected on this day (weekend / holiday schedule).",
             "No action needed.", 6),
    Template("empty_delta", "Completed with Warnings", "FILE-000",
             "Delta file {file} contains 0 records; nothing to process",
             "no_data_expected", False, "No changes since the last run.", "No action needed.", 7),
    Template("maintenance", "Failed", "HTTP-503",
             "503 Service Unavailable from {host} during scheduled maintenance (Sat 02:00-04:00 UTC)",
             "maintenance_window", False, "The vendor's scheduled maintenance window.",
             "No action needed; the next scheduled run picks it up.", 2),
]
# Noise the deterministic rules DON'T catch (different wording): the LLM has to recognise it.
SUBTLE_NOISE = [
    Template("reset_recovered", "Completed with Warnings", "NET-104",
             "Connection reset by {host}; reconnected and completed on attempt 2",
             "transient_recovered", False, "A dropped connection that recovered on the second attempt.",
             "No action needed unless it repeats daily.", 0),
    Template("throttle_queued", "Completed with Warnings", "HTTP-429",
             "Request rate exceeded at {host}; queued {n}s and completed",
             "transient_recovered", False, "Rate limiting; the request was queued and completed.",
             "No action needed.", 0),
]
# The same "No file found" message is a REAL issue on a day a file was expected.
MISSING_FILE = Template("no_file_expected", "Completed with Warnings", "FILE-404",
                        "No file found in /inbound/{dir}/ matching {pattern}",
                        "missing_file", True, "The vendor didn't deliver the expected file.",
                        "Contact the vendor to resend the file; re-run the integration once it arrives.", 0)
# Near real time (live.py): a problem that never occurs in the overnight data, so the live
# feed shows a NEW issue being analysed within seconds while known ones come from the cache.
LIVE_NEW = Template("pay_period_locked", "Error", "VAL-1405",
                    "Time entry rejected: pay period ending {date} is locked for worker {wid}",
                    "data_validation", True, "Time entries arrived after the pay period was closed (locked).",
                    "Ask payroll to reopen the pay period, or submit the entries as an adjustment in the next "
                    "period; then reprocess the rejected entries.", 0)
BY_TID = {t.tid: t for t in TEMPLATES + SUBTLE_NOISE + [MISSING_FILE, LIVE_NEW]}


def integrations() -> list[dict]:
    out = []
    for i, (system, target, direction, itype, schedule) in enumerate(SYSTEMS):
        for region in REGIONS[: 3 if i % 3 else 4]:
            iid = f"INT-{system[:3].upper()}-{'IN' if direction == 'inbound' else 'OUT'}-{region}"
            out.append({"_id": iid, "name": f"{system} {direction} — {target} ({region})",
                        "system": system, "target": target, "direction": direction, "type": itype,
                        "region": region, "schedule": schedule,
                        "host": f"{target.lower()}-{region.lower()}.example.net",
                        "owner": f"{system.split()[0].lower()}-integrations@example.com"})
    return out


def fill(t: Template, integ: dict, rnd: random.Random, day: datetime) -> str:
    vals = {"host": integ["host"], "res": rnd.choice(["workers", "payments", "enrollments", "jobs"]),
            "sys_id": integ["_id"].replace("-", "_"), "cc": f"CC-{rnd.randint(1000, 9999)}",
            "wid": f"W{rnd.randint(100000, 999999)}", "row": rnd.randint(2, 4000),
            "date": day.date().isoformat(), "file": f"{integ['system'][:3].upper()}_{day:%Y%m%d}.csv",
            "dir": integ["system"].lower().replace(" ", "_"), "n": rnd.randint(3, 60),
            "pattern": f"{integ['system'][:3].upper()}_*.csv"}
    return t.message.format(**vals)


# Planted incidents: (day index, integration id, template id, how many events) — the
# "story" the digest should surface. Day 0 is the oldest.
PLANTED = [
    (1, "INT-PAY-OUT-US", "auth_expired", 1),
    (2, "INT-BEN-IN-UK", "schema_change", 1),
    (3, "INT-PAY-OUT-US", "auth_expired", 1),       # recurs → cache / known issue
    (4, "INT-BAN-OUT-CA", "sftp_denied", 1),
    (5, "INT-PAY-OUT-UK", "cost_center", 35),
    (6, "INT-REC-IN-US", "no_file_expected", 1),    # same text as weekend noise, but a daily feed: real
    (6, "INT-PAY-OUT-US", "auth_expired", 1),
    (6, "INT-TIM-IN-UK", "timeout_hard", 1),
    (6, "INT-PAY-IN-US", "missing_paygroup", 12),
    (6, "INT-TAX-OUT-US", "cert_expiring", 1),
]


def is_offday(schedule: str, day: datetime) -> bool:
    if schedule == "weekdays":
        return day.weekday() >= 5
    if schedule == "monthly":
        return day.day != 1
    return False


def generate(db, days: int = 7, per_day: int = 2300, seed: int = 7, end: datetime | None = None) -> dict:
    """(Re)create `integrations` and `integration_runs` with ``days`` days of events
    ending yesterday. Returns counts."""
    rnd = random.Random(seed)
    ints = integrations()
    db.integrations.drop()
    db.integrations.insert_many(ints)
    db.integration_runs.drop()
    end = (end or datetime.now(timezone.utc)).replace(hour=0, minute=0, second=0, microsecond=0)
    start = end - timedelta(days=days)
    noise_t = [t for t in TEMPLATES if not t.real]
    real_t = [t for t in TEMPLATES if t.real]
    total = 0
    for d in range(days):
        day = start + timedelta(days=d)
        # Real problems cluster: a few troubled integrations a night, each with one error
        # kind; flaky vendors produce noise the rules don't recognise.
        troubled = [(x, rnd.choice(real_t)) for x in rnd.sample(ints, 4)]
        flaky = [(x, rnd.choice(SUBTLE_NOISE)) for x in rnd.sample(ints, 5)]
        events = []
        n_err = int(per_day * rnd.uniform(0.11, 0.14))
        for i in range(per_day):
            integ = rnd.choice(ints)
            ts = day + timedelta(hours=rnd.uniform(1, 5.5))     # overnight batch, ~01:00-05:30
            run_id = hashlib.md5(f"{d}-{i}".encode()).hexdigest()[:12]
            base = {"run_id": run_id, "ts": ts, "day": day.strftime("%Y-%m-%d"), "integration": integ["_id"],
                    "direction": integ["direction"], "env": "PROD",
                    "records": rnd.randint(0, 5000), "duration_s": rnd.randint(4, 900)}
            if i >= n_err:
                events.append({**base, "status": "Completed", "code": "OK",
                               "message": f"Completed: {base['records']} records processed"})
                continue
            r = rnd.random()
            if r < 0.10:
                integ, t = rnd.choice(troubled)
            elif r < 0.17:
                integ, t = rnd.choice(flaky)
            else:
                t = rnd.choices(noise_t, [x.weight for x in noise_t])[0]
                if t.tid == "no_file_offday" and not is_offday(integ["schedule"], day):
                    t = BY_TID["empty_delta"]   # the planted missing file is the only real one
                if t.tid == "maintenance" and day.weekday() != 5:
                    t = BY_TID["timeout_recovered"]
            base.update(integration=integ["_id"], direction=integ["direction"])
            events.append({**base, "status": t.status, "code": t.code, "message": fill(t, integ, rnd, ts),
                           "_truth": t.tid})
        for pd_, iid, tid, count in PLANTED:
            if pd_ - (7 - days) != d:   # PLANTED days count back from the newest day
                continue
            integ = next(x for x in ints if x["_id"] == iid)
            t = BY_TID[tid]
            for k in range(count):
                ts = day + timedelta(hours=2, minutes=rnd.randint(0, 120))
                events.append({"run_id": f"planted-{d}-{iid}-{k}", "ts": ts, "day": day.strftime("%Y-%m-%d"),
                               "integration": iid, "direction": integ["direction"], "env": "PROD",
                               "records": rnd.randint(50, 4000), "duration_s": rnd.randint(30, 600),
                               "status": t.status, "code": t.code, "message": fill(t, integ, rnd, ts),
                               "_truth": tid, "_planted": True})
        db.integration_runs.insert_many([prepare(e) for e in events])
        total += len(events)
    db.integration_runs.create_index([("day", 1), ("status", 1)])
    db.integration_runs.create_index([("integration", 1), ("ts", -1)])
    db.integration_runs.create_index([("day", 1), ("integration", 1), ("signature", 1)])
    return {"integrations": len(ints), "events": total, "days": days,
            "first_day": start.strftime("%Y-%m-%d"), "last_day": (end - timedelta(days=1)).strftime("%Y-%m-%d")}


# ------------------------------------------------------------ seed knowledge
SEED_KNOWLEDGE = [
    # The category taxonomy: one 'term' per category (what MongoDB stores; people curate it).
    *[("term", cat, cat.replace("_", " ").title(), desc) for cat, desc in CATEGORIES.items()],
    ("runbook", "rotate isu credential", "Rotate an integration system user credential",
     "1. Open the integration system user (ISU_*) security settings. 2. Generate a new password or "
     "OAuth refresh token. 3. Update the credential in the integration's endpoint configuration. "
     "4. Re-run the failed integration and confirm it completes."),
    ("runbook", "reprocess failed rows", "Reprocess failed rows",
     "1. Fix the source data (mapping, worker, pay group). 2. Use the integration event's 'Reprocess' "
     "action, or launch the integration for the failed workers only. 3. Confirm the error count is 0."),
    ("known_issue", "no file on weekends", "No file on weekends is expected — weekday-only feeds",
     "Applies ONLY to feeds scheduled on weekdays (schedule 'weekdays', e.g. Benefits inbound, Expenses, "
     "Banking, Tax): they log 'No file found' on Saturdays and Sundays, which is expected — not an incident. "
     "It does NOT apply to daily feeds: a daily feed expects a file every day, weekends included, so "
     "'No file found' on a daily feed is a missing file on any day. Monthly feeds expect a file only on "
     "the 1st."),
    ("guideline", "retry succeeded", "Timeouts and 429s that recover",
     "A timeout or 429 whose automatic retry succeeded is transient; only escalate if the same "
     "integration needs retries on 3 or more consecutive days."),
    ("guideline", "certificate expiry", "Certificates that are about to expire",
     "A TLS certificate that expires within 60 days is a real, preventive issue even if tonight's run "
     "completed: low severity over 30 days, medium within 30 days, high within 7 days. Renew it before it "
     "expires."),
    ("guideline", "vendor maintenance", "Vendor maintenance windows",
     "Vendors take scheduled maintenance on Saturdays 02:00-04:00 UTC; 503s in that window are expected."),
]

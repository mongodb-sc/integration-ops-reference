"""Near real time: triage each event as it arrives, from a MongoDB change stream.

    ./demo live                 # feed + worker in this terminal (~35 s)
    (or the app's "Live" tab)

The overnight batch (``triage.py``) runs once a night. Here the same steps run per event:

1. A **simulated feed** writes today's integration events into ``integration_runs`` (the
   collection the overnight batch reads) — mostly successes, some noise, two known problems
   that were analysed and validated last night, and one problem never seen before.
2. A **change stream** on ``integration_runs`` delivers each new warning/error to the worker
   (successes are filtered out in the stream's own ``$match``, server-side).
3. Per event, cheapest first: **noise rule** (no LLM) → **group** into today's open issue
   with the same signature (count + 1, no LLM) → **answer cache** (a validated analysis of
   the same issue: reused, $0) → **LLM** with the same context as the batch (only for a new
   issue). The result is an incident document (``config: "live"``) within seconds.
4. The worker stores the stream's **resume token** in ``live_state``; restarted with
   ``resume=True`` it continues after the last event it processed.

Everything it writes is cleared with ``LiveRunner.reset()`` (or by ``./demo setup``).
"""

from __future__ import annotations

import logging
import random
import sys
import threading
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(HERE), str(ROOT)]

from data import BY_TID, fill  # noqa: E402
from ingest import prepare  # noqa: E402
from triage import Triage, TriageConfig, classify_stages, sig_hash  # noqa: E402

logger = logging.getLogger(__name__)

LIVE_LABEL = "live"
STATE_ID = "live"

# (seconds after start, integration, template id, events, seconds between them)
SCRIPT = [
    (1.0, None, "empty_delta", 1, 0),                  # noise: a rule filters it, no LLM
    (3.0, "INT-PAY-IN-US", "missing_paygroup", 4, 0.7),   # known: validated last night → reused, $0
    (7.0, None, "timeout_recovered", 1, 0),            # noise (rule)
    (9.0, "INT-TIM-IN-US", "pay_period_locked", 6, 1.2),  # NEW: analysed by the LLM, then grouped
    (13.0, None, "throttled_recovered", 1, 0),          # noise (rule)
    (17.0, "INT-TAX-OUT-US", "cert_expiring", 1, 0),    # known → reused
    (20.0, "INT-TIM-IN-UK", "timeout_hard", 2, 1.0),    # known → reused, then grouped
]
FEED_SECONDS = 26          # successes keep arriving until then
SUCCESS_PER_SECOND = 4


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class LiveRunner:
    """Feed + change-stream worker, each in a background thread (one runner per process)."""

    def __init__(self, t: Triage):
        self.t = t
        self.db = t.db
        self.ints = {i["_id"]: i for i in self.db.integrations.find()}
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.on_event = None          # optional callback(dict) for each processed event (CLI)

    # -------------------------------------------------------------- state
    def state(self) -> dict:
        return self.db.live_state.find_one({"_id": STATE_ID}) or {}

    def running(self) -> bool:
        return any(th.is_alive() for th in self._threads)

    def incidents(self) -> list[dict]:
        return list(self.t.inc.find({"config": LIVE_LABEL, "day": today()}).sort("detected_at", -1))

    def log(self, limit: int = 15) -> list[dict]:
        return list(self.db.live_log.find().sort("at", -1).limit(limit))

    def reset(self) -> None:
        self.stop()
        self.db.integration_runs.delete_many({"live": True})
        self.t.inc.delete_many({"config": LIVE_LABEL})
        self.db.live_log.delete_many({})
        self.db.live_state.delete_one({"_id": STATE_ID})

    # -------------------------------------------------------------- control
    def start(self, reset: bool = True, resume: bool = False, speed: float = 1.0) -> None:
        """Open the change stream (before any event is written, so none is missed), then
        start the worker and the feed."""
        if self.running():
            return
        if reset:
            self.reset()
        self._stop.clear()
        token = (self.state() or {}).get("resume_token") if resume else None
        pipeline = [{"$match": {"operationType": "insert", "fullDocument.live": True,
                                "fullDocument.status": {"$ne": "Completed"}}}]
        stream = self.db.integration_runs.watch(pipeline, resume_after=token, max_await_time_ms=500)
        self.db.live_state.update_one({"_id": STATE_ID}, {"$set": {
            "started_at": datetime.now(timezone.utc), "running": True, "feed_done": False, "day": today()}},
            upsert=True)
        self._threads = [threading.Thread(target=self._work, args=(stream,), daemon=True, name="live-worker"),
                         threading.Thread(target=self._feed, args=(speed,), daemon=True, name="live-feed")]
        for th in self._threads:
            th.start()

    def stop(self) -> None:
        self._stop.set()
        for th in self._threads:
            th.join(timeout=10)
        self._threads = []
        self.db.live_state.update_one({"_id": STATE_ID}, {"$set": {"running": False}})

    def wait(self, timeout: float = 180) -> bool:
        """Block until the feed has finished and the worker has caught up (CLI, tests)."""
        deadline = time.time() + timeout
        while time.time() < deadline and self.running():
            time.sleep(0.5)
        return not self.running()

    # ----------------------------------------------------------------- feed
    def _feed(self, speed: float) -> None:
        """Write today's events: scripted problems + noise, and a steady trickle of successes."""
        rnd = random.Random()
        day, t0 = today(), time.time()
        ints = list(self.ints.values())
        plan = []   # (offset, integration or None, template id)
        for at, iid, tid, n, gap in SCRIPT:
            plan += [(at + k * gap, iid, tid) for k in range(n)]
        plan += [(k / SUCCESS_PER_SECOND, None, None) for k in range(FEED_SECONDS * SUCCESS_PER_SECOND)]
        plan.sort(key=lambda x: x[0])
        try:
            for offset, iid, tid in plan:
                wait = t0 + offset / speed - time.time()
                if wait > 0 and self._stop.wait(wait):
                    return
                integ = self.ints[iid] if iid else rnd.choice(ints)
                now = datetime.now(timezone.utc)
                ev = {"run_id": f"live-{uuid.uuid4().hex[:10]}", "ts": now, "day": day, "live": True,
                      "integration": integ["_id"], "direction": integ["direction"], "env": "PROD",
                      "records": rnd.randint(0, 5000), "duration_s": rnd.randint(4, 900)}
                if tid is None:
                    ev.update(status="Completed", code="OK", message=f"Completed: {ev['records']} records processed")
                else:
                    t = BY_TID[tid]
                    ev.update(status=t.status, code=t.code, message=fill(t, integ, rnd, now), _truth=tid)
                self.db.integration_runs.insert_one(prepare(ev))
                self.db.live_state.update_one({"_id": STATE_ID}, {"$inc": {"events": 1}})
        except Exception as e:  # noqa: BLE001
            logger.warning("live feed stopped: %s", e)
        finally:
            self.db.live_state.update_one({"_id": STATE_ID}, {"$set": {"feed_done": True}})

    # --------------------------------------------------------------- worker
    def _work(self, stream) -> None:
        idle_after_feed = 0.0
        try:
            with stream:
                while not self._stop.is_set():
                    change = stream.try_next()
                    if change is None:
                        if self.state().get("feed_done"):
                            idle_after_feed += 0.5
                            if idle_after_feed >= 3:   # caught up: the feed is over
                                return
                        continue
                    idle_after_feed = 0.0
                    try:
                        self.handle(change["fullDocument"])
                    except Exception as e:  # noqa: BLE001 - one bad event mustn't stop the stream
                        logger.warning("live triage of an event failed: %s", e)
                    self.db.live_state.update_one({"_id": STATE_ID},
                                                  {"$set": {"resume_token": stream.resume_token}})
        except Exception as e:  # noqa: BLE001
            logger.warning("change stream worker stopped: %s", e)
        finally:
            self.db.live_state.update_one({"_id": STATE_ID}, {"$set": {"running": False}})

    def handle(self, e: dict) -> dict:
        """One warning/error, cheapest step first. Returns the log entry."""
        t0 = time.time()
        integ = self.ints[e["integration"]]
        day = datetime.strptime(e["day"], "%Y-%m-%d")
        inc_state: Counter = Counter(warnings=1)
        entry = {"at": datetime.now(timezone.utc), "event_ts": e["ts"], "integration": e["integration"],
                 "code": e["code"], "message": e["message"][:140]}
        # The same noise rules as the overnight aggregation, on this one event.
        hit = next(self.db.integration_runs.aggregate([{"$match": {"_id": e["_id"]}}, *classify_stages(),
                                                       {"$project": {"_rule": 1}}]), {}).get("_rule")
        if hit:
            inc_state["filtered"] += 1
            entry.update(step="noise rule", detail=f"{hit[0]} → {hit[1]}", llm_calls=0)
        else:
            sig = e["signature"]                      # computed when the event was written
            key = sig_hash(e["integration"], sig)
            open_issue = self.t.inc.find_one_and_update(
                {"config": LIVE_LABEL, "day": e["day"], "key": key},
                {"$inc": {"count": 1}, "$max": {"last_ts": e["ts"]},
                 "$push": {"samples": {"$each": [e["message"]], "$slice": 3}}})
            if open_issue is not None:
                inc_state["grouped"] += 1
                entry.update(step="grouped", detail=f"into today's open issue (now ×{open_issue['count'] + 1})",
                             llm_calls=0)
            else:
                issue = {"key": key, "day": e["day"], "integration": e["integration"], "direction": e["direction"],
                         "code": e["code"], "status": e["status"], "signature": sig, "count": 1,
                         "samples": [e["message"]], "first_ts": e["ts"], "last_ts": e["ts"],
                         "truth": e.get("_truth"), "integration_doc": integ,
                         "day_type": "weekend" if day.weekday() >= 5 else "weekday"}
                doc = self.t.analyse(issue, TriageConfig(label=LIVE_LABEL), run_id="live")
                now = datetime.now(timezone.utc)
                ets = e["ts"] if e["ts"].tzinfo else e["ts"].replace(tzinfo=timezone.utc)
                doc.update(key=key, first_ts=e["ts"], last_ts=e["ts"], detected_at=now,
                           latency_s=round((now - ets).total_seconds(), 1))
                doc["rev"] = 1
                self.t._store_incident({"config": LIVE_LABEL, "day": e["day"], "key": key}, doc)
                act = doc["cache"]["action"]
                inc_state["issues"] += 1
                inc_state["reused" if act == "reuse" else "llm_calls"] += 1
                verdict = "REAL" if doc["real_issue"] else "noise"
                entry.update(step="reused" if act == "reuse" else ("revalidated" if act == "revalidate"
                                                                   else "analysed by the LLM"),
                             detail=f"{verdict} · {doc['analysis'].get('category')} · verdict "
                                    f"{doc['latency_s']} s after the event",
                             llm_calls=doc.get("llm_calls", 0), cost_usd=doc.get("cost_usd", 0.0),
                             tokens=doc.get("tokens", 0))
        entry["seconds"] = round(time.time() - t0, 2)
        self.db.live_state.update_one({"_id": STATE_ID}, {"$inc": dict(inc_state)})
        self.db.live_log.insert_one(dict(entry))
        if self.on_event:
            self.on_event(entry)
        return entry


def main() -> None:
    import warnings
    warnings.filterwarnings("ignore")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    import run as R
    t = Triage(R.make_agent())
    if not t.days():
        sys.exit("No overnight data yet: run ./demo setup first.")
    runner = LiveRunner(t)
    runner.on_event = lambda x: print(f"{x['at']:%H:%M:%S}  {x['integration']:<15} {x['code']:<9} "
                                      f"{x['step']:<20} {x.get('detail', '')}", flush=True)
    print(f"Watching integration_runs (change stream) · feed for {FEED_SECONDS} s · today {today()}\n", flush=True)
    runner.start(reset=True)
    runner.wait()
    s = runner.state()
    print(f"\n{s.get('events', 0)} events · {s.get('warnings', 0)} warnings/errors · {s.get('filtered', 0)} filtered "
          f"by rules · {s.get('grouped', 0)} grouped · {s.get('issues', 0)} issues: {s.get('reused', 0)} reused "
          f"($0), {s.get('llm_calls', 0)} analysed by the LLM")


if __name__ == "__main__":
    main()

"""Read back past string data for every inverter, in the background.

The nightly sync keeps each PV input's daily figures from now on, but the string
check needs about a week of history before it can judge an inverter. This job
fetches the days we are missing (one small SAJ chart request per inverter-day)
so the whole fleet can be judged at once.

* Only days on which the inverter generated, and that we do not hold yet, are
  fetched, so it can be stopped and started again without repeating work.
* It uses the spare SAJ accounts, one worker each, and leaves the primary
  account to the normal sync.
* Its state is in `saj_string_backfill`, so a restart of the service carries on.
* Nothing here raises: a failed day is counted and the job moves on.
"""
from __future__ import annotations

import datetime as dt
import queue
import threading
import time

import accounts
import backfill
import fetcher
import monitor
import pg
from saj_api import SajClient

PAUSE = 0.3             # seconds between a worker's requests
MAX_ERRORS_IN_A_ROW = 25

_lock = threading.Lock()
_stop = threading.Event()
state = {"running": False, "started_at": None, "finished_at": None, "days": None,
         "total": 0, "done": 0, "saved": 0, "errors": 0, "last_error": None,
         "workers": 0, "stopped": False}


def _db(sql, params=None) -> list[dict]:
    with backfill._db_lock:       # pg keeps one connection; share backfill's lock
        r = pg.run(sql, params)
    if not isinstance(r, dict) or "error" in r:
        raise RuntimeError(f"string history db: {r}")
    return r.get("rows") or []


def _remember(running: bool, days: int | None = None) -> None:
    """Persist whether the job should be running, so a restart can resume it."""
    try:
        _db("create table if not exists saj_string_backfill ("
            "id integer primary key, running boolean, days integer, updated_at timestamptz)")
        _db("insert into saj_string_backfill (id, running, days, updated_at) "
            "values (1, $1, $2, now()) on conflict (id) do update set "
            "running = excluded.running, days = coalesce(excluded.days, "
            "saj_string_backfill.days), updated_at = now()", [running, days])
    except Exception as e:  # noqa: BLE001 — the job still runs, it just won't resume
        print(f"[string-history] state not saved: {e}", flush=True)


def missing_days(days: int) -> list[tuple[str, str]]:
    """(inverter, day) pairs that generated in the last `days` and have no string data."""
    today = monitor._myt_today()
    rows = _db(
        "select e.device_sn, e.day::text as day from saj_daily_energy e "
        "where e.kwh > 0 and e.day >= $1::date and e.day < $2::date "
        "and not exists (select 1 from saj_string_day s "
        "                where s.device_sn = e.device_sn and s.day = e.day) "
        "order by e.device_sn, e.day desc",
        [str(today - dt.timedelta(days=days)), str(today)])
    return [(str(r["device_sn"]), str(r["day"])[:10]) for r in rows]


def _pool() -> list[dict]:
    """Spare accounts first; the primary only if it is the only one there is."""
    try:
        pool = accounts.get_pool() or []
        primary = (accounts.get_primary() or {}).get("username")
    except Exception:  # noqa: BLE001
        return []
    spare = [a for a in pool if a.get("username") != primary]
    return spare or pool


def _worker(account: dict, work: "queue.Queue", make_client, pause: float) -> None:
    failures = 0
    try:
        client = make_client(account)
    except Exception as e:  # noqa: BLE001
        state["last_error"] = f"{account.get('username')}: {type(e).__name__}: {e}"[:200]
        return
    while not _stop.is_set() and failures < MAX_ERRORS_IN_A_ROW:
        try:
            sn, day = work.get_nowait()
        except queue.Empty:
            return
        try:
            rows = client.generation_chart_day(sn, day)
            with backfill._db_lock:
                saved = fetcher.save_string_day(sn, day, rows)
            state["saved"] += 1 if saved else 0
            failures = 0
        except Exception as e:  # noqa: BLE001 — one bad day, not the job
            failures += 1
            state["errors"] += 1
            state["last_error"] = f"{sn} {day}: {type(e).__name__}: {e}"[:200]
        state["done"] += 1
        time.sleep(pause)


def _run(days: int, make_client, pause: float) -> None:
    try:
        monitor.ensure_schema()
        todo = missing_days(days)
        work: "queue.Queue" = queue.Queue()
        for item in todo:
            work.put(item)
        pool = _pool()
        state.update(total=len(todo), workers=len(pool))
        print(f"[string-history] {len(todo)} inverter-days, {len(pool)} workers", flush=True)
        if todo and not pool:
            state["last_error"] = "no SAJ account available (add one at /accounts)"
        threads = [threading.Thread(target=_worker, args=(a, work, make_client, pause),
                                    daemon=True) for a in pool]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if not _stop.is_set():
            _remember(False)        # finished (or every worker gave up): do not resume
        print(f"[string-history] finished: {state}", flush=True)
        monitor.refresh()           # judge the fleet on what was just read
    except Exception as e:  # noqa: BLE001
        state["last_error"] = f"{type(e).__name__}: {e}"[:300]
        print(f"[string-history] failed: {e}", flush=True)
    finally:
        state.update(running=False, stopped=_stop.is_set(),
                     finished_at=dt.datetime.now(dt.timezone.utc).isoformat())


def _client(account: dict) -> SajClient:
    return SajClient(username=account["username"], password=account["password"],
                     org_code=account.get("org_code") or "OAhz")


def start(days: int = 30, make_client=_client, pause: float = PAUSE) -> dict:
    """Start the read-back in the background. A second start while running is a no-op."""
    with _lock:
        if state["running"]:
            return {"status": "already_running", **state}
        _stop.clear()
        state.update(running=True, started_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                     finished_at=None, days=days, total=0, done=0, saved=0, errors=0,
                     last_error=None, workers=0, stopped=False)
        _remember(True, days)
        threading.Thread(target=_run, args=(days, make_client, pause), daemon=True).start()
    return {"status": "started", **state}


def stop() -> dict:
    """Stop after the requests in flight. Start again later to carry on."""
    _stop.set()
    _remember(False)
    return {"status": "stopping", **state}


def resume_if_interrupted() -> None:
    """Called at startup: carry on a job the last restart cut short."""
    try:
        rows = _db("select running, days from saj_string_backfill where id = 1")
        if rows and rows[0].get("running"):
            print("[string-history] resuming after restart", flush=True)
            start(int(rows[0].get("days") or 30))
    except Exception:  # noqa: BLE001 — no table yet means nothing to resume
        pass

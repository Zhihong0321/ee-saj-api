"""Repair a window of history: re-pull truncated days, resync the daily totals.

Two runs are intended, same script, different window:

    python repair_history.py --days 14              # quick, run it now
    python repair_history.py --days 60 --prune      # overnight, then trim to 60 days

What it does per device, for the last `--days` completed MYT days:

  1. re-pulls every day whose stored 5-min copy is TRUNCATED (samples sitting
     entirely inside 06:00-18:00 MYT — the old daylight-cutoff damage). Days
     already complete cost nothing; the upsert is keyed on (device_sn, ts), so
     a re-pull repairs in place and never duplicates.
  2. refreshes `saj_daily_energy.kwh` for the months the window touches, so the
     daily total served is the portal's own figure — the number the SAJ app
     shows. This is one call per device-MONTH, so it is the cheap half.

`--prune` then hands over to the normal retention pass, which rolls every day up
and deletes the 5-min rows below the floor. That floor is the window this run
just repaired, so what is kept is exactly what was repaired — `--days 60
--prune` leaves 60 days and drops the rest. It is the same guarded prune
retention always uses: a day is only deleted once its rollup row exists, and
`saj_daily_energy` is never pruned, so daily totals outlive the 5-min rows.

That is a one-time trim. To hold the window there from then on, set RETAIN_DAYS
(e.g. 60) in the environment — it restates the retention policy in days, and the
nightly pass reads it.

Idempotent, and that is the resume story — a run killed halfway leaves repaired
days repaired, and re-running only picks up what is still damaged. No progress
table, no cursor.

Work is spread over every active SAJ account (/accounts), one worker each,
because the portal allows a single session per account.

Env:
  DATABASE_URL  or  PG_PROXY_TOKEN     prod DB
  RETAIN_DAYS=60                       ONGOING retention floor in days (not used
                                       by --prune, which follows --days)
  REPAIR_REQ_INTERVAL=0.05             extra sleep between calls, per worker
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import os
import threading
import time

import pg
import accounts
import backfill
import fetcher
import portal_daily
import retention
from saj_api import SajClient

REQ_INTERVAL = float(os.environ.get("REPAIR_REQ_INTERVAL", "0.05"))

# pg's direct backend shares ONE psycopg2 connection across every thread, so DB
# writes have to be serialised there. The HTTP proxy backend builds an
# independent request per call and holds no shared state, so the same lock would
# do nothing but throttle the whole run down to a single worker — measured at
# ~4x slower on a fleet-sized run. Pick the lock to match the backend.
_db_lock = (threading.Lock() if pg.backend() == "database_url"
            else contextlib.nullcontext())
_print_lock = threading.Lock()


def _log(msg: str) -> None:
    with _print_lock:
        print(msg, flush=True)


def _devices(limit: int | None) -> list[str]:
    r = pg.run("select device_sn from saj_device order by device_sn")
    sns = [row["device_sn"] for row in r.get("rows", [])]
    return sns[:limit] if limit else sns


class _Counts:
    """Totals across workers. Guarded — every worker adds to the same numbers."""

    def __init__(self):
        self.lock = threading.Lock()
        self.devices = self.repaired = self.skipped = self.rows = 0
        self.portal_days = self.errors = self.unreadable = 0

    def add(self, **kw):
        with self.lock:
            for k, v in kw.items():
                setattr(self, k, getattr(self, k) + v)

    def line(self, total: int, t0: float) -> str:
        return (f"devices={self.devices}/{total} repaired_days={self.repaired} "
                f"ok_days={self.skipped} rows={self.rows} "
                f"portal_days={self.portal_days} unreadable={self.unreadable} "
                f"err={self.errors} "
                f"({time.time() - t0:.0f}s)")


def _is_permission_error(e: Exception) -> bool:
    """SAJ 10003 — the org cannot read this device at all any more.

    Verified against every account in the pool, including the full-access one:
    it is not per-account scope, it is a device the portal will not serve to us
    (transferred away, deleted, decommissioned) while our catalog still lists
    it. Retrying it on another day or another login cannot succeed.
    """
    return getattr(e, "err_code", None) == 10003


def _repair_5min(client, sn: str, start: dt.date, end: dt.date,
                 counts: _Counts, dry_run: bool) -> bool:
    """Re-pull every day in the window whose stored copy is truncated.

    Returns False if the device turned out to be unreadable, so the caller can
    stop spending calls on it.
    """
    try:
        complete = backfill._complete_days(sn, start, end)
    except Exception as e:  # noqa: BLE001 — a lookup failure must not skip the device
        _log(f"  {sn} complete-days failed ({e}); treating the window as damaged")
        complete = set()

    day = start
    while day <= end:
        if day in complete:
            counts.add(skipped=1)
        elif dry_run:
            counts.add(repaired=1)
        else:
            try:
                rows = fetcher._completed_day_rows(client, sn, day.isoformat())
                if rows:
                    with _db_lock:
                        n = fetcher._upsert_readings(sn, rows)
                    counts.add(rows=n)
                counts.add(repaired=1)
            except Exception as e:  # noqa: BLE001 — one bad day never stops the device
                if _is_permission_error(e):
                    # Every remaining day would fail identically. Count the
                    # device once, not once per day, and move on.
                    counts.add(unreadable=1)
                    _log(f"  {sn} unreadable (SAJ denies the whole device); skipping")
                    return False
                counts.add(errors=1)
                _log(f"  {sn} {day} FAIL {e}")
            if REQ_INTERVAL:
                time.sleep(REQ_INTERVAL)
        day += dt.timedelta(days=1)
    return True


def _repair_device(client, sn: str, start: dt.date, end: dt.date, days: int,
                   counts: _Counts, dry_run: bool, daily_only: bool) -> None:
    """Repair this device: truncated 5-min days, then its daily totals."""
    if not daily_only:
        if not _repair_5min(client, sn, start, end, counts, dry_run):
            return          # SAJ will not serve this device; the portal call would fail too
    if dry_run:
        return
    try:
        with _db_lock:
            counts.add(portal_days=portal_daily.sync_device(client, sn, days))
    except Exception as e:  # noqa: BLE001 — no fallback: these days will read empty
        if _is_permission_error(e):
            counts.add(unreadable=1)
            _log(f"  {sn} unreadable (SAJ denies the whole device); skipping")
            return
        counts.add(errors=1)
        _log(f"  {sn} portal-daily FAIL {e}")


def _worker(name: str, acct: dict, queue: list, qlock: threading.Lock,
            start: dt.date, end: dt.date, days: int, counts: _Counts,
            total: int, t0: float, dry_run: bool, daily_only: bool) -> None:
    try:
        client = SajClient(username=acct["username"], password=acct["password"],
                           org_code=acct.get("org_code") or "OAhz")
    except Exception as e:  # noqa: BLE001
        _log(f"[repair:{name}] client init failed: {e}")
        return
    _log(f"[repair:{name}] up on {acct['username']}")

    while True:
        with qlock:
            if not queue:
                break
            sn = queue.pop()
        _repair_device(client, sn, start, end, days, counts, dry_run, daily_only)
        counts.add(devices=1)
        if counts.devices % 25 == 0 or counts.devices == total:
            _log(f"[repair] {counts.line(total, t0)}")
    _log(f"[repair:{name}] done")


def _parse_args():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--days", type=int, default=14,
                   help="completed days back from yesterday to repair (default 14)")
    p.add_argument("--daily-only", action="store_true",
                   help="skip the 5-min re-pull; only resync the daily totals "
                        "from the portal (the fast half — fixes the numbers)")
    p.add_argument("--prune", action="store_true",
                   help="DESTRUCTIVE: after repairing, roll up and delete 5-min "
                        "rows older than the window just repaired, so what is "
                        "kept is exactly what was repaired")
    p.add_argument("--dry-run", action="store_true",
                   help="report what would be repaired and pruned; write nothing")
    p.add_argument("--limit", type=int, help="cap device count (testing)")
    return p.parse_args()


def _prune_target(floor: dt.date) -> dict:
    """What `--prune` would delete, so the run can state it before doing it."""
    r = pg.run("select count(*) as n, min(ts) as lo, max(ts) as hi "
               "from saj_reading where ts < $1::timestamptz",
               [f"{floor.isoformat()} 00:00:00+08"])
    rows = (r.get("rows") or [{}])[0]
    return {"rows": int(rows.get("n") or 0), "oldest": rows.get("lo"),
            "newest": rows.get("hi")}


def main():
    args = _parse_args()
    pool = accounts.get_pool()
    if not pool:
        raise SystemExit("no active SAJ accounts configured (add one at /accounts)")

    if not args.dry_run:      # --dry-run writes nothing at all, DDL included
        portal_daily.ensure_schema()
    # Yesterday back: today is still accumulating and belongs to the normal sync.
    end = backfill._window_end()
    start = end - dt.timedelta(days=args.days - 1)

    sns = _devices(args.limit)
    total = len(sns)
    counts, t0 = _Counts(), time.time()
    _log(f"[repair] backend={pg.backend()} devices={total} window={start}..{end} "
         f"workers={len(pool)} daily_only={args.daily_only} dry_run={args.dry_run}")

    # Say what the destructive step will take BEFORE spending an hour repairing.
    if args.prune:
        tgt = _prune_target(start)
        _log(f"[repair] --prune will delete {tgt['rows']} 5-min rows before {start} "
             f"(stored range {tgt['oldest']} .. {tgt['newest']}), each day guarded "
             f"by its own rollup. Daily totals survive: saj_daily_energy is never pruned.")

    queue, qlock = list(reversed(sns)), threading.Lock()
    threads = [threading.Thread(target=_worker,
                                args=(f"w{i}", acct, queue, qlock, start, end,
                                      args.days, counts, total, t0, args.dry_run,
                                      args.daily_only),
                                daemon=True)
               for i, acct in enumerate(pool, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    _log(f"[repair] DONE {counts.line(total, t0)}")


    if args.prune and args.dry_run:
        _log("[repair] --dry-run: nothing pruned")
    elif args.prune:
        # Floor is the window we just repaired, so what is kept is exactly what
        # was repaired — the two cannot drift apart via a separate setting.
        _log(f"[repair] retention: rolling up, then pruning below {start}")
        _log(f"[repair] retention: {retention.enforce(floor=start)}")

    return 1 if counts.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

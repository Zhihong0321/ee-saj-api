"""EE SAJ Data Fetcher — HTTP API on Railway.

Trigger a fetch of the 5-min generation feed from the SAJ portal into prod
`saj_reading`, keyed by device serial or plant UID.

    POST /fetch/device/{device_sn}?days=1[&force=true]   one inverter
    POST /fetch/plant/{plant_uid}?days=1[&force=true]     every inverter in a plant
    POST /sync/fast?customer=NAME | ?plant=NAME           one named account, by name
    GET  /fast                                            fast-sync control page (browser)
    GET  /sync/fast/log                                   recent fast syncs + debug log
    GET  /device/{device_sn}/latest                       confirm what landed
    GET  /backfill                                        one-time history copy UI
    GET  /health                                          liveness + config

Two intended use modes:
  * Daytime, per-visit: the app POSTs /fetch/plant/{uid} when a customer opens
    their dashboard -> today's data (morning -> now) is pulled into the DB.
    A freshness gate (VISIT_FRESH_SECONDS) skips the SAJ call when the stored
    data is already fresh, so rapid re-opens don't hammer the portal.
  * Nightly 23:00 MYT: a Railway Cron runs sync_all.py -> full sweep of every
    device for the complete day (always a full pull, no gate).

Separate from both: /backfill is the one-time copy of all retained history
(see backfill.py) — a worker pool with its progress in Postgres, started and
stopped from a page in the browser and resumable across redeploys.

Auth: if TRIGGER_TOKEN is set, every /fetch call must present it as `?token=...`
or header `X-Trigger-Token: ...`.

The SAJ account is single-session, so all portal calls are serialised behind one
shared client + lock.
"""
from __future__ import annotations

import os
import time
import random
import threading
import datetime as dt

from fastapi import FastAPI, HTTPException, Header, Query, Body
from fastapi.responses import HTMLResponse, RedirectResponse

import fetcher
import pg
import r2
import backfill
import fast_sync
import retention
import accounts
import auto_link
import monitor
import string_history
import portal_daily
import sync_new_customer
from backfill_page import PAGE as BACKFILL_PAGE
from menu import with_menu
from monitor_page import PAGE as MONITOR_PAGE
from fast_sync_page import PAGE as FAST_SYNC_PAGE
from accounts_page import PAGE as ACCOUNTS_PAGE
from saj_api import SajClient, SajError

TRIGGER_TOKEN = os.environ.get("TRIGGER_TOKEN")
MAX_DAYS = int(os.environ.get("MAX_DAYS", "14"))
# Wide window for the on-demand monthly backfill + reads (app-chosen, heavier).
HISTORY_MAX_DAYS = int(os.environ.get("HISTORY_MAX_DAYS", "31"))
# per-visit gate: skip the SAJ pull if today's newest stored reading is younger
# than this (data is 5-min cadence, so ~4 min avoids redundant pulls on refresh).
VISIT_FRESH_SECONDS = int(os.environ.get("VISIT_FRESH_SECONDS", "240"))

app = FastAPI(title="EE SAJ Data Fetcher", version="1.3.0")

_lock = threading.Lock()
_client: SajClient | None = None


def _get_client() -> SajClient:
    """The shared portal client, logged in as the DB-configured primary account."""
    global _client
    if _client is None:
        acct = accounts.get_primary()
        if not acct:
            raise HTTPException(
                500, "no primary SAJ account configured — add one at /accounts")
        _client = SajClient(username=acct["username"], password=acct["password"],
                            org_code=acct.get("org_code") or "OAhz")
    return _client


def _reset_client() -> None:
    """Drop the cached client so the next call re-reads credentials from the DB.

    Called after any account edit — a rotated password or a new primary must take
    effect on the very next portal call, not after a redeploy.
    """
    global _client
    with _lock:
        _client = None


def _primary_username() -> str | None:
    try:
        acct = accounts.get_primary()
        return acct["username"] if acct else None
    except Exception:  # noqa: BLE001 — health must never 500 over this
        return None


def _check_auth(token: str | None):
    if TRIGGER_TOKEN and token != TRIGGER_TOKEN:
        raise HTTPException(401, "missing or invalid trigger token")


@app.get("/")
def home(accept: str | None = Header(None)):
    """People get the report; programs that ask without wanting HTML get /health."""
    if "text/html" in (accept or ""):
        return RedirectResponse("/monitor")
    return health()


@app.get("/health")
def health():
    return {
        "ok": True,
        "service": "ee-saj-api",
        "version": app.version,
        "revision": os.environ.get("RAILWAY_GIT_COMMIT_SHA"),
        "deployment_id": os.environ.get("RAILWAY_DEPLOYMENT_ID"),
        "environment": os.environ.get("RAILWAY_ENVIRONMENT_NAME"),
        "db_backend": pg.backend(),
        "saj_account": _primary_username(),
        "protected": bool(TRIGGER_TOKEN),
        "visit_fresh_seconds": VISIT_FRESH_SECONDS,
        "r2_image_mirror": r2.enabled(),
        "pages": {"daily_report": "/monitor", "guide": "/monitor/guide", "fast_sync": "/fast", "backfill": "/backfill",
                  "accounts": "/accounts", "agent": "/agent", "api_docs": "/docs",
                  "sync_new_customer": "/sync/customer/new"},
        "time": dt.datetime.utcnow().isoformat() + "Z",
    }


@app.post("/fetch/device/{device_sn}")
def fetch_device(
    device_sn: str,
    days: int = Query(1, ge=1, le=MAX_DAYS, description="days of history back from today"),
    force: bool = Query(False, description="bypass the freshness gate and always pull"),
    series: bool = Query(True, description="include chart-ready series + daily kWh"),
    token: str | None = Query(None),
    x_trigger_token: str | None = Header(None),
):
    """Refresh one inverter into prod, then return display-ready data (one call)."""
    _check_auth(token or x_trigger_token)
    with _lock:
        client = _get_client()
        try:
            res = fetcher.fetch_device(client, device_sn, days=days,
                                       fresh_seconds=VISIT_FRESH_SECONDS, force=force)
        except SajError as e:
            raise HTTPException(502, f"SAJ error {e.err_code}: {e.err_msg}")
    out = {"device_sn": device_sn, "days": days, "rows_written": res["rows_written"],
           "source": res["source"], "latest": res["latest"]}
    if series:
        out["series"] = fetcher.series_for_sns([device_sn], days)
        out["daily"] = fetcher.daily_for_sns([device_sn], days)
    return out


@app.post("/fetch/plant/{plant_uid}")
def fetch_plant(
    plant_uid: str,
    days: int = Query(1, ge=1, le=MAX_DAYS, description="days of history back from today"),
    force: bool = Query(False, description="bypass the freshness gate and always pull"),
    series: bool = Query(True, description="include chart-ready series + daily kWh"),
    token: str | None = Query(None),
    x_trigger_token: str | None = Header(None),
):
    """Refresh every inverter in a plant, then return the plant's display-ready data."""
    _check_auth(token or x_trigger_token)
    with _lock:
        client = _get_client()
        try:
            per_device = fetcher.fetch_plant(client, plant_uid, days=days,
                                             fresh_seconds=VISIT_FRESH_SECONDS, force=force)
        except SajError as e:
            raise HTTPException(502, f"SAJ error {e.err_code}: {e.err_msg}")
    if not per_device:
        raise HTTPException(404, f"no devices found for plant {plant_uid}")
    sns = list(per_device.keys())
    out = {
        "plant_uid": plant_uid,
        "days": days,
        "device_count": len(sns),
        "rows_written": sum(d["rows_written"] for d in per_device.values()),
        "source": "live" if any(d["source"] == "live" for d in per_device.values()) else "cache",
        "devices": sns,
    }
    if series:
        out["series"] = fetcher.series_for_sns(sns, days)
        out["daily"] = fetcher.daily_for_sns(sns, days)
    return out


# ---- wide window: on-demand 31-day (monthly) backfill ---------------------
# Separate from the fast 7-day path on purpose. Skip-aware: the first call
# backfills the whole window from SAJ; repeat calls only re-pull today, so it's
# cheap to call again. The app decides when a 30/31-day view is actually needed.
@app.post("/fetch/device/{device_sn}/last31")
def fetch_device_last31(
    device_sn: str,
    days: int = Query(31, ge=8, le=HISTORY_MAX_DAYS,
                      description="days of history back from today (wide window)"),
    force: bool = Query(False, description="re-pull every day, even already-stored past days"),
    series: bool = Query(True, description="include chart-ready series + daily kWh"),
    token: str | None = Query(None),
    x_trigger_token: str | None = Header(None),
):
    """Backfill up to `days` (default 31) for one inverter, then return the window."""
    _check_auth(token or x_trigger_token)
    with _lock:
        client = _get_client()
        try:
            res = fetcher.fetch_device_history(client, device_sn, days=days, force=force)
        except SajError as e:
            raise HTTPException(502, f"SAJ error {e.err_code}: {e.err_msg}")
    out = {"device_sn": device_sn, "days": days,
           "rows_written": res["rows_written"], "days_pulled": res["days_pulled"],
           "days_skipped": res["days_skipped"], "latest": res["latest"]}
    if series:
        out["series"] = fetcher.series_for_sns([device_sn], days)
        out["daily"] = fetcher.daily_for_sns([device_sn], days)
    return out


@app.post("/fetch/plant/{plant_uid}/last31")
def fetch_plant_last31(
    plant_uid: str,
    days: int = Query(31, ge=8, le=HISTORY_MAX_DAYS,
                      description="days of history back from today (wide window)"),
    force: bool = Query(False, description="re-pull every day, even already-stored past days"),
    series: bool = Query(True, description="include chart-ready series + daily kWh"),
    token: str | None = Query(None),
    x_trigger_token: str | None = Header(None),
):
    """Backfill up to `days` (default 31) for every inverter in a plant, then return it.

    NOTE: a cold first call pulls one SAJ request per missing day per device and runs
    synchronously — expect several seconds to ~a minute for a multi-inverter plant.
    Subsequent calls are fast (only today is re-pulled).
    """
    _check_auth(token or x_trigger_token)
    with _lock:
        client = _get_client()
        try:
            per_device = fetcher.fetch_plant_history(client, plant_uid, days=days, force=force)
        except SajError as e:
            raise HTTPException(502, f"SAJ error {e.err_code}: {e.err_msg}")
    if not per_device:
        raise HTTPException(404, f"no devices found for plant {plant_uid}")
    sns = list(per_device.keys())
    out = {
        "plant_uid": plant_uid,
        "days": days,
        "device_count": len(sns),
        "rows_written": sum(d["rows_written"] for d in per_device.values()),
        "days_pulled": sum(d["days_pulled"] for d in per_device.values()),
        "days_skipped": sum(d["days_skipped"] for d in per_device.values()),
        "devices": sns,
    }
    if series:
        out["series"] = fetcher.series_for_sns(sns, days)
        out["daily"] = fetcher.daily_for_sns(sns, days)
    return out


# ---- read-only: chart data straight from prod (no SAJ call) ---------------
@app.get("/device/{device_sn}/series")
def device_series(device_sn: str,
                  days: int = Query(1, ge=1, le=HISTORY_MAX_DAYS)):
    return {"device_sn": device_sn, "days": days,
            "series": fetcher.series_for_sns([device_sn], days),
            "daily": fetcher.daily_for_sns([device_sn], days)}


@app.get("/plant/{plant_uid}/series")
def plant_series(plant_uid: str,
                 days: int = Query(1, ge=1, le=HISTORY_MAX_DAYS)):
    sns = fetcher.plant_sns(plant_uid)
    return {"plant_uid": plant_uid, "days": days, "device_count": len(sns),
            "series": fetcher.series_for_sns(sns, days),
            "daily": fetcher.daily_for_sns(sns, days)}


# ---- plant generation by named period (today/yesterday/last2/week/month) ---
@app.get("/plant/{plant_uid}/generation")
def plant_generation(
    plant_uid: str,
    period: str = Query("today", description="today | yesterday | last2 | week | month "
                                              "(month = month-to-date)"),
):
    """Per-day kWh for a named period, straight from prod — no SAJ call.

    One source: `saj_daily_energy`, the portal's own figure (see
    `fetcher.daily_for_sns`). A device-day with no portal figure is absent
    from `daily` and from the total — a visible gap, never a quietly wrong
    number. Fill gaps by syncing that plant (e.g. /fetch/plant/{uid}?days=N)
    and re-run this.
    """
    try:
        start, end = fetcher.period_bounds(period)
    except ValueError as e:
        raise HTTPException(400, str(e))
    sns = fetcher.plant_sns(plant_uid)
    daily = fetcher.daily_for_sns_between(sns, start, end)
    return {
        "plant_uid": plant_uid,
        "period": period,
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "device_count": len(sns),
        "daily": daily,
        "total_kwh": sum(d["kwh"] for d in daily if d["kwh"] is not None),
    }


# ---- catalog search: a name -> candidate customers + their plant ids -------
@app.get("/customers/search")
def customers_search(
    name: str = Query(..., min_length=1, description="customer or plant name to find"),
    limit: int = Query(20, ge=1, le=100, description="cap on customers returned"),
    token: str | None = Query(None),
    x_trigger_token: str | None = Header(None),
):
    """Resolve a typed name to customer/plant-id candidates, read-only.

    Two passes over the catalog mirror: customer names first (exact normalized
    name wins, else every query word must appear as a whole word — the same
    rules /sync/fast resolves by), then plant names for queries that only exist
    in the plant title, e.g. a site word or the installer from
    "<customer> (<site>) - <installer>". Ambiguity is data here, not an error —
    same-named customers come back as separate entries for the caller to pick
    between. Every matched customer carries its FULL plant list, matched or not:
    the caller wants the plant uids to sync.

    Reads only our mirror tables (`customer`, `saj_plant`), so it costs no
    SAJ calls; a plant synced seconds ago is visible immediately.
    """
    _check_auth(token or x_trigger_token)
    sql = (
        "select c.customer_id, c.name as customer_name, "
        "       p.plant_uid, p.plant_name "
        "from customer c left join saj_plant p on p.customer_id = c.customer_id "
        "where c.name is not null and c.name <> '' "
        "order by c.customer_id, p.plant_uid"
    )
    rows = pg.run(sql).get("rows") or []
    customers: dict[str, dict] = {}
    for r in rows:
        c = customers.setdefault(str(r["customer_id"]),
                                 {"name": r["customer_name"], "plants": []})
        if r["plant_uid"]:
            c["plants"].append({"plant_uid": str(r["plant_uid"]),
                                "plant_name": r["plant_name"]})

    matched_by: dict[str, str] = {}  # customer_id -> which pass answered
    try:
        hits = fast_sync.select_by_name(rows, "customer_name", name)
    except fast_sync.TargetAmbiguous as e:
        # _choice carries labels only; regroup by the candidates' normalized
        # names to get the ids behind them.
        want = {fast_sync.norm_name(cn) for cn in e.candidates}
        hits = [r for r in rows
                if fast_sync.norm_name(r["customer_name"]) in want]
    except fast_sync.TargetNotFound:
        hits = []
    for r in hits:
        matched_by[str(r["customer_id"])] = "by_customer_name"

    # Pass 2: queries that only live in a plant title find their customer.
    if not matched_by:
        plant_rows = [r for r in rows if r["plant_uid"]]
        try:
            phits = fast_sync.select_by_name(plant_rows, "plant_name", name)
        except fast_sync.TargetAmbiguous as e:
            want = {fast_sync.norm_name(cn) for cn in e.candidates}
            phits = [r for r in plant_rows
                     if fast_sync.norm_name(r["plant_name"]) in want]
        except fast_sync.TargetNotFound:
            phits = []
        for r in phits:
            matched_by[str(r["customer_id"])] = "by_plant_name"

    matched = [{"customer_id": cid, "customer_name": customers[cid]["name"],
                "plants": customers[cid]["plants"],
                "plant_count": len(customers[cid]["plants"]),
                "matched_by": how}
               for cid, how in matched_by.items()]
    return {"query": name, "matched": matched[:limit], "total": len(matched)}


@app.get("/device/{device_sn}/info")
def device_info(device_sn: str):
    """Inverter model / rated power / phase / firmware / image.

    Served from the DB; if not populated yet, fetched from SAJ once and cached.
    """
    row = fetcher.device_info(device_sn)
    if row and row.get("model"):
        return row
    with _lock:
        client = _get_client()
        try:
            info = fetcher.ensure_device_info(client, device_sn, force=True)
        except SajError as e:
            raise HTTPException(502, f"SAJ error {e.err_code}: {e.err_msg}")
    if info is None:
        raise HTTPException(404, f"device {device_sn} not found")
    return info


@app.get("/device/{device_sn}/latest")
def device_latest(device_sn: str):
    return {"device_sn": device_sn, "latest": fetcher.latest(device_sn)}


# ---- nightly full-fleet sync, triggered over HTTP by an external cron -----
# No Railway Cron service needed: this web service is already always-on, so a
# free external pinger (GitHub Actions schedule, cron-job.org, etc.) hitting
# this endpoint once a night is enough. Runs in a background thread and
# returns immediately — a full sweep takes minutes, longer than most free
# cron pingers wait for a response.
_sync_lock = threading.Lock()
_sync_state = {
    "running": False, "started_at": None, "finished_at": None,
    "total": 0, "done": 0, "ok": 0, "err": 0, "rows": 0, "last_error": None,
    "linking": None, "strings": None, "monitor": None,
}


def _sync_all_worker(days: int, limit: int | None):
    interval = float(os.environ.get("SAJ_REQ_INTERVAL", "1.0"))
    jitter = float(os.environ.get("SAJ_REQ_JITTER", "0.3"))
    try:
        client = _get_client()
        # First, so a device found tonight is swept tonight. Never raises: a
        # failure shows as `linking.ok = false` and the readings still sync.
        _sync_state["linking"] = auto_link.run(client, _lock)
        r = pg.run("select device_sn from saj_device order by device_sn")
        sns = [row["device_sn"] for row in r.get("rows", [])]
        if not sns:
            sns = [sn for _, _, sn in client.iter_all_devices()]
        if limit:
            sns = sns[:limit]
        _sync_state["total"] = len(sns)
        print(f"[sync-all] devices={len(sns)} days={days} interval={interval}s", flush=True)
        for sn in sns:
            try:
                with _lock:
                    res = fetcher.fetch_device(client, sn, days=days)  # no gate -> full pull
                _sync_state["rows"] += res["rows_written"]
                _sync_state["ok"] += 1
            except Exception as e:  # noqa: BLE001 — keep the sweep alive
                _sync_state["err"] += 1
                _sync_state["last_error"] = f"{sn}: {e}"
                print(f"[sync-all] {sn} FAIL {e}", flush=True)
            _sync_state["done"] += 1
            time.sleep(interval + random.uniform(0, jitter))
        print(f"[sync-all] DONE ok={_sync_state['ok']} err={_sync_state['err']} "
              f"rows={_sync_state['rows']}", flush=True)
        # Past string data for inverters already flagged, then score every plant
        # on what was just pulled. Neither raises.
        _sync_state["strings"] = monitor.collect_strings(client, _lock)
        _sync_state["monitor"] = monitor.refresh()
        # Nightly housekeeping: roll the day up and drop 5-min rows that have
        # aged out of the capture policy, so the table stops growing forever.
        try:
            print(f"[sync-all] retention: {retention.enforce()}", flush=True)
        except Exception as e:  # noqa: BLE001 — never fail the sweep over cleanup
            print(f"[sync-all] retention FAILED {e}", flush=True)
    except Exception as e:  # noqa: BLE001 — never let the thread die silently
        _sync_state["last_error"] = f"fatal: {e}"
        print(f"[sync-all] FATAL {e}", flush=True)
    finally:
        _sync_state["running"] = False
        _sync_state["finished_at"] = dt.datetime.utcnow().isoformat() + "Z"


@app.post("/sync/all")
def sync_all(
    days: int = Query(3, ge=1, le=MAX_DAYS,
                      description="days back to pull per device (>=2 re-completes "
                                  "recent days so no evening tail is ever frozen)"),
    limit: int | None = Query(None, description="cap device count (testing)"),
    token: str | None = Query(None),
    x_trigger_token: str | None = Header(None),
):
    """Kick off a full-fleet sweep in the background; returns immediately.

    Meant to be called once nightly by an external cron (no Railway Cron
    service needed). Refuses to start a second sweep while one is running.

    Starts by finding new SAJ plants/devices and linking the clear matches to
    customers (see `auto_link`); `linking` in /sync/status holds the outcome.

    Pulls today plus the last couple of completed MYT days in full every run.
    Today is still accumulating when we pull it, so its last hour only lands once
    a later pull sees it — re-fetching the recent completed days guarantees each
    day is eventually stored end-to-end (to ~19:15), never frozen at the ~18:00
    of whatever pull happened to be last that day.
    """
    _check_auth(token or x_trigger_token)
    with _sync_lock:
        if _sync_state["running"]:
            return {"status": "already_running", **_sync_state}
        _sync_state.update(running=True, started_at=dt.datetime.utcnow().isoformat() + "Z",
                           finished_at=None, total=0, done=0, ok=0, err=0, rows=0,
                           last_error=None, linking=None, strings=None, monitor=None)
        threading.Thread(target=_sync_all_worker, args=(days, limit), daemon=True).start()
    return {"status": "started", **_sync_state}


@app.get("/sync/status")
def sync_status():
    return _sync_state


# ---- fast sync: one named customer or plant -------------------------------
# Keeps the last few runs in memory so a live prod test can be inspected after
# the fact (and after an app-triggered run nobody was watching).
FAST_RUN_HISTORY = int(os.environ.get("FAST_RUN_HISTORY", "20"))
_fast_lock = threading.Lock()
_fast_runs: list[dict] = []


def _remember_fast_run(summary: dict) -> None:
    entry = {k: v for k, v in summary.items() if k != "plants"}
    entry["at"] = dt.datetime.utcnow().isoformat() + "Z"
    entry["plants"] = [{"plant_uid": p["plant_uid"], "plant_name": p["plant_name"],
                        "customer_id": p["customer_id"],
                        "devices": len(p["devices"]),
                        "rows_written": p["rows_written"]}
                       for p in summary.get("plants", [])]
    with _fast_lock:
        _fast_runs.append(entry)
        del _fast_runs[:-FAST_RUN_HISTORY]


@app.post("/sync/fast")
def sync_fast(
    customer: str | None = Query(None, description="customer name to sync"),
    plant: str | None = Query(None, description="plant name to sync"),
    customer_id: str | None = Query(None, description="exact customer id — the only "
                                    "way to pick between customers sharing a name"),
    plant_uid: str | None = Query(None, description="exact plant uid — picks one "
                                  "plant out of an ambiguous name"),
    days: int = Query(1, ge=1, le=MAX_DAYS, description="days back to pull per device"),
    refresh_catalog: bool = Query(False, description="re-read the plant row from SAJ first"),
    debug: bool = Query(True, description="include the per-step debug log in the response"),
    token: str | None = Query(None),
    x_trigger_token: str | None = Header(None),
):
    """Sync one named customer or plant — seconds, instead of the nightly sweep.

    Runs inline (a single account is a handful of devices, not the fleet), so
    the response carries the result rather than a job id. Holds the shared SAJ
    lock for the duration like the other fetch routes.

    Every response — including the 404/409/502 ones — carries the run's `log`,
    so a prod test is diagnosable from the response alone. The same lines also
    go to the service log, and the last few runs stay at `/sync/fast/log`.
    """
    _check_auth(token or x_trigger_token)
    if sum(map(bool, (customer, plant, customer_id, plant_uid))) != 1:
        raise HTTPException(
            400, "give exactly one of ?customer=, ?customer_id=, ?plant= "
                 "or ?plant_uid=")
    log = fast_sync.RunLog(debug=debug)
    try:
        with _lock:
            client = _get_client()
            out = fast_sync.run(client, customer=customer, plant=plant,
                                customer_id=customer_id, plant_uid=plant_uid,
                                days=days, refresh_catalog=refresh_catalog,
                                log=log)
        _remember_fast_run(out)
        return out
    except fast_sync.TargetAmbiguous as e:
        log.warn(f"ambiguous: {e}")
        raise HTTPException(409, {"error": "ambiguous", "query": e.query,
                                  "candidates": e.candidates[:20],
                                  "choices": e.choices[:20],
                                  "log": log.lines})
    except fast_sync.TargetNotFound as e:
        log.warn(f"not found: {e}")
        raise HTTPException(404, {"error": "not_found", "detail": str(e),
                                  "log": log.lines})
    except SajError as e:
        log.warn(f"SAJ error {e.err_code}: {e.err_msg}")
        raise HTTPException(502, {"error": "saj", "err_code": e.err_code,
                                  "detail": e.err_msg, "log": log.lines})
    except HTTPException:
        raise  # already shaped (e.g. the 500 for no primary account) — don't re-wrap
    except Exception as e:  # noqa: BLE001 — a prod test deserves the log, not a 500
        log.warn(f"unhandled {type(e).__name__}: {e}")
        raise HTTPException(500, {"error": type(e).__name__, "detail": str(e),
                                  "log": log.lines})


@app.post("/sync/customer/new")
def sync_customer_new(
    customer: str | None = Query(None, description="customer name to sync"),
    customer_id: str | None = Query(None, description="customer id to sync"),
    all_unmapped: bool = Query(False, description="sync all unmapped customers in the DB"),
    refresh_catalog: bool = Query(True, description="discover newly added plants from SAJ portal"),
    force: bool = Query(True, description="bypass freshness gate"),
    token: str | None = Query(None),
    x_trigger_token: str | None = Header(None),
):
    """Sync new customer to their device(s) and pull latest day data ONLY (days=1)."""
    _check_auth(token or x_trigger_token)
    with _lock:
        client = _get_client()
        try:
            if all_unmapped or (not customer and not customer_id):
                return sync_new_customer.sync_unmapped_customers(
                    client=client, refresh_catalog=refresh_catalog, force=force
                )
            return sync_new_customer.sync_new_customer(
                customer=customer, customer_id=customer_id,
                client=client, refresh_catalog=refresh_catalog, force=force
            )
        except Exception as e:
            if isinstance(e, LookupError):
                raise HTTPException(404, str(e))
            raise HTTPException(500, str(e))


@app.get("/fast", response_class=HTMLResponse)
@app.get("/sync/fast/page", response_class=HTMLResponse)
def fast_sync_page():
    """Browser control page for the fast sync — the endpoint is curl-only otherwise."""
    return HTMLResponse(with_menu(FAST_SYNC_PAGE, "/fast", 24))


# ---- SAJ account management (DB-backed; replaces SAJ_USER/SAJ_PASS env) -----
@app.get("/accounts", response_class=HTMLResponse)
def accounts_page():
    """Browser page to manage the SAJ portal logins the fetcher uses."""
    return HTMLResponse(with_menu(ACCOUNTS_PAGE, "/accounts", 24))


@app.get("/accounts/list")
def accounts_list(token: str | None = Query(None),
                  x_trigger_token: str | None = Header(None)):
    _check_auth(token or x_trigger_token)
    accounts.ensure_schema()
    return {"accounts": accounts.list_accounts()}


@app.post("/accounts/save")
def accounts_save(body: dict = Body(...),
                  token: str | None = Query(None),
                  x_trigger_token: str | None = Header(None)):
    """Add or update one account. Blank password on an existing account keeps it."""
    _check_auth(token or x_trigger_token)
    accounts.ensure_schema()
    try:
        res = accounts.upsert(
            username=body.get("username"), password=body.get("password"),
            org_code=body.get("org_code"), active=bool(body.get("active", True)),
            is_primary=bool(body.get("is_primary", False)),
            remarks=body.get("remarks"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    _reset_client()
    return {"ok": True, **res}


@app.post("/accounts/primary")
def accounts_primary(username: str = Query(...),
                     token: str | None = Query(None),
                     x_trigger_token: str | None = Header(None)):
    _check_auth(token or x_trigger_token)
    try:
        accounts.set_primary(username)
    except ValueError as e:
        raise HTTPException(404, str(e))
    _reset_client()
    return {"ok": True, "primary": username}


@app.post("/accounts/active")
def accounts_active(username: str = Query(...), active: bool = Query(...),
                    token: str | None = Query(None),
                    x_trigger_token: str | None = Header(None)):
    _check_auth(token or x_trigger_token)
    accounts.set_active(username, active)
    _reset_client()
    return {"ok": True, "username": username, "active": active}


@app.post("/accounts/delete")
def accounts_delete(username: str = Query(...),
                    token: str | None = Query(None),
                    x_trigger_token: str | None = Header(None)):
    _check_auth(token or x_trigger_token)
    accounts.delete(username)
    _reset_client()
    return {"ok": True, "deleted": username}


@app.post("/accounts/test")
def accounts_test(username: str = Query(...),
                  token: str | None = Query(None),
                  x_trigger_token: str | None = Header(None)):
    """Log this account into the SAJ portal once and report success/failure."""
    _check_auth(token or x_trigger_token)
    try:
        return accounts.test_login(username)
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.get("/sync/fast/log")
def sync_fast_log(limit: int = Query(5, ge=1, le=FAST_RUN_HISTORY)):
    """The last few fast syncs this instance ran, newest first.

    Railway redeploys wipe this — it is a debugging convenience for a live test
    session, not an audit trail.
    """
    with _fast_lock:
        return {"runs": list(reversed(_fast_runs))[:limit], "kept": len(_fast_runs)}


# ---- one-time historical copy: browser-driven, resumable ------------------
# The full history is ~240k SAJ calls (one device-day per call — the portal
# clamps multi-day ranges and rejects multi-device), so it runs as a background
# worker pool with its progress in Postgres, driven from /backfill.
@app.get("/backfill", response_class=HTMLResponse)
def backfill_page():
    return HTMLResponse(with_menu(BACKFILL_PAGE, "/backfill", 24))


@app.post("/backfill/start")
def backfill_start(
    window_start: str | None = Query(None, description="oldest day to copy (YYYY-MM-DD)"),
    redo: bool = Query(False, description="re-pull every day from SAJ, including days "
                                          "we already hold — repairs bad history"),
    token: str | None = Query(None),
    x_trigger_token: str | None = Header(None),
):
    _check_auth(token or x_trigger_token)
    try:
        return backfill.start(window_start, redo=redo)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, str(e))


@app.post("/backfill/stop")
def backfill_stop(
    token: str | None = Query(None),
    x_trigger_token: str | None = Header(None),
):
    _check_auth(token or x_trigger_token)
    return backfill.stop()


@app.get("/backfill/status")
def backfill_status():
    return backfill.status()


@app.get("/backfill/errors")
def backfill_errors(limit: int = Query(10, ge=1, le=100)):
    try:
        return backfill.recent_errors(limit)
    except Exception:  # noqa: BLE001
        return []


# ---- retention: daily rollup + prune of the 5-min feed --------------------
_ret_lock = threading.Lock()
_ret_state = {"running": False, "started_at": None, "finished_at": None,
              "result": None, "last_error": None}


def _retention_worker(rollup_recent_days: int, dry_run: bool):
    try:
        _ret_state["result"] = retention.enforce(rollup_recent_days, dry_run)
        print(f"[retention] {_ret_state['result']}", flush=True)
    except Exception as e:  # noqa: BLE001
        _ret_state["last_error"] = str(e)
        print(f"[retention] FAILED {e}", flush=True)
    finally:
        _ret_state["running"] = False
        _ret_state["finished_at"] = dt.datetime.utcnow().isoformat() + "Z"


@app.post("/maintenance/retention")
def maintenance_retention(
    dry_run: bool = Query(False, description="report what would happen, delete nothing"),
    rollup_recent_days: int = Query(10, ge=1, le=400,
                                    description="re-roll this many recent days; must "
                                                "cover the whole retained window after "
                                                "a history repair"),
    token: str | None = Query(None),
    x_trigger_token: str | None = Header(None),
):
    """Roll every device-day up into saj_daily_energy, then delete 5-min rows
    older than the capture policy. Returns immediately; poll the GET below."""
    _check_auth(token or x_trigger_token)
    with _ret_lock:
        if _ret_state["running"]:
            return {"status": "already_running", **_ret_state}
        _ret_state.update(running=True, started_at=dt.datetime.utcnow().isoformat() + "Z",
                          finished_at=None, result=None, last_error=None)
        threading.Thread(target=_retention_worker,
                         args=(rollup_recent_days, dry_run), daemon=True).start()
    return {"status": "started", **_ret_state}


@app.get("/maintenance/retention")
def maintenance_retention_status():
    try:
        return {**_ret_state, "stats": retention.stats()}
    except Exception as e:  # noqa: BLE001
        return {**_ret_state, "stats_error": str(e)}


# ---- monitoring: saved size, score and status per plant -------------------
@app.get("/monitor", response_class=HTMLResponse)
def monitor_page():
    """Browser page for the daily report."""
    return HTMLResponse(with_menu(MONITOR_PAGE, "/monitor"))


@app.get("/monitor/guide", response_class=HTMLResponse)
def monitor_guide():
    """How the monitoring works, with pictures, in English and Chinese."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "monitor_guide.html"), encoding="utf-8") as f:
            return HTMLResponse(with_menu(f.read(), "/monitor/guide"))
    except OSError as e:
        print(f"[monitor] guide not readable: {e}", flush=True)
        return HTMLResponse("<p>The guide file is missing from this deployment. "
                            '<a href="/monitor">Back to the report</a></p>', 503)


@app.get("/monitor/report")
def monitor_report(token: str | None = Query(None),
                   x_trigger_token: str | None = Header(None)):
    """Daily report: plants by days of data and best output vs inverter rating.

    The totals are open, like the other status endpoints, so the page always shows
    a report. The plant list holds customer names, so it needs the token.
    """
    try:
        out = monitor.daily_report()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, str(e))
    locked = bool(TRIGGER_TOKEN) and (token or x_trigger_token) != TRIGGER_TOKEN
    return {**out, "names_locked": locked, "plants": [] if locked else out["plants"]}


@app.get("/monitor/plant/{plant_uid}")
def monitor_plant(plant_uid: str, token: str | None = Query(None),
                  x_trigger_token: str | None = Header(None)):
    """One plant's stored data for the report's 30 days. No SAJ call."""
    _check_auth(token or x_trigger_token)
    return monitor.plant_detail(plant_uid)


@app.post("/monitor/strings/backfill")
def monitor_strings_backfill(
    days: int = Query(30, ge=1, le=60, description="how many past days to read back"),
    token: str | None = Query(None),
    x_trigger_token: str | None = Header(None),
):
    """Read back past string data for every inverter, in the background. Days we
    already hold are skipped, so it is safe to start again."""
    _check_auth(token or x_trigger_token)
    return string_history.start(days)


@app.post("/monitor/strings/backfill/stop")
def monitor_strings_backfill_stop(token: str | None = Query(None),
                                  x_trigger_token: str | None = Header(None)):
    _check_auth(token or x_trigger_token)
    return string_history.stop()


@app.get("/monitor/strings/backfill")
def monitor_strings_backfill_status():
    return string_history.state


@app.get("/monitor/plants")
def monitor_plants(
    status: str | None = Query(None, description="PROBLEM | LOW | OK | NO_SYSTEM_SIZE | "
                                                 "NOT_LINKED | NOT_ENOUGH_DATA"),
    token: str | None = Query(None),
    x_trigger_token: str | None = Header(None),
):
    """Every plant's saved monitoring result, worst first. No SAJ call."""
    _check_auth(token or x_trigger_token)
    try:
        return monitor.report(status)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, str(e))


@app.post("/monitor/refresh")
def monitor_refresh(token: str | None = Query(None),
                    x_trigger_token: str | None = Header(None)):
    """Recalculate everything from stored data, in the background (a minute or two).
    No SAJ call. `last_refresh` in /monitor/plants shows the outcome."""
    _check_auth(token or x_trigger_token)
    threading.Thread(target=monitor.refresh, daemon=True).start()
    return {"status": "started"}


# ---- ops agent (PROTOTYPE) ------------------------------------------------
# Natural-language questions about the fleet, answered by a Claude Agent SDK
# agent whose only tool is a read-only SELECT against the saj_* tables.
# Imported lazily so a missing claude-agent-sdk can never take down the fetcher.
@app.get("/agent", response_class=HTMLResponse)
def agent_page():
    from agent.agent_page import PAGE
    return PAGE


@app.get("/agent/data-requests")
def agent_data_requests():
    """What the agent has asked us to start syncing from SAJ. The file is on the
    container's disk, so a redeploy wipes it unless DATA_REQUEST_PATH points at
    a mounted volume — read it before you redeploy."""
    from agent import ops_agent
    reqs = ops_agent.data_requests()
    return {"count": len(reqs), "path": ops_agent.DATA_REQUEST_PATH,
            "requests": reqs}


@app.post("/agent/ask")
async def agent_ask(
    q: str = Query(..., min_length=1, description="question about the fleet, in English"),
    session: str | None = Query(None, description="session_id from a previous turn"),
    token: str | None = Query(None),
    x_trigger_token: str | None = Header(None),
):
    _check_auth(token or x_trigger_token)
    try:
        from agent import ops_agent
    except ImportError as e:  # noqa: BLE001
        raise HTTPException(501, f"agent not installed: {e}")
    return await ops_agent.ask(q, resume=session)


@app.on_event("startup")
def _remove_daylight_cutoff():
    """Drop the DB trigger that silently discarded every reading outside
    06:00–18:00 MYT.

    `saj_reject_night_readings()` returned NULL from a BEFORE INSERT/UPDATE on
    saj_reading for any ts before 06:00 or at/after 18:00 Malaysia time — so the
    evening tail (SAJ writes to ~19:15) and pre-dawn rows were dropped on write,
    with no error, for every inverter. That is the 17:55 cutoff. This service
    exists to store the full feed, so the trigger must not exist. Idempotent."""
    for sql in ("drop trigger if exists saj_reading_daylight_only on saj_reading",
                "drop function if exists saj_reject_night_readings()"):
        r = pg.run(sql)
        if isinstance(r, dict) and r.get("error"):
            print(f"[migrate] daylight-cutoff drop failed: {sql} -> {r}", flush=True)
        else:
            print(f"[migrate] daylight-cutoff: {sql}", flush=True)


@app.on_event("startup")
def _ensure_portal_daily_schema():
    """Ensure saj_daily_energy exists — the one table holding the daily total.

    SAJ's figure is written straight into it, so there is no separate mirror to
    create and nothing to copy across. Idempotent."""
    try:
        portal_daily.ensure_schema()
    except Exception as e:  # noqa: BLE001 — never block startup over a migration
        print(f"[portal-daily] schema skipped: {e}", flush=True)


@app.on_event("startup")
def _seed_accounts():
    """One-time migration off env vars: if saj_account is empty, copy the Railway
    SAJ_USER/SAJ_PASS (+ BACKFILL_USERS) in so the first boot after this deploy
    keeps working. After that, accounts live in the DB and are managed at
    /accounts — the env vars become dead weight."""
    try:
        n = accounts.seed_from_env_if_empty()
        if n:
            print(f"[accounts] seeded {n} account(s) from env vars", flush=True)
    except Exception as e:  # noqa: BLE001 — never block startup over seeding
        print(f"[accounts] seed skipped: {e}", flush=True)


@app.on_event("startup")
def _refresh_monitor():
    """Score on boot too: a redeploy mid-sweep would otherwise skip that night's.
    In the background, so it cannot hold up startup."""
    threading.Thread(target=monitor.refresh, daemon=True).start()


@app.on_event("startup")
def _resume_string_history():
    """Carry on a string read-back that a restart interrupted."""
    threading.Thread(target=string_history.resume_if_interrupted, daemon=True).start()


@app.on_event("startup")
def _resume_backfill():
    """A job still marked 'running' means the process was killed mid-copy
    (redeploy/crash) — pick it back up automatically."""
    backfill.resume_if_interrupted()

"""Fetch the 5-min generation feed from SAJ and upsert it into prod `saj_reading`.

Fetch by device serial or by plant UID. This is the write side of the pipeline —
the client app only ever reads `saj_reading` back out.

Timezone rule (must match the existing dataset): the SAJ API returns Malaysia-local
timestamps. We tag them +08:00 on insert so Postgres stores the true UTC instant.
The reader shifts back to Asia/Kuala_Lumpur for display.
"""
from __future__ import annotations

import datetime as dt
import os
import time

import pg
import r2
import portal_daily

# When we last pulled each device from SAJ (in-process; resets on redeploy).
# Powers the per-visit freshness gate so rapid re-opens don't re-hit the portal.
_last_pull: dict[str, float] = {}

# Completed days can use SAJ's compact chart response (~40–50x smaller than
# the raw operating-data response). Set to "raw" for an emergency rollback.
HISTORY_SOURCE = os.environ.get("SAJ_HISTORY_SOURCE", "chart").strip().lower()

# saj_reading columns we populate (raw jsonb left null — charts don't need it)
_COLS = ["device_sn", "ts", "ac_power_w", "pv_power_w", "today_kwh",
         "month_kwh", "year_kwh", "total_kwh", "device_temp"]


def _f(x):
    try:
        if x in (None, "", "--"):
            return None
        return float(x)
    except (TypeError, ValueError):
        return None


def _myt_today() -> dt.date:
    """Today's Malaysia calendar date.

    The SAJ feed is Malaysia-local and day-keyed, so "today" and every day we
    step back from it must be the MYT day — never the host's local/UTC date,
    which on Railway can point at the wrong day for hours around midnight and
    make us pull (and freeze) an incomplete day.
    """
    return (dt.datetime.utcnow() + dt.timedelta(hours=8)).date()


def _upsert_readings(sn: str, rows: list[dict], batch: int = 200) -> int:
    """Upsert raw 5-min rows for one device. Returns rows written."""
    n = len(_COLS)
    tuples = []
    for r in rows:
        ts = r.get("datetime")
        if not ts:
            continue
        ts = f"{ts}+08:00"  # tag Malaysia-local so PG stores the true UTC instant
        tuples.append((sn, ts, _f(r.get("pac")), _f(r.get("PVP")),
                       _f(r.get("todayPVEnergy")), _f(r.get("monthPVEnergy")),
                       _f(r.get("yearPVEnergy")), _f(r.get("totalPVEnergy")),
                       _f(r.get("deviceTemp"))))
    written = 0
    for i in range(0, len(tuples), batch):
        chunk = tuples[i:i + batch]
        ph = ",".join("(" + ",".join(f"${j * n + k + 1}" for k in range(n)) + ")"
                      for j in range(len(chunk)))
        params = [v for t in chunk for v in t]
        sql = (f"insert into saj_reading ({','.join(_COLS)}) values {ph} "
               "on conflict (device_sn,ts) do update set "
               "ac_power_w=excluded.ac_power_w, pv_power_w=excluded.pv_power_w, "
               "today_kwh=excluded.today_kwh, "
               "month_kwh=coalesce(excluded.month_kwh,saj_reading.month_kwh), "
               "year_kwh=coalesce(excluded.year_kwh,saj_reading.year_kwh), "
               "total_kwh=coalesce(excluded.total_kwh,saj_reading.total_kwh), "
               "device_temp=coalesce(excluded.device_temp,saj_reading.device_temp)")
        res = pg.run(sql, params)
        if isinstance(res, dict) and "error" in res:
            raise RuntimeError(f"upsert {sn} failed: {res}")
        written += len(chunk)
    return written


def string_day_stats(rows: list[dict]) -> dict[str, tuple[float, float, int]]:
    """Per PV input: (highest W, average W, samples) over one day's chart rows."""
    seen: dict[str, list[float]] = {}
    for r in rows or []:
        strings = r.get("strings") if isinstance(r, dict) else None
        if isinstance(strings, dict):
            for key, value in strings.items():
                v = _f(value)
                if v is not None:
                    seen.setdefault(str(key), []).append(v)
    return {k: (max(v), sum(v) / len(v), len(v)) for k, v in seen.items() if v}


def save_string_day(device_sn: str, day: str, rows: list[dict]) -> int:
    """Keep each PV input's day in `saj_string_day`. Best-effort: the readings
    matter more, so a failure here is logged and never raised."""
    try:
        stats = string_day_stats(rows)
        return pg.upsert(
            "saj_string_day",
            ["device_sn", "day", "string_key", "peak_w", "mean_w", "samples", "updated_at"],
            [(device_sn, day, key, round(peak, 1), round(mean, 2), n,
              dt.datetime.now(dt.timezone.utc).isoformat())
             for key, (peak, mean, n) in stats.items()],
            "device_sn,day,string_key", ["peak_w", "mean_w", "samples", "updated_at"])
    except Exception as e:  # noqa: BLE001
        print(f"[strings] {device_sn} {day} not saved: {e}", flush=True)
        return 0


def _completed_day_rows(client, device_sn: str, day: str) -> list[dict]:
    """Fetch a completed MYT day compactly, with a raw-data safety fallback."""
    if HISTORY_SOURCE == "raw":
        return client.raw_data_day(device_sn, day)
    try:
        rows = client.generation_chart_day(device_sn, day)
        if rows:
            save_string_day(device_sn, day, rows)
            return rows
        print(f"[history] {device_sn} {day} empty chart; falling back to raw",
              flush=True)
    except Exception as e:  # noqa: BLE001 — raw is the compatibility fallback
        print(f"[history] {device_sn} {day} chart failed: {e}; falling back to raw",
              flush=True)
    return client.raw_data_day(device_sn, day)


def _sync_portal_daily(client, device_sn: str, days: int) -> None:
    """Mirror the portal's own daily kWh for the months this pull touched.

    Still best-effort — the 5-min rows are already written by the time we get
    here, so failing the whole fetch over this would throw away good work. But
    there is no fallback behind it any more: `daily_for_sns` serves the mirror
    alone, so a failure here means those days report NO total until the next
    sync fills them. That is the intended trade — a visible gap, never a quietly
    wrong number — which is why this logs loudly rather than shrugging.
    """
    try:
        portal_daily.sync_device(client, device_sn, days)
    except Exception as e:  # noqa: BLE001
        print(f"[portal-daily] {device_sn} FAILED — daily totals for the last "
              f"{days}d will be missing until the next sync: {e}", flush=True)


def latest(device_sn: str):
    """Newest stored reading for a device — used to confirm a trigger landed."""
    r = pg.run(
        "select ts, ac_power_w, today_kwh, total_kwh from saj_reading "
        "where device_sn=$1 order by ts desc limit 1",
        [device_sn],
    )
    rows = r.get("rows") or []
    return rows[0] if rows else None


# ---- device model / static info (from baseInverterDetail) ------------------
def device_info(device_sn: str) -> dict | None:
    """Stored model info for a device, or None if the device isn't in the catalog."""
    r = pg.run(
        "select device_sn, model, rated_power_kw, phase_name, firmware, image_url, "
        "device_type, plant_uid from saj_device where device_sn=$1",
        [device_sn],
    )
    rows = r.get("rows") or []
    return rows[0] if rows else None


def _upsert_device_info(sn: str, b: dict):
    """Persist the human-readable model fields from a baseInverterDetail payload.

    Mirrors the model image into our R2 bucket and stores OUR URL; if R2 is
    unconfigured or the mirror fails, falls back to the original SAJ-cloud URL.
    """
    saj_pic = b.get("inverterPic")
    image_url = r2.mirror_image(saj_pic) or saj_pic
    pg.run(
        "insert into saj_device (device_sn, model, rated_power_kw, phase_name, "
        "firmware, image_url, updated_at) values ($1,$2,$3,$4,$5,$6, now()) "
        "on conflict (device_sn) do update set model=excluded.model, "
        "rated_power_kw=excluded.rated_power_kw, phase_name=excluded.phase_name, "
        "firmware=excluded.firmware, image_url=excluded.image_url, updated_at=now()",
        [sn, b.get("inverterModel"), _f(b.get("ratedPower")), b.get("phaseName"),
         b.get("displayFw"), image_url],
    )


def ensure_device_info(client, device_sn: str, force: bool = False) -> dict | None:
    """Populate model info if missing (or `force`), then return it.

    One SAJ call per device ever: once `model` is stored, later calls short-circuit.
    """
    row = device_info(device_sn)
    if not force and row and row.get("model"):
        return row
    b = client.inverter_base(device_sn)
    _upsert_device_info(device_sn, b)
    return device_info(device_sn)


def fetch_device(client, device_sn: str, days: int = 1,
                 fresh_seconds: int = 0, force: bool = False) -> dict:
    """Pull `days` of 5-min data (today back) for one device SN into saj_reading.

    `days=1` = today only (morning -> now), the per-visit / nightly trigger.
    Larger values backfill history in one call.

    Freshness gate (per-visit efficiency): when `fresh_seconds` > 0 and `days==1`,
    if we already pulled this device from SAJ within the last `fresh_seconds`,
    skip the portal call and serve what's already in the DB — so rapid re-opens
    of the app don't hammer SAJ (data is only 5-min cadence anyway). `force=True`
    always pulls. The nightly sweep passes `fresh_seconds=0`, so it always does a
    full pull.

    Returns {"rows_written": int, "source": "cache"|"live", "latest": row}.
    """
    if not force and fresh_seconds and days == 1:
        last = _last_pull.get(device_sn)
        if last is not None and (time.time() - last) < fresh_seconds:
            return {"rows_written": 0, "source": "cache", "latest": latest(device_sn)}

    total = 0
    today = _myt_today()
    for i in range(days):
        day = (today - dt.timedelta(days=i)).isoformat()
        rows = (client.raw_data_day(device_sn, day) if i == 0 else
                _completed_day_rows(client, device_sn, day))
        total += _upsert_readings(device_sn, rows)
    _last_pull[device_sn] = time.time()
    _sync_portal_daily(client, device_sn, days)
    # Opportunistically fill model info while we're already talking to SAJ.
    # Best-effort: model is secondary, so never let it fail the data fetch.
    try:
        ensure_device_info(client, device_sn)
    except Exception as e:  # noqa: BLE001
        print(f"[device-info] {device_sn} skip: {e}", flush=True)
    return {"rows_written": total, "source": "live", "latest": latest(device_sn)}


def fetch_plant(client, plant_uid: str, days: int = 1,
                fresh_seconds: int = 0, force: bool = False) -> dict:
    """Resolve the plant's device SNs live from the portal, fetch each.

    Returns {device_sn: <fetch_device result>}. Works without a synced catalog.
    """
    sns = client.plant_device_sns(plant_uid)
    return {
        sn: fetch_device(client, sn, days=days, fresh_seconds=fresh_seconds, force=force)
        for sn in sns
    }


# ---- historical backfill: skip-aware, for the wide (e.g. 31-day) window ----
def _day_is_complete(device_sn: str, day: str) -> bool:
    """True if the copy we hold of this device-day is complete enough to skip.

    Holding rows is not the same as holding the day. The old daylight-cutoff
    trigger dropped every reading outside 06:00-18:00 MYT on write, so a day
    whose stored samples sit entirely inside that window is truncated, not
    finished — treat it as missing so the re-pull repairs it in place.

    Only ever asked about completed days; today is always re-pulled anyway.
    """
    r = pg.run(
        "select min((ts at time zone 'Asia/Kuala_Lumpur')::time) as lo, "
        "       max((ts at time zone 'Asia/Kuala_Lumpur')::time) as hi "
        "from saj_reading where device_sn=$1 "
        "and (ts at time zone 'Asia/Kuala_Lumpur')::date = $2::date",
        [device_sn, day],
    )
    rows = r.get("rows") or []
    if not rows or rows[0]["hi"] is None:
        return False
    lo, hi = str(rows[0]["lo"]), str(rows[0]["hi"])
    return not (lo >= "06:00" and hi < "18:00")


def fetch_device_history(client, device_sn: str, days: int = 31,
                         force: bool = False) -> dict:
    """Backfill up to `days` of history for one device, cheaply.

    A past MYT day is skipped only when the copy we hold of it is COMPLETE, so
    missing history and history truncated by the old daylight cutoff are both
    pulled from SAJ, while genuinely finished days cost nothing. Today (i==0) is
    always re-pulled since it's still accumulating. `force=True` re-pulls every day.

    Unlike `fetch_device`, this is meant for the wide monthly window the app calls
    on demand: the first call backfills the month; later calls only touch today.

    Returns {"rows_written", "days_pulled", "days_skipped", "latest"}.
    """
    total = pulled = skipped = 0
    today = _myt_today()
    for i in range(days):
        day = (today - dt.timedelta(days=i)).isoformat()
        if i != 0 and not force and _day_is_complete(device_sn, day):
            skipped += 1
            continue
        rows = (client.raw_data_day(device_sn, day) if i == 0 else
                _completed_day_rows(client, device_sn, day))
        total += _upsert_readings(device_sn, rows)
        pulled += 1
    _last_pull[device_sn] = time.time()
    # Unconditional, unlike the 5-min rows above: a past day is skipped once we
    # hold its rows, but the portal keeps revising its own daily figure, so the
    # mirror is refreshed across the whole window every time.
    _sync_portal_daily(client, device_sn, days)
    # Opportunistically fill model info while we're already talking to SAJ.
    try:
        ensure_device_info(client, device_sn)
    except Exception as e:  # noqa: BLE001
        print(f"[device-info] {device_sn} skip: {e}", flush=True)
    return {"rows_written": total, "days_pulled": pulled,
            "days_skipped": skipped, "latest": latest(device_sn)}


def fetch_plant_history(client, plant_uid: str, days: int = 31,
                        force: bool = False) -> dict:
    """Skip-aware historical backfill for every device in a plant.

    Returns {device_sn: <fetch_device_history result>}.
    """
    sns = client.plant_device_sns(plant_uid)
    return {
        sn: fetch_device_history(client, sn, days=days, force=force)
        for sn in sns
    }


# ---- read side: chart-ready series straight from prod (no SAJ call) --------
def _myt_since(days: int) -> str:
    """First MYT calendar day to include, for a `days`-window ending today."""
    myt_today = (dt.datetime.utcnow() + dt.timedelta(hours=8)).date()
    return (myt_today - dt.timedelta(days=days - 1)).isoformat()


def plant_sns(plant_uid: str) -> list[str]:
    """Device SNs for a plant from the catalog (fast, no SAJ call)."""
    r = pg.run("select device_sn from saj_device where plant_uid=$1 order by device_sn",
               [plant_uid])
    return [row["device_sn"] for row in r.get("rows", [])]


def series_for_sns(sns: list[str], days: int = 1) -> list[dict]:
    """AC-power curve (5-min), summed across the given devices. [{ts, ac_power_w}]."""
    if not sns:
        return []
    ph = ",".join(f"${i + 2}" for i in range(len(sns)))
    sql = (
        "select r.ts, sum(coalesce(r.ac_power_w,0)) as ac_power_w from saj_reading r "
        f"where r.device_sn in ({ph}) "
        "and (r.ts at time zone 'Asia/Kuala_Lumpur')::date >= $1::date "
        "group by r.ts order by r.ts"
    )
    r = pg.run(sql, [_myt_since(days), *sns])
    return r.get("rows", [])


def period_bounds(period: str, today: dt.date | None = None) -> tuple[dt.date, dt.date]:
    """Inclusive [start, end] MYT window for a named generation period.

    `today` defaults to the current MYT calendar day. "month" is month-to-date
    (1st .. today), the number a solar dashboard shows as "this month".
    """
    today = today or _myt_today()
    if period == "today":
        return today, today
    if period == "yesterday":
        d = today - dt.timedelta(days=1)
        return d, d
    if period == "last2":
        return today - dt.timedelta(days=1), today
    if period == "week":
        return today - dt.timedelta(days=6), today
    if period == "month":
        return today.replace(day=1), today
    raise ValueError(f"unknown period {period!r}")


def daily_for_sns_between(sns: list[str], start: dt.date, end: dt.date) -> list[dict]:
    """Per-day generation (kWh) in an explicit [start, end] MYT window, summed
    across devices. [{day, kwh}]. See `daily_for_sns` for the ONE-source rule.

    Uses `saj_daily_energy` only — never the 5-min feed — so a missing portal
    figure is ABSENT from the result (a visible gap), never a quietly wrong total.
    """
    if not sns:
        return []
    ph = ",".join(f"${i + 3}" for i in range(len(sns)))
    r = pg.run(
        "select day, sum(kwh) as kwh from saj_daily_energy "
        f"where device_sn in ({ph}) and day >= $1::date and day <= $2::date "
        "and kwh is not null group by day order by day",
        [start.isoformat(), end.isoformat(), *sns])
    return r.get("rows", [])


def daily_for_sns(sns: list[str], days: int = 1) -> list[dict]:
    """Per-day generation (kWh), summed across devices. [{day, kwh}].

    ONE source: `saj_daily_energy.kwh`, SAJ's own per-day figure. Our
    total matches the SAJ app because it IS the SAJ app's number.

    Deliberately no fallback to the total derived from the 5-min feed. That
    derived value is only ever as complete as the feed behind it, and when the
    feed was silently truncated it read 2-3% low — plausible enough that nobody
    could tell it was wrong. Substituting it whenever the portal figure is
    missing would reintroduce precisely that failure: a wrong number, served
    silently, indistinguishable from a right one.

    So a device-day with no portal figure is ABSENT from the result. A visible
    gap gets reported and fixed; a quietly wrong total does not. The mirror is
    written on every sync and never pruned, so a gap means it has genuinely not
    been filled for that day yet — fill it with `repair_history.py`.
    """
    if not sns:
        return []
    ph = ",".join(f"${i + 2}" for i in range(len(sns)))
    r = pg.run(
        "select day, sum(kwh) as kwh from saj_daily_energy "
        f"where device_sn in ({ph}) and day >= $1::date and kwh is not null "
        "group by day order by day",
        [_myt_since(days), *sns])
    return r.get("rows", [])

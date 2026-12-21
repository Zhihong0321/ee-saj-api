"""Plant monitoring: system size, sun peak hours, score and status, all stored.

    sun peak hours of a day = kWh that day / system kWp
    score                   = best day of the last 30 days / 3.3
    LOW                     = score below 0.95
    best moment             = highest 5-minute power of those 30 days, shown
                              beside the score; it never changes the status

Two tables hold everything a monitoring app needs, so it never has to touch SAJ
or the invoice tables:

* `saj_plant_size`        kWp per plant (panel qty x panel watt, from the paid
                          invoice) and which invoice it came from.
* `saj_plant_performance` one row per plant: customer, size, best day, score,
                          status, and the day the figures run up to.

Every plant gets a row. One that cannot be scored says why instead of being left
out: NOT_ENOUGH_DATA, NOT_LINKED, NO_SYSTEM_SIZE.

A size that can no longer be read from the invoices keeps its last saved value
(`updated_at` says how old it is), and a failed refresh leaves the previous rows.
"""
from __future__ import annotations

import datetime as dt
import threading
from collections import defaultdict

import pg

STANDARD_SUNPEAK = 3.3
LOW_BELOW = 0.95
MIN_DAYS = 14           # a plant needs MORE than this many days with generation
WINDOW_DAYS = 30
PROBLEM_DAYS = 3
FULLY_PAID = 0.99
# No Malaysian site gets this much sun; the recorded size must be too small.
IMPLAUSIBLE_SUNPEAK = 7.0

MOMENT_BATCH = 10       # plants per query: the web service shares one connection

STATUSES = ("PROBLEM", "LOW", "OK", "NO_SYSTEM_SIZE", "NOT_LINKED", "NOT_ENOUGH_DATA")

_SIZE_COLS = ["plant_uid", "customer_id", "kwp", "panel_qty", "panel_watt",
              "invoice_id", "reason", "updated_at"]
_PERF_COLS = ["plant_uid", "plant_name", "customer_id", "customer_name", "kwp",
              "status", "score", "best_day", "best_day_kwh", "best_sunpeak",
              "days_with_data", "last_generation_day", "as_of", "note", "updated_at"]
_MOMENT_COLS = ["plant_uid", "best_moment", "best_moment_kw", "best_moment_pct",
                "inverter_kw", "reached_inverter_rating"]
_refresh_lock = threading.Lock()
last_refresh: dict | None = None     # outcome of the latest run, for the report


def _rows(sql: str, params=None) -> list[dict]:
    r = pg.run(sql, params)
    if not isinstance(r, dict) or "error" in r:
        raise RuntimeError(f"monitor db: {r}")
    return r.get("rows") or []


def _num(value) -> float:
    """A usable number, or 0. Invoice fields hold nulls, text and NaN."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.0
    return n if 0 < n < float("inf") else 0.0


def _day(value) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _myt_today() -> dt.date:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=8)).date()


def ensure_schema() -> None:
    _rows("""create table if not exists saj_plant_size (
               plant_uid text primary key, customer_id text, kwp numeric,
               panel_qty integer, panel_watt integer, invoice_id text,
               reason text, updated_at timestamptz)""")
    _rows("""create table if not exists saj_plant_performance (
               plant_uid text primary key, plant_name text, customer_id text,
               customer_name text, kwp numeric, status text, score numeric,
               best_day date, best_day_kwh numeric, best_sunpeak numeric,
               days_with_data integer, last_generation_day date, as_of date,
               note text, updated_at timestamptz)""")
    _rows("""alter table saj_plant_performance
               add column if not exists best_moment timestamptz,
               add column if not exists best_moment_kw numeric,
               add column if not exists best_moment_pct numeric,
               add column if not exists inverter_kw numeric,
               add column if not exists reached_inverter_rating boolean""")


# ---- system size ----------------------------------------------------------
def pick_size(invoices: list[dict], plant_count: int) -> dict:
    """The size behind one customer's paid invoices, or the reason there is none."""
    sized = []
    for i in invoices:
        qty = _num(i.get("invoice_qty")) or _num(i.get("package_qty"))
        # Products above 1000 W are inverters, not panels.
        watt = next((w for w in (_num(i.get("invoice_watt")), _num(i.get("package_watt")))
                     if 0 < w < 1000), 0)
        if qty and watt:
            total = _num(i.get("total_amount"))
            sized.append({"kwp": round(qty * watt / 1000, 3), "panel_qty": int(qty),
                          "panel_watt": int(watt), "invoice_id": str(i.get("invoice_id")),
                          "full": bool(total) and _num(i.get("paid_amount")) >= total * FULLY_PAID})
    if not sized:
        return {"reason": "no paid invoice with panel details"}
    if len(sized) > 1:  # a deposit on an abandoned quote loses to the paid one
        sized = [s for s in sized if s["full"]] or sized
    if len(sized) > 1:
        return {"reason": "customer has several paid invoices"}
    if plant_count > 1:
        return {"reason": "customer has several plants on one invoice"}
    return {k: v for k, v in sized[0].items() if k != "full"}


def refresh_sizes(now: str) -> int:
    """Copy sizes out of the invoices into `saj_plant_size`. -> rows written."""
    plants = _rows("select plant_uid, customer_id from saj_plant where customer_id is not null")
    invoices = _rows(
        "select i.linked_customer as customer_id, i.id as invoice_id, "
        "i.panel_qty as invoice_qty, i.panel_rating as invoice_watt, "
        "pk.panel_qty as package_qty, pr.solar_output_rating as package_watt, "
        "i.paid_amount, i.total_amount "
        "from invoice i left join package pk on pk.bubble_id = i.linked_package "
        "left join product pr on pr.bubble_id = pk.panel "
        "where i.linked_customer in (select customer_id from saj_plant) "
        "and coalesce(i.is_deleted, false) = false "
        "and coalesce(i.status, '') <> 'deleted' "
        "and lower(left(coalesce(i.type, ''), 7)) <> 'deleted' and i.paid_amount > 0")
    saved = {str(r["plant_uid"]): r for r in _rows("select * from saj_plant_size")}

    by_customer: dict[str, list[dict]] = defaultdict(list)
    for i in invoices:
        by_customer[str(i["customer_id"])].append(i)
    plant_count: dict[str, int] = defaultdict(int)
    for p in plants:
        plant_count[str(p["customer_id"])] += 1

    out = []
    for p in plants:
        uid, cid = str(p["plant_uid"]), str(p["customer_id"])
        size = pick_size(by_customer.get(cid, []), plant_count[cid])
        old = saved.get(uid)
        if (not size.get("kwp") and not by_customer.get(cid) and old
                and old.get("kwp") is not None and str(old.get("customer_id")) == cid):
            continue  # the invoice is gone; the panels are not
        out.append((uid, cid, size.get("kwp"), size.get("panel_qty"),
                    size.get("panel_watt"), size.get("invoice_id"),
                    size.get("reason"), now))
    return pg.upsert("saj_plant_size", _SIZE_COLS, out, "plant_uid", _SIZE_COLS[1:])


# ---- score ----------------------------------------------------------------
def fleet_as_of(days: dict[dt.date, int], today: dt.date) -> dt.date | None:
    """The last finished day the fleet as a whole reported.

    Counting "no data" back from here, not from yesterday, means a SAJ outage or
    a missed sync does not turn every plant into a PROBLEM.
    """
    done = {d: n for d, n in days.items() if d < today}
    usual = max(done.values(), default=0)
    return max((d for d, n in done.items() if n and n >= usual / 2), default=None)


def score_plant(plant: dict, size: dict, days_with_data: int,
                daily: dict[dt.date, float], as_of: dt.date) -> dict:
    """Status and figures for one plant. `daily` is day -> kWh, recent days only."""
    window = {d: k for d, k in daily.items()
              if as_of - dt.timedelta(days=WINDOW_DAYS) < d <= as_of and k > 0}
    best = max(window, key=lambda d: window[d], default=None)
    kwp = _num(size.get("kwp"))
    sunpeak = window[best] / kwp if best and kwp else None
    score = sunpeak / STANDARD_SUNPEAK if sunpeak is not None else None
    recent = [as_of - dt.timedelta(days=i) for i in range(PROBLEM_DAYS)]

    note = None
    if days_with_data <= MIN_DAYS:
        status, note = "NOT_ENOUGH_DATA", f"{days_with_data} days with generation"
    elif not any(d in window for d in recent):
        status, note = "PROBLEM", f"no data or 0 kWh for {PROBLEM_DAYS} days or more"
    elif not plant.get("customer_id"):
        status = "NOT_LINKED"
    elif score is None:
        status, note = "NO_SYSTEM_SIZE", size.get("reason")
    else:
        status = "LOW" if score < LOW_BELOW else "OK"
        if sunpeak > IMPLAUSIBLE_SUNPEAK:
            note = "unconfirmed: output is too high for this system size, check the invoice"
    return {
        "status": status, "note": note, "kwp": kwp or None,
        "score": None if score is None else round(score, 4),
        "best_sunpeak": None if sunpeak is None else round(sunpeak, 3),
        "best_day": best.isoformat() if best else None,
        "best_day_kwh": round(window[best], 2) if best else None,
        "days_with_data": days_with_data, "as_of": as_of.isoformat(),
    }


def compute(now: str, today: dt.date | None = None) -> list[tuple]:
    """One performance row per plant, from stored tables only."""
    today = today or _myt_today()
    plants = _rows("select p.plant_uid, p.plant_name, p.customer_id, c.name as customer_name "
                   "from saj_plant p left join customer c on c.customer_id = p.customer_id")
    sizes = {str(r["plant_uid"]): r for r in _rows("select * from saj_plant_size")}
    totals = {str(r["plant_uid"]): r for r in _rows(
        "select d.plant_uid, count(distinct e.day) as days, max(e.day)::text as last_day "
        "from saj_daily_energy e join saj_device d on d.device_sn = e.device_sn "
        "where e.kwh > 0 and e.day < $1::date and d.plant_uid is not null group by 1",
        [today.isoformat()])}
    # Twice the window, so a long sync outage still leaves a full window to score.
    since = today - dt.timedelta(days=WINDOW_DAYS * 2)
    daily: dict[str, dict[dt.date, float]] = defaultdict(dict)
    fleet: dict[dt.date, int] = defaultdict(int)
    for r in _rows("select d.plant_uid, e.day::text as day, sum(e.kwh) as kwh "
                   "from saj_daily_energy e join saj_device d on d.device_sn = e.device_sn "
                   "where e.kwh > 0 and e.day >= $1::date and d.plant_uid is not null "
                   "group by 1, 2", [since.isoformat()]):
        day, kwh = _day(r["day"]), _num(r["kwh"])
        if day and kwh:
            daily[str(r["plant_uid"])][day] = kwh
            fleet[day] += 1
    as_of = fleet_as_of(fleet, today) or today - dt.timedelta(days=1)

    out = []
    for p in plants:
        uid = str(p["plant_uid"])
        size = sizes.get(uid) or {}
        if str(size.get("customer_id")) != str(p.get("customer_id")):
            size = {}  # relinked: the old customer's system is not this one's
        total = totals.get(uid) or {}
        s = score_plant(p, size, int(total.get("days") or 0), daily.get(uid, {}), as_of)
        row = {**s, "plant_uid": uid, "plant_name": p.get("plant_name"),
               "customer_id": p.get("customer_id"), "customer_name": p.get("customer_name"),
               "last_generation_day": total.get("last_day"), "updated_at": now}
        out.append(tuple(row[c] for c in _PERF_COLS))
    return out


# ---- best moment ----------------------------------------------------------
def moment_row(uid: str, kwp, moment: dict, inverter_kw) -> tuple:
    """One plant's best moment, as a share of its panels and against its inverter.

    Reaching the inverter's rating explains a low share of system size: the panels
    could give more but the inverter could not. SAJ units run to about 110%.
    """
    kw, kwp, inverter_kw = round(_num(moment.get("w")) / 1000, 2), _num(kwp), _num(inverter_kw)
    return (uid, moment.get("at") if kw else None, kw or None,
            round(kw / kwp * 100, 1) if kw and kwp else None, inverter_kw or None,
            kw >= inverter_kw if kw and inverter_kw else None)


def refresh_moments(rows: list[tuple]) -> int:
    """Save each scored plant's best moment. -> rows written.

    Inverters in one plant do not report on the same second, so readings are put
    in 5-minute slots and added up per slot before taking the highest.
    """
    if not rows:
        return 0
    plants = [dict(zip(_PERF_COLS, r)) for r in rows]
    as_of = _day(plants[0]["as_of"]) or _myt_today()
    start = f"{as_of - dt.timedelta(days=WINDOW_DAYS - 1)}T00:00:00+08:00"
    end = f"{as_of + dt.timedelta(days=1)}T00:00:00+08:00"
    # A total that misses one inverter's rating would be too small: leave it out.
    inverter = {str(r["plant_uid"]): r["kw"] for r in _rows(
        "select plant_uid, case when count(*) = count(nullif(rated_power_kw, 0)) "
        "then sum(rated_power_kw) end as kw "
        "from saj_device where plant_uid is not null group by 1")}
    written = 0
    for i in range(0, len(plants), MOMENT_BATCH):
        batch = plants[i:i + MOMENT_BATCH]
        moments = {str(r["plant_uid"]): r for r in _rows(
            "with slot as (select d.plant_uid, r.device_sn, "
            "  floor(extract(epoch from r.ts) / 300) * 300 as s, avg(r.ac_power_w) as w "
            "  from saj_device d join saj_reading r on r.device_sn = d.device_sn "
            "  where d.plant_uid = any($1::text[]) and r.ts >= $2::timestamptz "
            "  and r.ts < $3::timestamptz and r.ac_power_w > 0 group by 1, 2, 3), "
            "total as (select plant_uid, s, sum(w) as w from slot group by 1, 2) "
            "select distinct on (plant_uid) plant_uid, to_timestamp(s)::text as at, w "
            "from total order by plant_uid, w desc, s",
            [[p["plant_uid"] for p in batch], start, end])}
        written += pg.upsert(
            "saj_plant_performance", _MOMENT_COLS,
            [moment_row(p["plant_uid"], p["kwp"], moments.get(p["plant_uid"]) or {},
                        inverter.get(p["plant_uid"])) for p in batch],
            "plant_uid", _MOMENT_COLS[1:])
    return written


def refresh() -> dict:
    """Update sizes, then scores, then best moments. Never raises; a failed part is reported."""
    global last_refresh
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    result = {"ok": True, "at": now, "sizes_written": 0, "plants_scored": 0,
              "moments_written": 0, "errors": []}
    rows: list[tuple] = []
    with _refresh_lock:
        try:
            ensure_schema()
            result["sizes_written"] = refresh_sizes(now)
        except Exception as e:  # noqa: BLE001 — score with the sizes already saved
            result["errors"].append(f"sizes: {type(e).__name__}: {e}"[:300])
        try:
            rows = compute(now)
            result["plants_scored"] = pg.upsert(
                "saj_plant_performance", _PERF_COLS, rows, "plant_uid", _PERF_COLS[1:])
        except Exception as e:  # noqa: BLE001 — the previous rows stay in place
            result["errors"].append(f"scores: {type(e).__name__}: {e}"[:300])
        try:
            result["moments_written"] = refresh_moments(rows)
        except Exception as e:  # noqa: BLE001 — the score stands without it
            result["errors"].append(f"best moment: {type(e).__name__}: {e}"[:300])
    result["ok"] = not result["errors"]
    last_refresh = result
    print(f"[monitor] {result}", flush=True)
    return result


def report(status: str | None = None) -> dict:
    """Saved results, worst first, with a count for every status."""
    rows = _rows("select f.plant_uid, f.plant_name, f.customer_id, f.customer_name, "
                 "f.kwp::float8 as kwp, s.panel_qty, s.panel_watt, s.invoice_id, "
                 "f.status, f.score::float8 as score, "
                 "f.best_sunpeak::float8 as best_sunpeak, f.best_day::text as best_day, "
                 "f.best_day_kwh::float8 as best_day_kwh, "
                 "to_char(f.best_moment at time zone 'Asia/Kuala_Lumpur', "
                 "'YYYY-MM-DD HH24:MI') as best_moment_myt, "
                 "f.best_moment_kw::float8 as best_moment_kw, "
                 "f.best_moment_pct::float8 as best_moment_pct, "
                 "f.inverter_kw::float8 as inverter_kw, f.reached_inverter_rating, "
                 "f.days_with_data, "
                 "f.last_generation_day::text as last_generation_day, "
                 "f.as_of::text as as_of, f.note, f.updated_at::text as updated_at "
                 "from saj_plant_performance f left join saj_plant_size s "
                 "on s.plant_uid = f.plant_uid and s.customer_id = f.customer_id")
    counts = {s: 0 for s in STATUSES}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    if status:
        rows = [r for r in rows if r["status"] == status.strip().upper()]
    rank = {s: i for i, s in enumerate(STATUSES)}
    rows.sort(key=lambda r: (rank.get(r["status"], 99), r["score"] or 0, r["plant_uid"]))
    return {"rule": {"standard_sunpeak": STANDARD_SUNPEAK, "low_below": LOW_BELOW,
                     "min_days_with_data": MIN_DAYS + 1, "window_days": WINDOW_DAYS,
                     "problem_after_days": PROBLEM_DAYS},
            "last_refresh": last_refresh,
            "counts": counts, "count": len(rows), "plants": rows}


# ---- daily report ---------------------------------------------------------
GROUPS = (("30_plus", "30 days of data or more", 30), ("7_to_29", "7 to 29 days of data", 7))
BANDS = (("full", "Reached full rating (100% or more)", 100),
         ("90", "Reached 90 to 99%", 90),
         ("80", "Reached 80 to 89%", 80),
         ("70", "Reached 70 to 79%", 70),
         ("below_70", "Below 70%", 0))
NOT_RECORDED = ("not_recorded", "Inverter rating not recorded")
NO_READINGS = ("no_readings", "No readings in the last 30 days")
SCORE_LABELS = (
    ("OK", "Good: best day reached 95% of the standard or more"),
    ("LOW", "Low: best day was below 95% of the standard"),
    ("PROBLEM", f"Problem: no data or 0 kWh for the last {PROBLEM_DAYS} days"),
    ("NO_SYSTEM_SIZE", "Not calculated: system size (kWp) not known"),
    ("NOT_LINKED", "Not calculated: plant not linked to a customer, so no system size"),
    ("NOT_ENOUGH_DATA", f"Not calculated: {MIN_DAYS} days of data or fewer"),
)


NEW_LABELS = (("some", "1 to 6 days of data"), ("none", "No generation data yet"))


def rating_band(plant: dict) -> tuple[str, float | None]:
    """Which band a plant's best moment falls in. -> (band, % of inverter rating)"""
    rated, best = _num(plant.get("inverter_kw")), _num(plant.get("best_moment_kw"))
    if not rated:
        return NOT_RECORDED[0], None
    if not best:
        return NO_READINGS[0], None
    pct = best / rated * 100
    return next(key for key, _, floor in BANDS if pct >= floor), round(pct, 1)


def daily_report() -> dict:
    """Plants grouped by days of data, then by best-day score and by how near the
    inverter's rating their best moment got.

    Runs up to the last day the fleet reported, never today: today is unfinished.
    """
    plants = report()["plants"]
    groups = {key: {"key": key, "label": label, "plants": 0, "customers": set(),
                    "scores": {k: 0 for k, _ in SCORE_LABELS},
                    "bands": {k: 0 for k, *_ in (*BANDS, NOT_RECORDED, NO_READINGS)}}
              for key, label, _ in GROUPS}
    new = {"key": "under_7", "label": "Fewer than 7 days of data", "plants": 0,
           "customers": set(), "new": {k: 0 for k, _ in NEW_LABELS}}
    out = []
    for p in plants:
        have = p.get("days_with_data") or 0
        key = next((k for k, _, floor in GROUPS if have >= floor), None)
        if key is None:
            stage = "some" if have else "none"
            new["plants"] += 1
            new["new"][stage] += 1
            if p.get("customer_id"):
                new["customers"].add(p["customer_id"])
            out.append({**p, "group": "under_7", "new": stage, "inverter_pct": None})
            continue
        band, pct = rating_band(p)
        g = groups[key]
        g["plants"] += 1
        g["bands"][band] += 1
        g["scores"][p.get("status")] = g["scores"].get(p.get("status"), 0) + 1
        if p.get("customer_id"):
            g["customers"].add(p["customer_id"])
        out.append({**p, "group": key, "band": band, "inverter_pct": pct})
    out.sort(key=lambda p: (p["inverter_pct"] is None, p["inverter_pct"] or 0))
    end = max((d for d in (_day(p.get("as_of")) for p in plants) if d), default=None)
    return {
        "period_start": str(end - dt.timedelta(days=WINDOW_DAYS - 1)) if end else None,
        "period_end": str(end) if end else None,
        "groups": [{**g, "customers": len(g["customers"])} for g in groups.values()],
        "bands": [{"key": k, "label": label} for k, label, *_ in
                  (*BANDS, NOT_RECORDED, NO_READINGS)],
        "scores": [{"key": k, "label": label} for k, label in SCORE_LABELS],
        "new": [{"key": k, "label": label} for k, label in NEW_LABELS],
        "new_plants": {**new, "customers": len(new["customers"])},
        "under_7_days": new["plants"],
        "plants": out,
    }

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
import re
import threading
from collections import defaultdict

import health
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
               add column if not exists reached_inverter_rating boolean,
               add column if not exists health_status text,
               add column if not exists health_change_pct numeric,
               add column if not exists health_since date,
               add column if not exists health_note text,
               add column if not exists health_trend text,
               add column if not exists health_compared_with text,
               add column if not exists health_limit_pct integer,
               add column if not exists inverters integer,
               add column if not exists inverters_flagged integer""")
    _rows("""create table if not exists saj_device_health (
               device_sn text primary key, plant_uid text, status text,
               change_pct numeric, since date, zero_days integer, normal_kwh numeric,
               base_days integer, last_generation_day date, trend text, as_of date,
               updated_at timestamptz)""")
    _rows("""create table if not exists saj_string_day (
               device_sn text not null, day date not null, string_key text not null,
               peak_w numeric, mean_w numeric, samples integer, updated_at timestamptz,
               primary key (device_sn, day, string_key))""")
    _rows("""alter table saj_device_health
               add column if not exists string_note text,
               add column if not exists string_days integer,
               add column if not exists compared_with text,
               add column if not exists limit_pct integer,
               add column if not exists expected text""")
    _rows("""create table if not exists saj_plant_location (
               plant_uid text primary key, customer_id text, postcode text,
               source text, note text, updated_at timestamptz)""")
    _rows("""create table if not exists saj_fleet_day (
               day date primary key, weather numeric, updated_at timestamptz)""")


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


# ---- health: against the fleet and its own past ---------------------------
HEALTH_HISTORY_DAYS = health.CONFIRM_DAYS + health.BASE_DAYS
_HEALTH_COLS = ["device_sn", "plant_uid", "status", "change_pct", "since", "zero_days",
                "normal_kwh", "base_days", "last_generation_day", "trend", "as_of",
                "updated_at", "string_note", "string_days", "compared_with", "limit_pct",
                "expected"]
_PLANT_HEALTH_COLS = ["plant_uid", "health_status", "health_change_pct", "health_since",
                      "health_note", "health_trend", "inverters", "inverters_flagged",
                      "health_compared_with", "health_limit_pct"]


def _short(day: dt.date) -> str:
    return f"{day.day} {day:%b}"


def string_name(key) -> str:
    """SAJ calls a PV input "Pow2"; people call it PV2."""
    key = str(key)
    return "PV" + key[3:] if key.startswith("Pow") and key[3:].isdigit() else key


def string_note(found: dict | None) -> str | None:
    """What the string data shows, in one sentence. None when nothing stands out."""
    if not found:
        return None
    since = found.get("since")
    return (f"String data: input {string_name(found.get('string'))} fell from about "
            f"{found.get('usual_pct')}% of this inverter's power to {found.get('now_pct')}%"
            + (f" on {_short(since)}" if since else "")
            + f", while the other {'input' if found.get('strings') == 2 else 'inputs'} "
              "carried on. That points to this string: its panels, cable, connector or fuse.")


def dropped_string_note(seen: dict | None, since: dt.date | None) -> str | None:
    """For a dropped inverter where no single string moved: what the strings show."""
    if not seen:
        return None
    first = seen.get("first")
    if seen.get("silent") and (since is None or (first and since <= first)):
        names = " and ".join(string_name(k) for k in seen["silent"])
        return (f"String data: input {names} gave no power on any day we hold"
                + (f" (from {_short(first)})" if first else "")
                + ". The drop began before that, so if that input is meant to be "
                  "connected, its string is the cause.")
    if not seen.get("silent"):
        return (f"String data: all {seen.get('inputs')} inputs fell together, so it is not "
                "one failed string. Look at shading, dirt, an output limit set on the "
                "inverter, or local weather.")
    return None


def load_strings(as_of: dt.date) -> dict[str, dict[str, dict[dt.date, float]]]:
    """sn -> input -> day -> average W, for the history the health check uses."""
    out: dict[str, dict[str, dict[dt.date, float]]] = {}
    for r in _rows("select device_sn, string_key, day::text as day, mean_w from saj_string_day "
                   "where day >= $1::date and day <= $2::date",
                   [str(as_of - dt.timedelta(days=HEALTH_HISTORY_DAYS)), str(as_of)]):
        day = _day(r["day"])
        if day:
            out.setdefault(str(r["device_sn"]), {}).setdefault(
                str(r["string_key"]), {})[day] = _num(r["mean_w"])
    return out


def health_note(r: dict, as_of: dt.date, total: int = 1, flagged: int = 1) -> str:
    """One plain sentence: what was seen, and what usually causes it."""
    status, since, change = r.get("status"), r.get("since"), r.get("change_pct")
    if status == "STRING_DOWN":
        text = (r.get("string_note") or "String data: one input fell behind the others.")
        text = text.replace("String data: input", "Input", 1)
        if total > 1:
            text = f"{flagged} of {total} inverters affected. Worst one: {text[0].lower()}{text[1:]}"
        return text
    drop = f"{abs(change):.0f}%" if change is not None else "well"
    when = f" since {_short(since)}" if since else ""
    near = str(r.get("compared_with") or "").find(" plants in ") > 0
    others = "nearby plants" if near else "the rest of the fleet"
    if status == "STOPPED":
        days = f" ({(as_of - since).days + 1} days)" if since else ""
        text = (f"No output{when}{days}. The inverter is off or faulty, or it lost its "
                "internet connection.")
    elif status == "DROPPED":
        text = (f"Running {drop} below its own normal{when}, while {others} "
                "did not drop. Typical of a failed string, a fault or new shading.")
    elif status == "POSSIBLE_DROP":
        text = (f"Running {drop} below its own normal over the last {health.RECENT_DAYS} "
                "days. Not confirmed yet: local weather can do this for a few days.")
    elif status == "INTERMITTENT":
        text = (f"No output on {r.get('zero_days')} of the last {health.RECENT_DAYS} days, "
                "normal on the others. Typical of an inverter that trips or an unstable "
                "connection.")
    elif status == "HEALTHY":
        text = "No sign of a fault" + (
            f": {change:+.0f}% against its own normal, inside the {r.get('limit_pct') or round(health.DROP * 100)}% limit."
            if change is not None else ".")
    elif status == "NO_HISTORY":
        text = (f"Fewer than {health.MIN_BASE_DAYS} days of history, so its normal level "
                "is not known yet.")
    else:
        text = f"No generation recorded in the last {HEALTH_HISTORY_DAYS} days."
    if total > 1 and status in health.FLAGGED:
        text = f"{flagged} of {total} inverters affected. Worst one: {text[0].lower()}{text[1:]}"
    if r.get("string_note"):
        text += " " + r["string_note"]
    return text


_POSTCODE = re.compile(r"(?<!\d)(\d{5})(?!\d)")


def find_postcodes(text) -> list[str]:
    """Malaysian postcodes in a piece of text, last one first: in an address the
    postcode comes after the house number."""
    return [m for m in reversed(_POSTCODE.findall(str(text or ""))) if "01000" <= m <= "98859"]


def refresh_locations(now: str) -> int:
    """Copy each plant's postcode out of the customer records. -> rows written.

    A plant whose records no longer show one keeps its saved postcode.
    """
    plants = _rows("select p.plant_uid, p.customer_id, c.postcode, c.address "
                   "from saj_plant p join customer c on c.customer_id = p.customer_id")
    forms: dict[str, list[dict]] = defaultdict(list)
    for f in _rows("select linked_customer, postcode::text as postcode, installation_address, "
                   "installation_address_1, installation_address_2 from seda_registration "
                   "where linked_customer in (select customer_id from saj_plant)"):
        forms[str(f["linked_customer"])].append(f)
    out = []
    for p in plants:
        found = [("customer postcode", c) for c in find_postcodes(p.get("postcode"))]
        found += [("customer address", c) for c in find_postcodes(p.get("address"))[:1]]
        for f in forms.get(str(p["customer_id"]), []):
            for key in ("postcode", "installation_address", "installation_address_1",
                        "installation_address_2"):
                found += [("SEDA form", c) for c in find_postcodes(f.get(key))[:1]]
        if found:
            source, postcode = found[0]
            others = sorted({c for _, c in found} - {postcode})
            out.append((str(p["plant_uid"]), str(p["customer_id"]), postcode, source,
                        "unconfirmed: records also show " + ", ".join(others) if others else None,
                        now))
    cols = ["plant_uid", "customer_id", "postcode", "source", "note", "updated_at"]
    return pg.upsert("saj_plant_location", cols, out, "plant_uid", cols[1:])


def refresh_health(now: str, as_of: dt.date) -> int:
    """Judge every inverter, save it, and roll the worst one up to its plant."""
    start = as_of - dt.timedelta(days=HEALTH_HISTORY_DAYS)
    devices = _rows("select device_sn, plant_uid from saj_device")
    daily: dict[str, dict[dt.date, float]] = {str(d["device_sn"]): {} for d in devices}
    for r in _rows("select device_sn, day::text as day, kwh from saj_daily_energy "
                   "where day >= $1::date and day <= $2::date", [str(start), str(as_of)]):
        day = _day(r["day"])
        if day:
            daily.setdefault(str(r["device_sn"]), {})[day] = _num(r["kwh"])
    postcodes: dict[str, str] = {}
    try:  # without locations every inverter is judged against the whole fleet
        refresh_locations(now)
    except Exception as e:  # noqa: BLE001 — the saved postcodes still apply
        print(f"[monitor] locations not refreshed: {e}", flush=True)
    try:
        postcodes = {str(r["plant_uid"]): r["postcode"] for r in _rows(
            "select l.plant_uid, l.postcode from saj_plant_location l "
            "join saj_plant p on p.plant_uid = l.plant_uid "
            "and p.customer_id = l.customer_id where l.postcode is not null")}
    except Exception as e:  # noqa: BLE001
        print(f"[monitor] locations not read: {e}", flush=True)
    place = {str(d["device_sn"]): (str(d["plant_uid"]), postcodes.get(str(d["plant_uid"])))
             for d in devices if d.get("plant_uid")}
    weather, results = health.analyse(daily, as_of, place)
    try:  # string data sharpens the picture; the inverter results stand without it
        strings = load_strings(as_of)
    except Exception as e:  # noqa: BLE001
        strings = {}
        print(f"[monitor] string data not read: {e}", flush=True)
    for sn, r in results.items():
        mine = strings.get(sn) or {}
        r["string_days"] = len({d for by_day in mine.values() for d in by_day})
        r["string_note"] = None
        if r["status"] != "STOPPED":       # a stopped inverter has no shares to compare
            r["string_note"] = string_note(health.analyse_strings(mine, as_of))
            if not r["string_note"] and r["status"] == "DROPPED":
                r["string_note"] = dropped_string_note(
                    health.string_overview(mine, as_of), r["since"])
            if r["string_note"] and r["status"] in ("HEALTHY", "NO_HISTORY", "INTERMITTENT",
                                                    "POSSIBLE_DROP"):
                r["status"] = "STRING_DOWN"

    def text(day):
        return str(day) if day else None

    pg.upsert("saj_fleet_day", ["day", "weather", "updated_at"],
              [(str(d), round(w, 4), now) for d, w in weather.items()],
              "day", ["weather", "updated_at"])
    plant_of = {str(d["device_sn"]): d.get("plant_uid") for d in devices}
    pg.upsert("saj_device_health", _HEALTH_COLS,
              [(sn, plant_of.get(sn), r["status"], r["change_pct"], text(r["since"]),
                r["zero_days"], r["normal_kwh"], r["base_days"],
                text(r["last_generation_day"]), r["trend"], str(as_of), now,
                r["string_note"], r["string_days"], r.get("compared_with"),
                r.get("limit_pct"), r.get("expected"))
               for sn, r in results.items()], "device_sn", _HEALTH_COLS[1:])

    by_plant: dict[str, list[dict]] = defaultdict(list)
    for sn, r in results.items():
        if plant_of.get(sn):
            by_plant[str(plant_of[sn])].append(r)
    rank = {s: i for i, s in enumerate(health.STATUSES)}
    rows = []
    for uid, found in by_plant.items():
        worst = min(found, key=lambda r: (rank[r["status"]], r["change_pct"] or 0))
        flagged = sum(1 for r in found if r["status"] in health.FLAGGED)
        rows.append((uid, worst["status"], worst["change_pct"], text(worst["since"]),
                     health_note(worst, as_of, len(found), flagged), worst["trend"],
                     len(found), flagged, worst.get("compared_with"),
                     worst.get("limit_pct")))
    pg.upsert("saj_plant_performance", _PLANT_HEALTH_COLS, rows, "plant_uid",
              _PLANT_HEALTH_COLS[1:])
    return len(results)


def collect_strings(client, saj_lock=None, limit: int = 15, days: int = 30,
                    pause: float = 1.0, sleep=None) -> dict:
    """Fetch past string data for inverters the health check flagged.

    The nightly sync only brings the last two days of string data. For an inverter
    already flagged as dropped, that is too little to say which string changed, so
    this reads its earlier days from SAJ (one small request per day). At most
    `limit` inverters a night, to stay gentle on the portal. Never raises.
    """
    import contextlib
    import time as _time
    import fetcher
    sleep = sleep or _time.sleep
    lock = saj_lock if saj_lock is not None else contextlib.nullcontext()
    out = {"ok": True, "inverters": 0, "days_fetched": 0, "error": None}
    try:
        ensure_schema()
        wanted = _rows(
            "select device_sn from saj_device_health "
            "where status in ('DROPPED', 'POSSIBLE_DROP', 'STRING_DOWN') "
            "and coalesce(string_days, 0) < $1 order by status, change_pct limit $2",
            [days // 2, limit])
        today = _myt_today()
        for w in wanted:
            sn = str(w["device_sn"])
            have = {str(r["day"]) for r in _rows(
                "select distinct day::text as day from saj_string_day where device_sn = $1",
                [sn])}
            out["inverters"] += 1
            for i in range(1, days + 1):
                day = str(today - dt.timedelta(days=i))
                if day in have:
                    continue
                try:
                    with lock:
                        rows = client.generation_chart_day(sn, day)
                    out["days_fetched"] += 1 if fetcher.save_string_day(sn, day, rows) else 0
                except Exception as e:  # noqa: BLE001 — one bad day, not the run
                    out["error"] = f"{sn} {day}: {type(e).__name__}: {e}"[:200]
                sleep(pause)
    except Exception as e:  # noqa: BLE001
        out.update(ok=False, error=f"{type(e).__name__}: {e}"[:300])
    print(f"[monitor] strings: {out}", flush=True)
    return out


def refresh() -> dict:
    """Update sizes, then scores, then best moments. Never raises; a failed part is reported."""
    global last_refresh
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    result = {"ok": True, "at": now, "sizes_written": 0, "plants_scored": 0,
              "moments_written": 0, "inverters_checked": 0, "errors": []}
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
        try:
            as_of = _day(dict(zip(_PERF_COLS, rows[0])).get("as_of")) if rows else None
            result["inverters_checked"] = refresh_health(
                now, as_of or _myt_today() - dt.timedelta(days=1))
        except Exception as e:  # noqa: BLE001 — the other results stand without it
            result["errors"].append(f"health: {type(e).__name__}: {e}"[:300])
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
                 "f.health_status, f.health_change_pct::float8 as health_change_pct, "
                 "f.health_since::text as health_since, f.health_note, f.health_trend, "
                 "f.health_compared_with, f.health_limit_pct, "
                 "f.inverters, f.inverters_flagged, f.days_with_data, "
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


# ---- one plant in detail --------------------------------------------------
def plant_detail(plant_uid: str) -> dict:
    """Everything stored about one plant for the report window. No SAJ call.

    The parts are read separately: one that fails is named in `missing` and the
    rest are still returned.
    """
    out = {"plant_uid": plant_uid, "period_start": None, "period_end": None,
           "daily": [], "inverters": [], "missing": []}
    end = _myt_today() - dt.timedelta(days=1)
    try:
        for r in _rows("select as_of::text as as_of from saj_plant_performance "
                       "where plant_uid = $1", [plant_uid]):
            end = _day(r["as_of"]) or end
    except Exception:  # noqa: BLE001 — yesterday is the right answer nearly always
        out["missing"].append("report date")
    days = [end - dt.timedelta(days=i) for i in range(WINDOW_DAYS - 1, -1, -1)]
    span = [str(days[0]), str(end)]
    out.update(period_start=span[0], period_end=span[1])

    inverters: dict[str, dict] = {}
    try:
        for r in _rows(
                "select d.device_sn, d.model, d.rated_power_kw::float8 as rated_kw, h.status, "
                "h.change_pct::float8 as change_pct, h.since::text as since, h.zero_days, "
                "h.trend, h.normal_kwh::float8 as normal_kwh, h.string_note, "
                "h.compared_with, h.limit_pct, h.expected, h.as_of::text as health_as_of, "
                "h.last_generation_day::text as last_generation_day "
                "from saj_device d left join saj_device_health h on h.device_sn = d.device_sn "
                "where d.plant_uid = $1 order by d.device_sn", [plant_uid]):
            r = {**r, "since": _day(r.get("since"))}
            inverters[str(r["device_sn"])] = {
                **r, "since": str(r["since"]) if r["since"] else None,
                "note": health_note(r, end) if r.get("status") else None, "strings": []}
    except Exception as e:  # noqa: BLE001
        out["missing"].append("inverters")
        print(f"[monitor] {plant_uid} inverters: {e}", flush=True)

    made: dict[dt.date, float] = {}
    try:
        for r in _rows("select e.day::text as day, sum(e.kwh)::float8 as kwh "
                       "from saj_daily_energy e join saj_device d on d.device_sn = e.device_sn "
                       "where d.plant_uid = $1 and e.day >= $2::date and e.day <= $3::date "
                       "and e.kwh is not null group by 1", [plant_uid, *span]):
            made[_day(r["day"])] = float(r["kwh"] or 0)
    except Exception as e:  # noqa: BLE001
        out["missing"].append("daily kWh")
        print(f"[monitor] {plant_uid} daily: {e}", flush=True)

    # Expected kWh was saved with each inverter's health result. Add it up only
    # when every inverter has one for that day, or the line would read too low.
    series = []
    for i in inverters.values():
        until, values = _day(i.pop("health_as_of", None)), str(i.pop("expected", None) or "").split(",")
        series.append({until - dt.timedelta(days=len(values) - 1 - n): _num(v)
                       for n, v in enumerate(values)} if until else {})
    out["daily"] = [{"day": str(d), "kwh": round(made[d], 2) if d in made else None,
                     "expected": round(sum(s[d] for s in series), 2)
                     if series and all(s.get(d) for s in series) else None}
                    for d in days]

    try:
        power: dict[str, dict[str, dict[dt.date, float]]] = {}
        for r in _rows("select s.device_sn, s.string_key, s.day::text as day, "
                       "s.mean_w::float8 as w from saj_string_day s "
                       "join saj_device d on d.device_sn = s.device_sn "
                       "where d.plant_uid = $1 and s.day >= $2::date and s.day <= $3::date",
                       [plant_uid, *span]):
            power.setdefault(str(r["device_sn"]), {}).setdefault(
                str(r["string_key"]), {})[_day(r["day"])] = _num(r["w"])
        for sn, strings in power.items():
            if sn not in inverters:
                continue
            total = {d: sum(s.get(d, 0) for s in strings.values()) for d in days}
            inverters[sn]["strings"] = [
                {"name": string_name(key), "share_pct": [
                    round(by_day.get(d, 0) / total[d] * 100) if total[d] else None for d in days]}
                for key, by_day in sorted(strings.items())]
    except Exception as e:  # noqa: BLE001
        out["missing"].append("strings")
        print(f"[monitor] {plant_uid} strings: {e}", flush=True)
    out["inverters"] = list(inverters.values())
    return out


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
    ("PROBLEM", f"Not calculated: no output for the last {PROBLEM_DAYS} days (see section 1)"),
    ("NO_SYSTEM_SIZE", "Not calculated: system size (kWp) not known"),
    ("NOT_LINKED", "Not calculated: plant not linked to a customer, so no system size"),
    ("NOT_ENOUGH_DATA", f"Not calculated: {MIN_DAYS} days of data or fewer"),
)


HEALTH_LABELS = (
    ("STOPPED", f"Stopped: no output for the last {health.STOPPED_DAYS} days"),
    ("DROPPED", f"Dropped: well below its own normal over {health.CONFIRM_DAYS} days"),
    ("STRING_DOWN", "String down: one PV input fell to half its usual share or less"),
    ("POSSIBLE_DROP", f"Possible drop: well below normal over {health.RECENT_DAYS} days, "
                      "not confirmed yet"),
    ("INTERMITTENT", f"Intermittent: no output on {health.GAP_DAYS} or more of the last "
                     f"{health.RECENT_DAYS} days"),
    ("HEALTHY", "Healthy: within its own normal range"),
    ("NO_HISTORY", f"Not judged: under {health.MIN_BASE_DAYS} days of history"),
    ("NO_DATA", f"Not judged: no generation in the last {HEALTH_HISTORY_DAYS} days"),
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
                    "health": {k: 0 for k, _ in HEALTH_LABELS},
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
        seen = p.get("health_status") if p.get("health_status") in g["health"] else "NO_DATA"
        g["health"][seen] += 1
        g["scores"][p.get("status")] = g["scores"].get(p.get("status"), 0) + 1
        if p.get("customer_id"):
            g["customers"].add(p["customer_id"])
        out.append({**p, "group": key, "band": band, "inverter_pct": pct,
                    "health_status": seen})
    out.sort(key=lambda p: (p["inverter_pct"] is None, p["inverter_pct"] or 0))
    end = max((d for d in (_day(p.get("as_of")) for p in plants) if d), default=None)
    try:  # how sunny each recent day was for the fleet; the report shows it
        weather = _rows("select day::text as day, weather::float8 as weather "
                        "from saj_fleet_day where day > $1::date and day <= $2::date "
                        "order by day", [str(end - dt.timedelta(days=health.CONFIRM_DAYS)),
                                         str(end)]) if end else []
    except Exception:  # noqa: BLE001 — the report stands without the weather strip
        weather = []
    return {
        "weather": weather,
        "health": [{"key": k, "label": label} for k, label in HEALTH_LABELS],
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

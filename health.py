"""System health: each inverter against nearby plants on the same day, and its own past.

A fixed target (3.3 sun peak hours) blames the plant for the weather. This check
cancels the weather instead:

1. normal level   = the inverter's typical daily kWh over the 90 days before
                    the last two weeks (its median on days it generated)
2. day's level    = that day's kWh / normal level
3. local weather  = the middle value of the day's level at nearby plants: same
                    postcode, else district (3 digits), else region (2 digits),
                    whichever first has enough plants; else the whole fleet
4. health         = day's level / local weather. A healthy inverter stays near
                    its own usual health whatever the weather does.
5. change         = its middle health over the days it ran, against its usual
                    health. Over the last 14 days = confirmed; over the last 7
                    only = possible (local weather can do that for a few days).

Days with no output are counted on their own, so an outage and a weak system look
different. It needs no system size, so every inverter with a month of history is
covered. Pure functions here; `monitor` loads the rows and saves the result.
"""
from __future__ import annotations

import datetime as dt
from statistics import median

CONFIRM_DAYS = 14
RECENT_DAYS = 7
BASE_DAYS = 90
MIN_BASE_DAYS = 30      # generating days needed before "normal" means anything
STOPPED_DAYS = 3
DROP = 0.30             # running this far below its own normal, against the fleet
DROP_NEARBY = 0.20      # ... against nearby plants, whose weather is much closer
MIN_NEIGHBOURS = 6      # plants an area needs before it stands for local weather
MIN_REPORTING = 4       # ... and that must have generated on the day itself
AREA_LEVELS = ((5, "postcode"), (3, "district"), (2, "region"))
EXPECTED_DAYS = 30      # days of expected kWh kept for the customer page
GAP_DAYS = 2            # days with no output in the last week = intermittent
MIN_RUN_DAYS = 3        # running days needed in a window to judge its level
NO_OUTPUT = 0.05        # under this share of normal counts as no output

STATUSES = ("STOPPED", "DROPPED", "STRING_DOWN", "POSSIBLE_DROP", "INTERMITTENT",
            "HEALTHY", "NO_HISTORY", "NO_DATA")
FLAGGED = STATUSES[:5]

# Strings: each PV input's share of its inverter's power. Weather hits every
# string on the roof alike, so the share only moves when a string changes.
STRING_RECENT_DAYS = 3
STRING_MIN_DAYS = 5         # earlier days needed to know a string's usual share
STRING_MIN_SHARE = 0.10     # smaller than this was never a real string
STRING_FALL = 0.5           # share fell to half its usual or less


def analyse(daily: dict[str, dict[dt.date, float]], as_of: dt.date,
            place: dict[str, tuple[str, str | None]] | None = None) -> tuple[dict, dict]:
    """-> (fleet weather by day, result by inverter). `daily` is sn -> day -> kWh.

    `place` is sn -> (plant, postcode). Without it, everything is judged against
    the whole fleet.
    """
    place = place or {}
    window = [as_of - dt.timedelta(days=i) for i in range(CONFIRM_DAYS - 1, -1, -1)]
    recent = window[-RECENT_DAYS:]
    base = [window[0] - dt.timedelta(days=i) for i in range(1, BASE_DAYS + 1)]

    normal = {}
    for sn, days in daily.items():
        good = [days[d] for d in base if (days.get(d) or 0) > 0]
        if len(good) >= MIN_BASE_DAYS:
            normal[sn] = median(good)

    # Fleet weather per day, from inverters that were generating. Days when most
    # of the fleet has no figure (a sync outage) get no value and are skipped.
    weather: dict[dt.date, float] = {}
    for d in base + window:
        levels = [daily[sn][d] / n for sn, n in normal.items() if (daily[sn].get(d) or 0) > 0]
        if levels and len(levels) >= len(normal) / 2:
            weather[d] = median(levels)

    # The same per area. A plant counts once however many inverters it has, so a
    # large site cannot become its own "weather".
    members: dict[str, set] = {}
    for sn in normal:
        plant, postcode = place.get(sn) or (sn, None)
        for size, _ in AREA_LEVELS if postcode else ():
            members.setdefault(postcode[:size], set()).add(plant)
    areas = {a: len(m) for a, m in members.items() if len(m) >= MIN_NEIGHBOURS}
    local: dict[str, dict[dt.date, float]] = {a: {} for a in areas}
    for d in weather:
        found: dict[str, dict[str, list[float]]] = {}
        for sn, n in normal.items():
            kwh = daily[sn].get(d) or 0
            plant, postcode = place.get(sn) or (sn, None)
            if not postcode or kwh <= n * NO_OUTPUT:
                continue
            for size, _ in AREA_LEVELS:
                if postcode[:size] in areas:
                    found.setdefault(postcode[:size], {}).setdefault(plant, []).append(kwh / n)
        for a, plants in found.items():
            if len(plants) >= MIN_REPORTING:
                local[a][d] = median(median(v) for v in plants.values())

    fleet = weather
    out = {}
    for sn, days in daily.items():
        n = normal.get(sn)
        postcode = (place.get(sn) or (sn, None))[1]
        near = [(postcode[:size], name) for size, name in AREA_LEVELS
                if postcode and postcode[:size] in areas] if n else []
        # Day by day: the closest area that has a figure, else the fleet.
        weather = {d: next((local[a][d] for a, _ in near if d in local[a]), w)
                   for d, w in fleet.items()} if near else fleet
        limit = DROP_NEARBY if near else DROP
        floor = n * NO_OUTPUT if n else 0

        def ran(d):
            return (days.get(d) or 0) > floor

        def health(d):  # None on a day the fleet has no figure, or with no output
            return days[d] / n / weather[d] if d in weather and ran(d) else None

        def change(span, usual):
            got = [h for h in map(health, span) if h is not None]
            return median(got) / usual - 1 if len(got) >= MIN_RUN_DAYS else None

        last = max((d for d in days if ran(d) and d <= as_of), default=None)
        r = {"status": "NO_HISTORY", "change_pct": None, "since": None, "trend": None,
             "normal_kwh": None, "base_days": 0, "last_generation_day": last,
             "limit_pct": round(limit * 100), "expected": None,
             "compared_with": None if not n else
             f"{areas[near[0][0]]} plants in {near[0][1]} {near[0][0]}" if near
             else "the whole fleet",
             "zero_days": sum(1 for d in recent if not ran(d)
                              and (d in weather or not weather))}
        if n:
            usual = median([h for h in map(health, base) if h is not None] or [1.0])
            two_weeks, one_week = change(window, usual), change(recent, usual)
            r["normal_kwh"] = round(n, 2)
            r["base_days"] = sum(1 for d in base if ran(d))
            span = [as_of - dt.timedelta(days=i) for i in range(EXPECTED_DAYS - 1, -1, -1)]
            r["expected"] = ",".join(str(round(n * usual * weather[d], 2)) if d in weather
                                     else "" for d in span)
            r["trend"] = ",".join(
                "" if d not in weather else str(round((health(d) or 0) / usual * 100))
                for d in window)
            low7 = one_week is not None and one_week <= -limit
            low14 = two_weeks is not None and two_weeks <= -limit
            if one_week is not None or two_weeks is not None:
                r["status"] = "HEALTHY"
            if low14 and (low7 or one_week is None):
                r["status"], shown = "DROPPED", two_weeks
            elif low7:
                r["status"], shown = "POSSIBLE_DROP", one_week
            else:
                shown = one_week if one_week is not None else two_weeks
            r["change_pct"] = None if shown is None else round(shown * 100, 1)
            if r["status"] in ("DROPPED", "POSSIBLE_DROP"):
                # Walk back over running days to where the low level began.
                d = as_of
                while d > base[-1]:
                    h = health(d)
                    if h is not None:
                        if h >= usual * (1 - limit / 2):
                            break
                        r["since"] = d
                    d -= dt.timedelta(days=1)
        if last is None:
            r["status"] = "NO_DATA"     # nothing in the whole history we looked at
            out[sn] = r
            continue
        if r["status"] in ("HEALTHY", "NO_HISTORY") and r["zero_days"] >= GAP_DAYS:
            r["status"] = "INTERMITTENT"
        if not any(ran(as_of - dt.timedelta(days=i)) for i in range(STOPPED_DAYS)):
            r["status"] = "STOPPED"
            r["since"] = last + dt.timedelta(days=1) if last else None
        out[sn] = r
    return fleet, out


def analyse_strings(strings: dict[str, dict[dt.date, float]], as_of: dt.date) -> dict | None:
    """The string that fell furthest behind the others on one inverter, or None.

    `strings` is input name -> day -> average W. "Usual" is the string's share on
    its better days (90th percentile), so a fault that started weeks ago is still
    measured against the time before it.
    """
    days = sorted({d for by_day in strings.values() for d in by_day if d <= as_of})
    total = {d: sum((by_day.get(d) or 0) for by_day in strings.values()) for d in days}
    days = [d for d in days if total[d] > 0]            # days the inverter ran
    recent, earlier = days[-STRING_RECENT_DAYS:], days[:-STRING_RECENT_DAYS]
    if len(strings) < 2 or len(recent) < 2 or len(earlier) < STRING_MIN_DAYS:
        return None
    worst = None
    for key, by_day in strings.items():
        share = {d: (by_day.get(d) or 0) / total[d] for d in days}
        ranked = sorted(share[d] for d in earlier)
        usual = ranked[min(int(len(ranked) * 0.9), len(ranked) - 1)]
        now = median(share[d] for d in recent)
        if usual < STRING_MIN_SHARE or now > usual * STRING_FALL:
            continue
        since = recent[0]
        for d in reversed(days):
            if share[d] > usual * STRING_FALL:
                break
            since = d
        found = {"string": key, "usual_pct": round(usual * 100), "now_pct": round(now * 100),
                 "since": since, "strings": len(strings)}
        if worst is None or now / usual < worst["now_pct"] / max(worst["usual_pct"], 1):
            worst = found
    return worst


def string_overview(strings: dict[str, dict[dt.date, float]], as_of: dt.date) -> dict | None:
    """What the stored string days show as a whole, for an inverter already flagged.

    -> {"first": first day held, "inputs": n, "silent": inputs that gave under 1% of
    the power on every day}, or None when there is too little to say anything.
    """
    days = sorted({d for by_day in strings.values() for d in by_day if d <= as_of})
    total = {d: sum((by_day.get(d) or 0) for by_day in strings.values()) for d in days}
    days = [d for d in days if total[d] > 0]
    if len(strings) < 2 or len(days) < STRING_MIN_DAYS + STRING_RECENT_DAYS:
        return None
    silent = sorted(key for key, by_day in strings.items()
                    if all((by_day.get(d) or 0) / total[d] < 0.01 for d in days))
    return {"first": days[0], "inputs": len(strings), "silent": silent}

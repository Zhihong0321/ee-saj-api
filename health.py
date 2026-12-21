"""System health: each inverter against the fleet on the same day, and its own past.

A fixed target (3.3 sun peak hours) blames the plant for the weather. This check
cancels the weather instead:

1. normal level   = the inverter's typical daily kWh over the 90 days before
                    the last two weeks (its median on days it generated)
2. day's level    = that day's kWh / normal level
3. fleet weather  = the middle value of every inverter's day's level
4. health         = day's level / fleet weather. A healthy inverter stays near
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
DROP = 0.30             # running this far below its own normal
GAP_DAYS = 2            # days with no output in the last week = intermittent
MIN_RUN_DAYS = 3        # running days needed in a window to judge its level
NO_OUTPUT = 0.05        # under this share of normal counts as no output

STATUSES = ("STOPPED", "DROPPED", "POSSIBLE_DROP", "INTERMITTENT", "HEALTHY",
            "NO_HISTORY", "NO_DATA")
FLAGGED = STATUSES[:4]


def analyse(daily: dict[str, dict[dt.date, float]], as_of: dt.date) -> tuple[dict, dict]:
    """-> (fleet weather by day, result by inverter). `daily` is sn -> day -> kWh."""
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

    out = {}
    for sn, days in daily.items():
        n = normal.get(sn)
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
             "zero_days": sum(1 for d in recent if not ran(d)
                              and (d in weather or not weather))}
        if n:
            usual = median([h for h in map(health, base) if h is not None] or [1.0])
            two_weeks, one_week = change(window, usual), change(recent, usual)
            r["normal_kwh"] = round(n, 2)
            r["base_days"] = sum(1 for d in base if ran(d))
            r["trend"] = ",".join(
                "" if d not in weather else str(round((health(d) or 0) / usual * 100))
                for d in window)
            low7 = one_week is not None and one_week <= -DROP
            low14 = two_weeks is not None and two_weeks <= -DROP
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
                        if h >= usual * (1 - DROP / 2):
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
    return weather, out

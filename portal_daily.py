"""SAJ's own daily kWh, fetched and written into `saj_daily_energy`.

Our daily totals used to be derived: per device per day, `max(today_kwh)` over
the stored 5-min feed. That number is only ever as complete as the feed behind
it, so a gap in the feed showed up as a low daily total — silently, and the SAJ
app disagreed by 2-3%.

So we stop deriving it. SAJ's month energy chart returns one bar per day
(`PV_PRODUCTION`) — the exact kWh the SAJ app displays — for a whole month in a
single call. That figure is written straight into `saj_daily_energy.kwh`, the
table that already existed and that every connected app already reads.

No table of our own, and no second number anywhere: no fallback, no derived
column kept "just in case". The daily total is fetched from SAJ, never
calculated here. `retention.rollup_day` must never write this column.
"""
from __future__ import annotations

import datetime as dt

import pg
import retention


def _db(sql, params=None):
    r = pg.run(sql, params)
    if isinstance(r, dict) and "error" in r:
        raise RuntimeError(f"portal_daily db: {r}")
    return r


def ensure_schema() -> None:
    """Nothing to create: SAJ's daily figure is written into `saj_daily_energy`,
    the table that already existed and that the connected apps already read.

    Deliberately no table of our own. A second daily table would mean the true
    number living somewhere the apps are not looking, and something copying it
    across — one more moving part that can silently fall behind or be
    overwritten. There is one daily total, in one place, and it comes from SAJ.
    """
    retention.ensure_schema()


def _myt_today() -> dt.date:
    """Today's Malaysia calendar date — the SAJ feed is MYT and day-keyed."""
    return (dt.datetime.utcnow() + dt.timedelta(hours=8)).date()


def months_back(days: int, today: dt.date | None = None) -> list[str]:
    """The YYYY-MM months a `days`-window ending today touches, oldest first.

    A 1-day window at the start of a month still touches only that month; a
    31-day window mid-month touches two. Returned oldest-first so a later month
    overwrites an earlier one's overlap, never the reverse.
    """
    today = today or _myt_today()
    start = today - dt.timedelta(days=max(days, 1) - 1)
    months, cursor = [], start.replace(day=1)
    while cursor <= today:
        months.append(cursor.strftime("%Y-%m"))
        cursor = (cursor + dt.timedelta(days=32)).replace(day=1)
    return months


def _upsert(device_sn: str, rows: list[tuple[str, float]]) -> int:
    """Upsert (day, kwh) pairs for one device. Returns rows written."""
    if not rows:
        return 0
    ph = ",".join(f"(${i * 3 + 1},${i * 3 + 2}::date,${i * 3 + 3}::numeric)"
                  for i in range(len(rows)))
    params = [v for day, kwh in rows for v in (device_sn, day, kwh)]
    _db(f"insert into saj_daily_energy (device_sn, day, kwh, updated_at) "
        f"select v.device_sn, v.day, v.kwh, now() from (values {ph}) "
        "as v(device_sn, day, kwh) "
        "on conflict (device_sn, day) do update set "
        "kwh=excluded.kwh, updated_at=now()", params)
    return len(rows)


def sync_month(client, device_sn: str, month: str) -> int:
    """Mirror one device-month of the portal's daily bars. Returns days written."""
    return _upsert(device_sn, client.daily_energy_month(device_sn, month))


def sync_device(client, device_sn: str, days: int = 1) -> int:
    """Refresh every month a `days`-window touches. Returns days written."""
    return sum(sync_month(client, device_sn, m) for m in months_back(days))




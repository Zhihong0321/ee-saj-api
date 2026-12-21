# ee-saj-api — SAJ Data Fetcher

HTTP service that pulls the 5-minute generation feed from the SAJ / elekeeper
portal (`iop.saj-electric.com`) into the prod `saj_reading` table. Deployed on
Railway. It is the **write side** of the pipeline — the client app only reads
`saj_reading` back out.

You trigger a fetch by **device serial** or **plant UID**; the service logs into
the SAJ portal (auto-relogin on token expiry), pulls today's raw rows plus compact
chart data for completed historical days, and upserts them into Postgres.

**Live:** https://ee-saj-api-production.up.railway.app · interactive docs at
[`/docs`](https://ee-saj-api-production.up.railway.app/docs).

## Endpoints

| Method | Path | What it does |
|---|---|---|
| `POST` | `/fetch/plant/{plant_uid}?days=1` | **Main app call** — refresh the plant into prod, return chart-ready `series` + `daily` |
| `POST` | `/fetch/device/{device_sn}?days=1` | Same for one inverter serial (adds `latest`) |
| `POST` | `/sync/fast?customer=NAME` or `?plant=NAME` | **Fast sync** — resolve a name to its plants and sync just those |
| `POST` | `/sync/customer/new?customer=NAME` | **Sync new customer** — link to plant/device & sync latest day data ONLY (days=1) |
| `GET`  | `/fast` | **Fast-sync control page** — run it from the browser, no curl |
| `GET`  | `/sync/fast/log?limit=5` | The last fast syncs this instance ran (in-memory debug log) |
| `GET`  | `/plant/{plant_uid}/series?days=1` | Chart data straight from prod — no SAJ call, no token |
| `GET`  | `/plant/{plant_uid}/generation?period=today` | Per-day kWh + total for `today` / `yesterday` / `last2` / `week` / `month` (month-to-date) — straight from prod |
| `GET`  | `/customers/search?name=QUERY` | A typed name → candidate customers with their plant uids (exact name wins, else whole-word match; also searches plant titles) |
| `GET`  | `/device/{device_sn}/series?days=1` | Same, one inverter |
| `GET`  | `/device/{device_sn}/info` | Inverter model / rated kW / phase / firmware / image (DB-cached; self-populates once) |
| `GET`  | `/device/{device_sn}/latest` | Newest stored reading — confirm a trigger landed |
| `GET`  | `/health` | Liveness + which DB backend + whether protected |

`days=1` = today only (the per-visit trigger). Larger `days` backfills history in
one shot (capped by `MAX_DAYS`). `/fetch/*` require the `X-Trigger-Token` header;
`?series=false` skips the chart payload; `?force=true` bypasses the freshness gate.

**Response shape** (`/fetch/plant` and `/series`): `series` = `[{ts, ac_power_w}]`
(ts is UTC — display +8h as Asia/Kuala_Lumpur), `daily` = `[{day, kwh}]`.

### `daily` is the portal's own number

`daily` is **not** computed from the 5-min feed. It is the SAJ portal's own
per-day figure — the same kWh the SAJ app shows — mirrored per device-day into
`saj_daily_portal` and served straight back out, so our dashboard and the SAJ app
always agree.

It comes from the portal's month energy chart (`getCommonChartData` with
`commonChartType=3`, `chartDateType=3`), which returns one `PV_PRODUCTION` bar per
day for a whole month in **one call**. Every sync refreshes the months it touched,
so the current and previous month stay current on their own; older months are
filled by `repair_history.py`.

A device-day the portal has no bar for falls back to the value derived from the
5-min feed — `max(today_kwh)`, the inverter's cumulative day counter. The fallback
is per device-day, so one device missing from the portal never drops the rest of a
plant's total. Because the mirror is keyed by device-day and never pruned, daily
totals survive retention deleting the 5-min rows behind them.

### Trigger examples

```bash
# by device serial
curl -X POST "https://<your-app>.up.railway.app/fetch/device/R6M2063J2516E18728?days=1" \
     -H "X-Trigger-Token: $TRIGGER_TOKEN"

# by plant UID (fetches every inverter in that plant)
curl -X POST "https://<your-app>.up.railway.app/fetch/plant/<PLANT_UID>?days=1" \
     -H "X-Trigger-Token: $TRIGGER_TOKEN"

# confirm what landed
curl "https://<your-app>.up.railway.app/device/R6M2063J2516E18728/latest"

# fast sync — by customer name, no UID needed
curl -X POST "https://<your-app>.up.railway.app/sync/fast?customer=Ah%20Seng" \
     -H "X-Trigger-Token: $TRIGGER_TOKEN"
```

If `TRIGGER_TOKEN` is unset the token header is not required (fine for a first
smoke test) — set it before real use.

## Deploy to Railway

1. **New Project → Deploy from GitHub repo** → pick `Zhihong0321/ee-saj-api`.
   Railway auto-detects Python (Nixpacks) and runs `uvicorn main:app` (see
   `Procfile` / `railway.json`).
2. Add the Postgres that holds `saj_reading` to the same project (or use the
   existing one), then set the service **Variables**:

   | Variable | Value |
   |---|---|
   | `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` (reference your Postgres service) |
   | `SAJ_USER` | `operation01` |
   | `SAJ_PASS` | *(the account password)* |
   | `TRIGGER_TOKEN` | *(a long random string you choose)* |

   If you cannot set `DATABASE_URL`, the service falls back to the HTTP SQL proxy
   — set `PG_PROXY_TOKEN` (and optionally `PG_PROXY_URL`) instead. Note the proxy
   token is short-lived and expires, so `DATABASE_URL` is strongly preferred for
   prod.
3. Ensure the `saj_*` tables exist (`schema_prod.sql`). They already exist in the
   current prod DB; the file is here for a fresh environment.
4. Deploy. Hit `/health` to confirm `db_backend: database_url`.

## Customer → plant catalog sync

`sync_customer_plants.py` refreshes the SAJ plant/device catalog and links every
unlinked plant whose normalized `plantName` matches exactly one
`customer.name`. One customer may be linked to multiple plants. Existing plant
links and device mappings are never overwritten; ambiguous or conflicting plants
are reported for later invoice-assisted/manual resolution.

Starting `/backfill` now runs this synchronization in apply mode first, then seeds
the historical queue from the refreshed device catalog. The backfill page reports
catalog totals, new plant/customer links, new customer/device mappings, and plants
that still need review. If synchronization fails, history copying does not start.
This automatic path requires the deployed service to use a direct `DATABASE_URL`.

The nightly fleet sync does this too (`auto_link.py`), before it reads any device,
so a new device gets its readings the same night. It also links plants whose name
matches once the site/installer suffix is cut, e.g. `JClands capital SDN BHD
(Restaurant) - SELCO` to `JCLANDS CAPITAL SDN.BHD.`, recorded as `name_core`. Only
a single matching customer is linked; the rest are counted under
`linking.needs_review` in `/sync/status`. If linking fails, `linking.ok` is false
with the error and the readings sync continues.

For a standalone review, dry-run remains the default:

```bash
python sync_customer_plants.py
```

After reviewing the JSON summary, apply it with a direct production database
connection:

```bash
python sync_customer_plants.py --apply
```

`--apply` requires `DATABASE_URL`; write mode deliberately refuses the HTTP proxy.
Use the same `SAJ_USER`, `SAJ_PASS`, and `DATABASE_URL` as the deployed service.

## Plant monitoring

`monitor.py` scores every plant after each nightly sync (and on startup) and saves
the result, so a monitoring app reads two of our own tables and nothing else:
`saj_plant_size` (kWp, from the paid invoice's panel quantity x wattage) and
`saj_plant_performance` (one row per plant).

- **health** (`health.py`): each inverter against nearby plants on the same day (same
  postcode, district or region with 6+ plants, else the whole fleet) and its own past
  90 days, so weather cancels out and no system size is needed. `STOPPED`,
  `DROPPED` (14 days at 20% below its normal against nearby plants, 30% against the fleet), `POSSIBLE_DROP` (7 days),
  `INTERMITTENT`. Saved per inverter in `saj_device_health`, per day in
  `saj_fleet_day`, and rolled up. Each PV input's daily power (SAJ's `Pow1`, `Pow2`…) is
  kept in `saj_string_day`; an input whose share of its inverter's power halves is a
  `STRING_DOWN`. Flagged inverters get their last 30 days of string data read back.
  Results go to the plant with a plain-language note
- sun peak hours = day's kWh / kWp; score = best day of the last 30 days / 3.3
- `PROBLEM`: no data or 0 kWh for 3 days, counted back from the last day the fleet
  as a whole reported, so a sync outage does not flag everyone
- `LOW`: score below 0.95; otherwise `OK`
- best moment: highest 5-minute power in the same 30 days, as time, kW and % of
  system size. Shown beside the score, it never changes the status.
  `reached_inverter_rating` is true when the inverter hit its rating, which explains
  a low % on its own
- not scored, with the reason: `NOT_ENOUGH_DATA` (14 days or fewer), `NOT_LINKED`,
  `NO_SYSTEM_SIZE`

**Daily report:** open `/monitor`. Up to yesterday, never today, it groups plants by
days of data (30 or more, 7 to 29), then by best-day score and by how close their
best moment came to the inverter's rating. Explanations sit behind the
[?] buttons. `GET /monitor/report` is the same as JSON. The totals
are open; the plant lists, which hold customer names, need the trigger token.

`POST /monitor/strings/backfill?days=30` reads back past string data for every
inverter in the background (spare SAJ accounts, skips days already held, resumes
after a restart). `GET` the same path for progress; `.../stop` to stop.

`/monitor/guide` (`monitor_guide.html`) explains it all with pictures, in English and
Chinese (`#zh`). Its counts are read from the live report.

Search a customer on `/monitor` to see their 30 days: daily kWh against expected,
inverters and strings. `GET /monitor/plant/{plant_uid}` is the same as JSON.

`GET /monitor/plants[?status=LOW]` returns the saved rows, worst first.
`POST /monitor/refresh` recalculates in the background; `last_refresh` in the
first shows the outcome. Both need the trigger token.

## Fast sync — one named customer or plant

`fast_sync.py` is the "just this one account, right now" path: give it a
**name** instead of a UID and it syncs only the plants behind it. A one-plant
customer takes seconds, versus the ~20 minute full sweep.

**In the browser: [`/fast`](https://ee-saj-api-production.up.railway.app/fast).**
Pick Customer or Plant, type the name, hit Sync — the run's stats and full log
render on the page. When a name is ambiguous the candidates come back as buttons;
clicking one syncs it, which is the only way through for the customers who share
a name outright (three are literally named `Chen`). The token is remembered in
`localStorage`, shared with the `/backfill` page.

From a script instead:

```bash
python fast_sync.py --customer "Ah Seng"          # or: python sync_all.py --customer "Ah Seng"
python fast_sync.py --plant "Taman Molek" --days 7
```

```bash
curl -X POST "https://<your-app>.up.railway.app/sync/fast?plant=Taman%20Molek&days=7" \
     -H "X-Trigger-Token: $TRIGGER_TOKEN"
```

What it does, in order:

1. **Resolves the name against our own mirror first** — zero SAJ calls in the
   common case. An exact normalized match wins (`"TAMAN-MOLEK"` = `"taman molek"`);
   otherwise every **word** of your query must appear as a whole word in the
   candidate. Whole words matter in both directions:
   * Plants are named `<customer> (<site>) - <installer>` — e.g. `JClands capital
     SDN BHD (Restaurant) - SELCO` — so a customer name is only ever a *prefix* of
     its plants. Exact-only matching would find a company's sites never.
   * A raw substring test on the space-stripped form puts `chen` inside `cheng`,
     so customer `Chen` reached 32 unrelated sites. Whole words don't.

   When several distinct names still match, it refuses to guess: `409 ambiguous`
   returns `choices` you can act on, and the page renders them as buttons.
2. **Falls back to the live portal plant list** for a name the catalog has never
   seen, and writes what it finds into `saj_plant`, so the next run is fast.
   A customer with no linked plant falls back to plants carrying their name.
3. **Repairs the customer edge.** An unlinked plant is linked to the customer
   whose name *leads* it, because that is how the names are actually built:

   | customer | plant |
   |---|---|
   | `CHAN CHENG FATT (ATAP)` | `Chan Cheng Fatt` |
   | `JCLANDS CAPITAL SDN.BHD.` | `JClands capital SDN BHD (Restaurant) - SELCO` |
   | `JCLANDS CAPITAL SDN.BHD.` | `JClands capital SDN BHD (Petrol Station)-SELCO` |

   One name must **completely lead** the other by at least **two words**. Both
   halves stop real mislinks: a partial run of words is two people sharing a
   surname (`Chan Cheng Fatt` vs `Chan Cheng Zhu`), and a one-word customer
   (`Tee`) leads everyone called Tee. The longest lead wins so a specific record
   beats a generic stem, and an identical name breaks a tie. Several customer
   records sharing the winning name means your customer table has duplicates —
   those are logged and **skipped**, never guessed at. Links written this way are
   recorded as `match_method = name_prefix`, so they stay auditable separately
   from the nightly sync's `name_exact`. `--no-link` skips step 3 entirely.

   Measured against the current fleet (379 unlinked plants): **232 link, 94 hit
   duplicate customer records, 53 have no customer that leads them.**
4. **Pulls readings** for each device, rate-throttled the same as the sweep. One
   failing inverter is reported, never fatal.

Like the nightly sweep it is **always a full pull** — the per-visit freshness
gate that protects `/fetch/*` from refresh-hammering does not apply, because
naming an account is an explicit request for current data.

| Flag / param | Effect |
|---|---|
| `--days N` / `&days=N` | days back per device (default 1 = today; capped by `MAX_DAYS` over HTTP) |
| `--no-link` | pull readings only; leave the customer/plant links alone |
| `--refresh-catalog` / `&refresh_catalog=true` | re-read the plant's name/owner/state from SAJ first (follows the plant UID, so a renamed plant is still found) |
| `&customer_id=ID` | sync one exact customer — the only way to pick between customers sharing a name |

Exit codes: `0` ok, `1` some devices failed, `2` ambiguous name, `3` no match.
Over HTTP those last two are `409` and `404`.

### Log / debug layer

Every fast sync narrates itself. The lines go to the service log (Railway) **and
come back in the response**, so a prod test is diagnosable from what you already
have in the terminal — no hunting through deploy logs to find out why a name
didn't resolve. The `404`/`409`/`502`/`500` bodies carry the log too.

```
[fast] [  0.00s] info  start customer='Ah Seng' days=1 link=True refresh_catalog=False
[fast] [  0.00s] debug db backend=database_url interval=1.0s jitter=0.3s
[fast] [  0.31s] debug mirror: customers=7913 plants=955 linked=576
[fast] [  0.31s] info  customer 'Ah Seng' -> C1042
[fast] [  0.31s] debug plants linked to C1042: 1
[fast] [  0.31s] info  matched 1 plant(s) via catalog
[fast] [  0.34s] debug   plant 122A1E…: 2 device(s) from catalog ['R6M…', 'R6M…']
[fast] [  0.34s] info  devices=2 days=1 (saj calls so far: 0)
[fast] [  4.10s] debug   R6M…: 288 rows (live) in 3.7s
[fast] [  8.02s] info  DONE plants=1 devices=2 ok=2 err=0 rows=576 saj_calls=6 in 8.0s
```

Alongside the log, each summary carries a `debug` block:

| Field | Why you want it |
|---|---|
| `timings_s` | per phase — `load_mirror`, `resolve`, `devices_and_links`, `readings` |
| `saj_calls` | portal requests this run actually cost |
| `saj_calls_before_readings` | should be `0` on a catalog hit — proves resolution stayed local |
| `db_backend` | `database_url` vs `proxy`, the usual cause of a surprise read-only failure |
| `mirror` | how many customers/plants the name was matched against |

`GET /sync/fast/log?limit=5` replays the last runs this instance did (in-memory,
newest first, cleared by a redeploy) — for when the app triggered a sync nobody
was watching. Tunables: `FAST_SYNC_DEBUG=0` drops the debug lines to info-only,
`FAST_RUN_HISTORY` (default 20) sizes the buffer, `&debug=false` quiets one call.
On the CLI, `--quiet` is the same as `FAST_SYNC_DEBUG=0` and `--json` prints only
the summary.

## Sync New Customer(s) (Latest Day Data ONLY)

`sync_new_customer.py` links a new customer to their plants & devices and pulls **latest day data ONLY** (`days=1`). No historical backfill is performed.

### Python API
```python
from sync_new_customer import sync_new_customer, sync_unmapped_customers

# Sync one customer (by name or ID)
result = sync_new_customer(customer="Ah Seng")
# or: sync_new_customer(customer_id="C123")

# Sync all unmapped customers in DB
result = sync_unmapped_customers()
```

### HTTP Endpoint
```bash
# Sync one customer
curl -X POST "https://<your-app>.up.railway.app/sync/customer/new?customer=Ah%20Seng" \
     -H "X-Trigger-Token: $TRIGGER_TOKEN"

# Sync all unmapped customers in DB
curl -X POST "https://<your-app>.up.railway.app/sync/customer/new?all_unmapped=true" \
     -H "X-Trigger-Token: $TRIGGER_TOKEN"
```

### CLI
```bash
# Sync one new customer by name
python sync_new_customer.py --customer "Ah Seng"

# Sync all unmapped customers in DB
python sync_new_customer.py --all
```

## Two operating modes

**Daytime — sync per visit (on-demand).** When a customer opens the app, have the
app POST `/fetch/plant/{uid}` (or `/fetch/device/{sn}`). That pulls today's data
(this morning → now) into `saj_reading`, then the app reads it back. A freshness
gate (`VISIT_FRESH_SECONDS`, default 240s) means if the same device was already
pulled seconds ago, the call serves cache and skips SAJ — so rapid re-opens don't
hammer the portal (data is only 5-min cadence). Add `?force=true` to override.

**Nightly — full sweep at 23:00 MYT.** `sync_all.py` fetches today's complete
curve for **every** device (always a full pull, no gate), guaranteeing a gap-free
day once the sun is down. Set it up as a **Railway Cron**:

1. In the same Railway project, **New → GitHub Repo → same repo** (creates a 2nd
   service off `ee-saj-api`).
2. That service's **Settings**:
   - **Start Command:** `python sync_all.py`
   - **Cron Schedule:** `0 15 * * *`  → 15:00 UTC = **23:00 Malaysia time**
3. **Variables:** same `DATABASE_URL`, `SAJ_USER`, `SAJ_PASS` as the web service
   (Railway "shared variables" or copy them). `TRIGGER_TOKEN` is not needed here.

Railway runs the start command on the schedule; the script sweeps the fleet
(~1010 devices at ~1 req/s ≈ 20 min), logs progress, and exits. Tunables:
`SAJ_REQ_INTERVAL` (throttle), `SYNC_DAYS` (days back, default 1), `SYNC_LIMIT`
(cap for testing).

## Repairing a window of history

`repair_history.py` fixes a window in place and resyncs its daily totals. It
exists because holding *rows* for a day is not the same as holding the day: the
old daylight-cutoff trigger dropped every reading outside 06:00–18:00 MYT on
write, so a damaged day still has rows and every skip-if-present path treated it
as finished. A day now counts as done only when its stored copy is not truncated.

```bash
python repair_history.py --days 14                 # quick — run it now
python repair_history.py --days 14 --daily-only    # quicker — numbers only
python repair_history.py --days 60 --prune         # overnight, then trim to 60 days
```

Per device, over the last `--days` completed MYT days (today belongs to the
normal sync, so it is never touched):

1. re-pull every day whose stored copy is truncated — the upsert is keyed on
   `(device_sn, ts)`, so it repairs in place and never duplicates. Complete days
   cost nothing.
2. refresh `saj_daily_portal` for the months the window touches, which is one
   call per device-**month** — the cheap half, and the half that makes the daily
   total match the SAJ app. `--daily-only` does just this.

Work is spread over every active `/accounts` login, one worker each (the portal
allows one session per account). Runtime scales with the expensive half: a
day-chart call is ~0.36s, so ~1,120 devices × 14 days over 4 accounts is roughly
half an hour, while `--daily-only` is a couple of minutes.

**Idempotent, and that is the resume story** — a run killed halfway leaves
repaired days repaired, and re-running picks up only what is still damaged. No
progress table, no cursor.

`--prune` is **destructive**: after repairing, it rolls every day up and deletes
the 5-min rows below the window it just repaired, so what is kept is exactly what
was repaired. It prints the row count and date range it will delete *before*
starting the repair, and each day is guarded by its own rollup (never deleted
without one). `saj_daily_portal` is never pruned, so daily totals outlive the
5-min rows behind them. Use `--dry-run` to see the plan and write nothing.

That prune is one-time. To hold the window there from then on, set `RETAIN_DAYS`
(e.g. `60`) — it restates the retention policy in days instead of
`BACKFILL_MONTHS`, and both the backfill floor and the nightly retention pass
read it, so the two ends of the window cannot drift apart.

## Config (env vars)

See `.env.example`. Nothing secret is committed — all credentials come from
Railway Variables. `SAJ_HISTORY_SOURCE=chart` is the optimized default for
completed days; set it to `raw` to temporarily restore the legacy history path.

## Local dev

```bash
pip install -r requirements.txt
cp .env.example .env    # fill in SAJ_PASS and either DATABASE_URL or PG_PROXY_TOKEN
# load .env into your shell, then:
uvicorn main:app --reload
```

## Pre-push validation

Run the deterministic gate before every push. It compiles the production
modules, runs all unit tests, and checks the patch for whitespace errors:

```powershell
.\prepush.ps1
```

After a push to `main`, the `Validate` GitHub Actions workflow waits until the
Railway `/health` endpoint reports that exact Git commit. It then tests the
deployed production service end to end by force-refreshing one real device for
today plus yesterday, checking the response time and stored series, and reading
the data back from production Postgres. The refresh is an idempotent upsert.

The production job uses the existing `SYNC_TRIGGER_TOKEN` GitHub secret and
uploads `prod-smoke-report.json` as a 14-day workflow artifact. A failed Railway
deployment, wrong revision, SAJ error, missing completed-day history, database
readback failure, or slow fetch fails the workflow.

To run the same check manually after a deployment, put the production trigger
token in the current shell and run:

```powershell
$env:PROD_TRIGGER_TOKEN = "<production TRIGGER_TOKEN>"
.\prodcheck.ps1
```

`prodcheck.ps1` derives the expected revision from local `HEAD`, waits up to 15
minutes for that revision to reach Railway, and writes the gitignored report to
`.debug/prod-smoke-report.json`. The token is sent only in the request header and
is redacted from failures.

## Notes

- **Single session:** the SAJ account allows one active login; logging in
  elsewhere invalidates the token. Use a **dedicated monitoring account** that no
  human logs into interactively. All portal calls here are serialised behind one
  shared client + lock.
- **Timezone:** the portal returns Malaysia-local timestamps; they are tagged
  `+08:00` on insert so Postgres stores the true UTC instant. The reader shifts
  back to `Asia/Kuala_Lumpur` for display.
- The SAJ request-signing secret in `saj_api.py` is a public value shipped in the
  portal's JS bundle — not a real credential. The actual account password is
  never in this repo.

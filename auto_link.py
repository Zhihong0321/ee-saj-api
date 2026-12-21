"""Nightly step: find new SAJ plants/devices and link them to customers.

Runs at the start of the fleet sync, so a device found tonight is in the
catalog before the sweep reads it and gets its readings the same night.

Two rules write a link, both needing exactly one matching customer:

* `name_exact` — the plant name equals the customer name (the rule
  `sync_customer_plants` already uses).
* `name_core`  — they are equal once the site/installer/scheme suffix is cut:
  "JClands capital SDN BHD (Restaurant) - SELCO" = "JCLANDS CAPITAL SDN.BHD.".

Nobody watches this run, so it is stricter than Fast Sync's prefix rule, where
customer "Lim Ah" would claim plant "Lim Ah Seng". Everything else is counted
for review. Existing links and device mappings are never overwritten.

`run()` never raises: a failure is returned as `ok: False` with the error, and
the caller carries on pulling readings.
"""
from __future__ import annotations

import re
from collections import defaultdict
from contextlib import nullcontext

import pg
import sync_customer_plants as catalog
from fast_sync import LINK_MIN_WORDS, name_tokens

MATCH_METHOD_CORE = "name_core"

# "(site)", "[site]", or a dash with a space on either side starts the suffix.
_SUFFIX = re.compile(r"[(\[]|\s[-–]|[-–]\s")


def core_name(value: str | None) -> str:
    """Normalized name without its suffix; "" when too short to be evidence."""
    core = _SUFFIX.split(str(value or "").strip(), maxsplit=1)[0]
    return catalog.norm_name(core) if len(name_tokens(core)) >= LINK_MIN_WORDS else ""


def add_core_matches(plan: catalog.SyncPlan,
                     customers: list[dict], stored_mappings: list[dict]) -> int:
    """Move plants the exact rule left unmatched into the plan. -> links added."""
    by_core: dict[str, set[str]] = defaultdict(set)
    for c in customers:
        key = core_name(c.get("name"))
        if key and c.get("customer_id") is not None:
            by_core[key].add(str(c["customer_id"]))

    owners: dict[str, set[str]] = defaultdict(set)
    for m in stored_mappings:
        if m.get("device_sn") and m.get("customer_id") is not None:
            owners[str(m["device_sn"])].add(str(m["customer_id"]))
    sns_by_plant: dict[str, list[str]] = defaultdict(list)
    for sn, uid in plan.device_rows:
        if uid:
            sns_by_plant[uid].append(sn)

    names = {row[0]: row[1] for row in plan.plant_rows}
    still_unmatched, added = [], 0
    for uid in plan.unmatched_plants:
        ids = by_core.get(core_name(names.get(uid)), set())
        if not ids:
            still_unmatched.append(uid)
            continue
        if len(ids) > 1:
            plan.ambiguous_plants.append(uid)
            continue
        cid = next(iter(ids))
        sns = sns_by_plant.get(uid, [])
        if any(owners.get(sn, set()) - {cid} for sn in sns):
            plan.conflict_plants.append(uid)
            continue
        plan.plant_links.append((uid, cid))
        plan.device_maps.extend(
            (cid, sn, uid, MATCH_METHOD_CORE, catalog.MATCH_CONFIDENCE, False)
            for sn in sns if not owners.get(sn))
        added += 1
    plan.unmatched_plants = still_unmatched
    return added


def run(client, saj_lock=None) -> dict:
    """Refresh the catalog and write the clear links. Never raises."""
    # The SAJ account is single-session: take the shared lock per portal list,
    # not for the whole step, so a customer opening the app is not kept waiting.
    lock = saj_lock if saj_lock is not None else nullcontext()
    try:
        with lock:
            plants = client.list_plants()
        with lock:
            devices = client.list_inverters()
        customers, stored_plants, mappings = catalog.load_database_state()
        plan = catalog.build_plan(plants, devices, customers, stored_plants, mappings)
        add_core_matches(plan, customers, mappings)

        # A portal row without a plant must not blank a plant we already hold.
        homeless = [row for row in plan.device_rows if not row[1]]
        plan.device_rows = [row for row in plan.device_rows if row[1]]
        applied = catalog.apply_plan(plan)
        pg.upsert("saj_device", ["device_sn", "plant_uid"], homeless, "device_sn")

        result = {
            "ok": True,
            "error": None,
            "plants": len(plan.plant_rows),
            "devices": len(plan.device_rows) + len(homeless),
            "plants_linked": applied.get("plants_linked", 0),
            "devices_linked": applied.get("device_maps_inserted", 0),
            "needs_review": {
                "no_matching_customer": len(plan.unmatched_plants),
                "several_matching_customers": len(plan.ambiguous_plants),
                "device_belongs_to_another_customer": len(plan.conflict_plants),
                "linked_customer_missing": len(plan.invalid_existing_links),
            },
        }
    except Exception as e:  # noqa: BLE001 — the readings sync must go ahead
        result = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    print(f"[auto-link] {result}", flush=True)
    return result

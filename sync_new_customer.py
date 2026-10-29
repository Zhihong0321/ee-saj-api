"""Sync new customer to their device, and sync latest day data ONLY.

Provides:
  1. sync_new_customer(customer=..., customer_id=...) -> syncs a specific customer
  2. sync_unmapped_customers() -> finds all customers in the DB who have no device
     mappings yet, maps them to their plants & devices, and pulls today's data ONLY.

Strict rule:
  Always days=1 (latest day data only). No historical backfill.
"""
from __future__ import annotations

import argparse
import os
import random
import time
from typing import Any

import accounts
import fetcher
import pg
from fast_sync import (
    _portal_plants,
    _store_portal_plants,
    customer_for_plant,
    load_customers,
    load_plants,
    select_by_name,
    TargetNotFound,
)
from saj_api import SajClient
from sync_customer_plants import (
    MATCH_CONFIDENCE,
    MATCH_METHOD,
    MATCH_METHOD_PREFIX,
    insert_device_maps,
    link_plants,
    norm_name,
)

REQ_INTERVAL = float(os.environ.get("SAJ_REQ_INTERVAL", "1.0"))
JITTER = float(os.environ.get("SAJ_REQ_JITTER", "0.3"))


def _make_client() -> SajClient:
    """Resolve primary account from DB, falling back to env vars."""
    acct = accounts.get_primary()
    if acct:
        return SajClient(
            username=acct["username"],
            password=acct["password"],
            org_code=acct.get("org_code") or "OAhz",
        )
    user, pw = os.environ.get("SAJ_USER"), os.environ.get("SAJ_PASS")
    if user and pw:
        return SajClient(username=user, password=pw)
    raise RuntimeError("no primary SAJ account configured (add one at /accounts or set SAJ_USER/SAJ_PASS)")


def find_unmapped_customers() -> list[dict]:
    """Find customers in DB who have no device mappings in saj_customer_device_map."""
    sql = (
        "select c.customer_id, c.name "
        "from customer c "
        "where not exists ("
        "  select 1 from saj_customer_device_map m "
        "  where m.customer_id = c.customer_id"
        ") and c.name is not null and c.name <> '' "
        "order by c.customer_id"
    )
    res = pg.run(sql)
    return res.get("rows") or []


def _resolve_customer(customer: str | None, customer_id: str | None) -> dict:
    """Find customer row from DB by id or name."""
    customers = load_customers()
    if customer_id:
        matched = [c for c in customers if str(c.get("customer_id")) == str(customer_id)]
        if not matched:
            raise TargetNotFound(f"no customer found with id {customer_id!r}")
        return matched[0]
    if customer:
        matched = select_by_name(customers, "name", customer)
        if not matched:
            raise TargetNotFound(f"no customer found matching name {customer!r}")
        return matched[0]
    raise ValueError("must provide customer name or customer_id")


def _find_or_refresh_plants_for_customer(
    customer: dict,
    client: SajClient,
    refresh_catalog: bool = True,
) -> list[dict]:
    """Find plant(s) belonging to this customer, searching DB first and portal second."""
    cid = str(customer["customer_id"])
    cname = customer.get("name") or ""
    stored_plants = load_plants()

    # 1. Already linked in saj_plant?
    linked = [p for p in stored_plants if str(p.get("customer_id") or "") == cid]
    if linked:
        return linked

    # 2. Check stored plants for match by exact normalized name or leading words prefix
    matches = []
    c_norm = norm_name(cname)
    for p in stored_plants:
        if p.get("customer_id") is not None:
            continue
        p_name = p.get("plant_name") or ""
        if norm_name(p_name) == c_norm:
            matches.append(p)
        else:
            cand_id, _ = customer_for_plant(p_name, [customer])
            if cand_id == cid:
                matches.append(p)

    if matches:
        return matches

    # 3. If not found in catalog and refresh_catalog is True, check SAJ portal
    if refresh_catalog:
        portal = _portal_plants(client)
        _store_portal_plants(portal)
        refreshed_stored = load_plants()
        for p in refreshed_stored:
            if p.get("customer_id") is not None:
                continue
            p_name = p.get("plant_name") or ""
            if norm_name(p_name) == c_norm:
                matches.append(p)
            else:
                cand_id, _ = customer_for_plant(p_name, [customer])
                if cand_id == cid:
                    matches.append(p)

    return matches


def _link_and_fetch_customer_devices(
    customer: dict,
    plants: list[dict],
    client: SajClient,
    force: bool = True,
) -> dict:
    """Link customer to plants/devices and pull latest day data ONLY (days=1)."""
    cid = str(customer["customer_id"])
    cname = customer.get("name")

    linked_plants = []
    mapped_devices = []
    device_results = []
    rows_written_total = 0

    for p in plants:
        p_uid = str(p["plant_uid"])
        p_name = p.get("plant_name")

        # Link plant to customer if not linked
        if str(p.get("customer_id") or "") != cid:
            link_plants([(p_uid, cid)])
        linked_plants.append({"plant_uid": p_uid, "plant_name": p_name})

        # Discover devices for plant
        sns = fetcher.plant_sns(p_uid)
        if not sns:
            sns = [str(sn) for sn in client.plant_device_sns(p_uid) if sn]
            if sns:
                pg.upsert(
                    "saj_device",
                    ["device_sn", "plant_uid"],
                    [(sn, p_uid) for sn in sns],
                    "device_sn",
                    ["plant_uid"],
                )

        # Map devices to customer in saj_customer_device_map
        if sns:
            insert_device_maps([
                (cid, sn, p_uid, MATCH_METHOD, MATCH_CONFIDENCE, False)
                for sn in sns
            ])
            mapped_devices.extend(sns)

        # Fetch latest day data ONLY (strictly days=1)
        for i, sn in enumerate(sns):
            try:
                # days=1 pulls only today's 5-minute readings + daily portal energy
                res = fetcher.fetch_device(client, sn, days=1, force=force)
                rows = res.get("rows_written", 0)
                rows_written_total += rows
                device_results.append({
                    "device_sn": sn,
                    "plant_uid": p_uid,
                    "status": "ok",
                    "rows_written": rows,
                    "latest": res.get("latest"),
                })
            except Exception as e:
                device_results.append({
                    "device_sn": sn,
                    "plant_uid": p_uid,
                    "status": "error",
                    "error": str(e),
                })
            if i < len(sns) - 1:
                time.sleep(REQ_INTERVAL + random.uniform(0, JITTER))

    return {
        "customer_id": cid,
        "name": cname,
        "plants": linked_plants,
        "plant_count": len(linked_plants),
        "device_count": len(mapped_devices),
        "devices": mapped_devices,
        "rows_written": rows_written_total,
        "device_results": device_results,
    }


def sync_new_customer(
    customer: str | None = None,
    customer_id: str | None = None,
    client: SajClient | None = None,
    refresh_catalog: bool = True,
    force: bool = True,
) -> dict:
    """Sync a new customer to their device(s) and sync latest day data ONLY (days=1).

    If neither customer nor customer_id is provided, syncs all unmapped customers.
    """
    if not customer and not customer_id:
        return sync_unmapped_customers(client=client, refresh_catalog=refresh_catalog, force=force)

    client = client or _make_client()
    cust_row = _resolve_customer(customer, customer_id)
    plants = _find_or_refresh_plants_for_customer(cust_row, client, refresh_catalog=refresh_catalog)

    if not plants:
        return {
            "ok": False,
            "message": f"no plants found on portal or in catalog for customer {cust_row.get('name')!r} ({cust_row.get('customer_id')})",
            "customer": cust_row,
            "days_synced": 1,
        }

    detail = _link_and_fetch_customer_devices(cust_row, plants, client, force=force)
    return {
        "ok": True,
        "days_synced": 1,  # latest day data ONLY
        "customer": detail,
    }


def sync_unmapped_customers(
    client: SajClient | None = None,
    refresh_catalog: bool = True,
    force: bool = True,
) -> dict:
    """Find all unmapped customers in DB, link to their devices, and sync latest day data ONLY (days=1)."""
    client = client or _make_client()
    unmapped = find_unmapped_customers()
    if not unmapped:
        return {
            "ok": True,
            "message": "no unmapped customers found",
            "synced_count": 0,
            "customers": [],
            "days_synced": 1,
        }

    results = []
    total_rows = 0
    total_devices = 0

    for cust in unmapped:
        plants = _find_or_refresh_plants_for_customer(cust, client, refresh_catalog=refresh_catalog)
        if not plants:
            results.append({
                "customer_id": cust["customer_id"],
                "name": cust.get("name"),
                "status": "no_plants_found",
            })
            continue

        detail = _link_and_fetch_customer_devices(cust, plants, client, force=force)
        total_rows += detail["rows_written"]
        total_devices += detail["device_count"]
        results.append({
            "status": "synced",
            **detail,
        })

    return {
        "ok": True,
        "days_synced": 1,  # latest day data ONLY
        "unmapped_found": len(unmapped),
        "synced_count": sum(1 for r in results if r.get("status") == "synced"),
        "total_devices": total_devices,
        "total_rows_written": total_rows,
        "customers": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--customer", help="customer name to sync")
    parser.add_argument("--customer-id", help="customer id to sync")
    parser.add_argument("--all", action="store_true", help="sync all unmapped customers in the DB")
    parser.add_argument("--no-refresh", action="store_true", help="do not refresh plant catalog from SAJ portal")
    args = parser.parse_args()

    client = _make_client()
    if args.all or (not args.customer and not args.customer_id):
        res = sync_unmapped_customers(client=client, refresh_catalog=not args.no_refresh)
    else:
        res = sync_new_customer(customer=args.customer, customer_id=args.customer_id,
                                client=client, refresh_catalog=not args.no_refresh)
    print(res)


if __name__ == "__main__":
    main()

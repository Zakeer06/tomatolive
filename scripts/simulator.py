"""Load simulator for Tomato Live: 200 orders, 100 moving riders, and race/latency audit."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import random
import statistics
import sys
import time
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings
from app.utils.signatures import build_signature_header


def run_simulation(
    base_url: str,
    num_orders: int = 200,
    num_riders: int = 100,
    num_restaurants: int = 5,
    num_customers: int = 20,
    ping_interval: float = 5.0,
    rider_capacity: int = 3,
    webhook_secret: str = settings.PAYMENT_WEBHOOK_SECRET,
) -> dict:
    """Execute end-to-end load simulation against a running Tomato Live server."""
    client = httpx.Client(
        base_url=base_url,
        timeout=60.0,
        limits=httpx.Limits(max_connections=100, max_keepalive_connections=50),
    )
    try:
        return _run_simulation_with_client(
            client=client,
            num_orders=num_orders,
            num_riders=num_riders,
            num_restaurants=num_restaurants,
            num_customers=num_customers,
            ping_interval=ping_interval,
            rider_capacity=rider_capacity,
            webhook_secret=webhook_secret,
        )
    finally:
        client.close()


def _run_simulation_with_client(
    client: httpx.Client,
    num_orders: int,
    num_riders: int,
    num_restaurants: int,
    num_customers: int,
    ping_interval: float,
    rider_capacity: int,
    webhook_secret: str,
) -> dict:

    print(f"[1/6] Provisioning {num_riders} riders, {num_restaurants} restaurants, {num_customers} customers...")
    eval_resp = client.post(
        "/api/eval/actors",
        json={
            "riders": num_riders,
            "restaurants": num_restaurants,
            "customers": num_customers,
            "near": {"lat": 17.3850, "lng": 78.4867},
            "rider_capacity": rider_capacity,
        },
    )
    eval_resp.raise_for_status()
    actors = eval_resp.json()
    riders = actors["riders"]
    restaurants = actors["restaurants"]
    customers = actors["customers"]

    # Track initial positions for rider movement
    rider_positions = {
        r["id"]: [
            17.3850 + random.uniform(-0.02, 0.02),
            78.4867 + random.uniform(-0.02, 0.02),
        ]
        for r in riders
    }

    def send_rider_ping(rider_obj: dict) -> bool:
        rid = rider_obj["id"]
        pos = rider_positions[rid]
        pos[0] += random.uniform(-0.001, 0.001)
        pos[1] += random.uniform(-0.001, 0.001)
        resp = client.post(
            f"/api/riders/{rid}/location",
            headers={"Authorization": f"Bearer {rider_obj['token']}"},
            json={"lat": pos[0], "lng": pos[1]},
        )
        return resp.status_code == 200

    print("[2/6] Sending initial rider location pings...")
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(send_rider_ping, riders))

    print(f"[3/6] Placing {num_orders} orders and processing signed payment webhooks...")
    created_orders: list[dict] = []

    def place_and_pay(idx: int) -> dict | None:
        cust = customers[idx % len(customers)]
        rest = restaurants[idx % len(restaurants)]
        order_resp = client.post(
            "/api/orders",
            headers={
                "Authorization": f"Bearer {cust['token']}",
                "Idempotency-Key": f"sim-{uuid.uuid4()}",
            },
            json={
                "restaurant_id": rest["id"],
                "items": [{"name": "Tomato Signature Bowl", "quantity": 1}],
            },
        )
        if order_resp.status_code not in (200, 201):
            return None
        order_data = order_resp.json()

        payload = {
            "id": f"sim_pay_{uuid.uuid4()}",
            "type": "payment.succeeded",
            "data": {"order_id": order_data["id"], "amount": order_data["total"]},
        }
        raw_body = json.dumps(payload).encode("utf-8")
        sig = build_signature_header(webhook_secret, raw_body)
        wh_resp = client.post(
            "/api/payments/webhook",
            content=raw_body,
            headers={"Content-Type": "application/json", "X-Signature": sig},
        )
        if wh_resp.status_code != 200:
            return None
        return {"order": order_data, "restaurant": rest, "customer": cust}

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(place_and_pay, i) for i in range(num_orders)]
        for fut in as_completed(futures):
            res = fut.result()
            if res is not None:
                created_orders.append(res)

    print(f"[4/6] Triggering restaurant READY events for {len(created_orders)} orders...")
    ready_timestamps: dict[str, float] = {}

    def mark_ready(entry: dict) -> str | None:
        oid = entry["order"]["id"]
        rest_token = entry["restaurant"]["token"]
        t0 = time.perf_counter()
        resp = client.post(
            f"/api/orders/{oid}/status",
            headers={"Authorization": f"Bearer {rest_token}"},
            json={"status": "READY"},
        )
        if resp.status_code == 200:
            ready_timestamps[oid] = t0
            return oid
        return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(mark_ready, created_orders))

    print(f"[5/6] Simulating moving riders (ping interval {ping_interval}s) and accepting offers...")
    latencies: list[float] = []
    assigned_orders: dict[str, list[str]] = {}
    deadline = time.perf_counter() + max(15.0, ping_interval * 4)

    while len(assigned_orders) < len(ready_timestamps) and time.perf_counter() < deadline:
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(send_rider_ping, riders))

        def poll_and_accept(rider_obj: dict) -> None:
            rid = rider_obj["id"]
            headers = {"Authorization": f"Bearer {rider_obj['token']}"}
            offers_resp = client.get(f"/api/riders/{rid}/offers", headers=headers)
            if offers_resp.status_code != 200:
                return
            for offer in offers_resp.json().get("offers", []):
                acc = client.post(
                    f"/api/riders/{rid}/offers/{offer['offer_id']}/accept",
                    headers=headers,
                )
                if acc.status_code == 200:
                    oid = offer["order_id"]
                    assigned_orders.setdefault(oid, []).append(rid)
                    if oid in ready_timestamps:
                        latencies.append(time.perf_counter() - ready_timestamps[oid])

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(poll_and_accept, riders))

        if len(assigned_orders) < len(ready_timestamps):
            time.sleep(min(ping_interval, 1.0))

    duplicates = {oid: rids for oid, rids in assigned_orders.items() if len(rids) > 1}
    success_rate = (
        (len(assigned_orders) / len(ready_timestamps) * 100.0) if ready_timestamps else 0.0
    )
    avg_latency = statistics.mean(latencies) if latencies else 0.0
    p95_latency = (
        sorted(latencies)[int(0.95 * (len(latencies) - 1))] if latencies else 0.0
    )

    summary = {
        "orders_created": len(created_orders),
        "orders_ready": len(ready_timestamps),
        "orders_assigned": len(assigned_orders),
        "assignment_success_rate_pct": round(success_rate, 2),
        "duplicate_assignments": len(duplicates),
        "avg_dispatch_latency_sec": round(avg_latency, 3),
        "p95_dispatch_latency_sec": round(p95_latency, 3),
    }

    print("\n[6/6] === TOMATO LIVE SIMULATION REPORT ===")
    print(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Tomato Live load and dispatch simulator.")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--orders", type=int, default=200)
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--ping-interval", type=float, default=5.0)
    parser.add_argument("--capacity", type=int, default=3)
    args = parser.parse_args()

    run_simulation(
        base_url=args.base_url,
        num_orders=args.orders,
        num_riders=args.riders,
        ping_interval=args.ping_interval,
        rider_capacity=args.capacity,
    )

"""Concurrency and race-condition tests for rider offer acceptance and capacity."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import uuid

from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.main import app
import app.database as db_module
from app.models.offer import RiderAssignment, RiderOffer
from app.models.order import Order
from app.models.rider import Rider
from tests.conftest import create_eval_actors, pay_order_via_webhook


def test_100_concurrent_riders_accepting_same_order(client, db_session):
    """Simulate 100 concurrent riders racing to accept offers for a single order."""
    actors = create_eval_actors(client, riders=100, restaurants=1, customers=1, rider_capacity=2)
    rest = actors["restaurants"][0]
    cust = actors["customers"][0]

    order = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": "race-100"},
        json={
            "restaurant_id": rest["id"],
            "items": [{"name": "Tomato Signature Bowl", "quantity": 1}],
        },
    ).json()
    pay_order_via_webhook(client, order["id"], order["total"])
    client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "READY"},
    )

    order_uuid = uuid.UUID(order["id"])
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=30)

    # Ensure every one of the 100 riders holds a PENDING offer for the same order
    existing_offer_riders = {
        row[0]
        for row in db_session.query(RiderOffer.rider_id)
        .filter(RiderOffer.order_id == order_uuid, RiderOffer.status == "PENDING")
        .all()
    }
    for rider in actors["riders"]:
        rid = uuid.UUID(rider["id"])
        if rid not in existing_offer_riders:
            db_session.add(
                RiderOffer(
                    order_id=order_uuid,
                    rider_id=rid,
                    status="PENDING",
                    expires_at=expires_at,
                )
            )
    db_session.commit()

    offers_by_rider = {
        str(o.rider_id): str(o.id)
        for o in db_session.query(RiderOffer)
        .filter(RiderOffer.order_id == order_uuid, RiderOffer.status == "PENDING")
        .all()
    }
    assert len(offers_by_rider) == 100

    def attempt_accept(rider_obj: dict) -> int:
        rid = rider_obj["id"]
        offer_id = offers_by_rider[rid]
        with TestClient(app) as thread_client:
            resp = thread_client.post(
                f"/api/riders/{rid}/offers/{offer_id}/accept",
                headers={"Authorization": f"Bearer {rider_obj['token']}"},
            )
            return resp.status_code

    statuses: list[int] = []
    with ThreadPoolExecutor(max_workers=25) as pool:
        futures = [pool.submit(attempt_accept, r) for r in actors["riders"]]
        for fut in as_completed(futures):
            statuses.append(fut.result())

    assert statuses.count(200) == 1
    assert statuses.count(409) == 99

    db_session.expire_all()
    assignments = (
        db_session.query(RiderAssignment)
        .filter(RiderAssignment.order_id == order_uuid)
        .all()
    )
    assert len(assignments) == 1
    order_row = db_session.get(Order, order_uuid)
    assert order_row.rider_id == assignments[0].rider_id


def test_parallel_accept_same_rider_respects_capacity(client, db_session):
    """A single rider with capacity=1 racing to accept 5 orders only receives 1 assignment."""
    actors = create_eval_actors(client, riders=1, restaurants=1, customers=1, rider_capacity=1)
    rider = actors["riders"][0]
    rest = actors["restaurants"][0]
    cust = actors["customers"][0]

    offer_ids: list[str] = []
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=30)

    for i in range(5):
        order = client.post(
            "/api/orders",
            headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": f"cap-race-{i}"},
            json={
                "restaurant_id": rest["id"],
                "items": [{"name": "Tomato Signature Bowl", "quantity": 1}],
            },
        ).json()
        pay_order_via_webhook(client, order["id"], order["total"])
        client.post(
            f"/api/orders/{order['id']}/status",
            headers={"Authorization": f"Bearer {rest['token']}"},
            json={"status": "READY"},
        )
        offer = (
            db_session.query(RiderOffer)
            .filter(
                RiderOffer.order_id == uuid.UUID(order["id"]),
                RiderOffer.rider_id == uuid.UUID(rider["id"]),
            )
            .first()
        )
        if offer is None:
            offer = RiderOffer(
                order_id=uuid.UUID(order["id"]),
                rider_id=uuid.UUID(rider["id"]),
                status="PENDING",
                expires_at=expires_at,
            )
            db_session.add(offer)
            db_session.commit()
        offer_ids.append(str(offer.id))

    def accept_one(oid: str) -> int:
        with TestClient(app) as tc:
            r = tc.post(
                f"/api/riders/{rider['id']}/offers/{oid}/accept",
                headers={"Authorization": f"Bearer {rider['token']}"},
            )
            return r.status_code

    results: list[int] = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        for res in pool.map(accept_one, offer_ids):
            results.append(res)

    assert results.count(200) == 1
    assert results.count(409) == 4
    db_session.expire_all()
    rider_row = db_session.get(Rider, uuid.UUID(rider["id"]))
    assert rider_row.active_orders_count == 1

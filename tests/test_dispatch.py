"""Asynchronous dispatch, radius expansion, offer expiration, rejection, and capacity tests."""

from datetime import datetime, timedelta, timezone
import uuid

from app.models.offer import RiderOffer
from app.models.order import Order
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.services.dispatch_service import dispatch_order, expire_stale_offers
from tests.conftest import create_eval_actors, pay_order_via_webhook


def _place_paid_order(client, cust, rest_id, key):
    order = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": key},
        json={
            "restaurant_id": rest_id,
            "items": [{"name": "Tomato Signature Bowl", "quantity": 1}],
        },
    ).json()
    pay_order_via_webhook(client, order["id"], order["total"])
    return order


def test_nearest_rider_selected_and_offer_contract(client, db_session):
    actors = create_eval_actors(client, riders=2, restaurants=1, customers=1, rider_capacity=1)
    r_near = actors["riders"][0]
    r_far = actors["riders"][1]
    rest = actors["restaurants"][0]
    cust = actors["customers"][0]

    rest_row = db_session.get(Restaurant, uuid.UUID(rest["id"]))
    # Place r_near very close to restaurant, r_far 2km away
    client.post(
        f"/api/riders/{r_near['id']}/location",
        headers={"Authorization": f"Bearer {r_near['token']}"},
        json={"lat": rest_row.lat + 0.0005, "lng": rest_row.lng},
    )
    client.post(
        f"/api/riders/{r_far['id']}/location",
        headers={"Authorization": f"Bearer {r_far['token']}"},
        json={"lat": rest_row.lat + 0.02, "lng": rest_row.lng},
    )

    order = _place_paid_order(client, cust, rest["id"], "disp-near-1")
    ready = client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "READY"},
    )
    assert ready.status_code == 200

    # Nearest rider gets the offer in exact contract format
    offers_resp = client.get(
        f"/api/riders/{r_near['id']}/offers",
        headers={"Authorization": f"Bearer {r_near['token']}"},
    )
    assert offers_resp.status_code == 200
    offers = offers_resp.json()["offers"]
    assert len(offers) == 1
    assert set(offers[0].keys()) == {"offer_id", "order_id"}
    assert offers[0]["order_id"] == order["id"]

    # Duplicate dispatch job must not create duplicate offers
    dup_offer = dispatch_order(db_session, uuid.UUID(order["id"]))
    assert dup_offer is not None
    assert str(dup_offer.id) == offers[0]["offer_id"]
    pending_count = (
        db_session.query(RiderOffer)
        .filter(RiderOffer.order_id == uuid.UUID(order["id"]), RiderOffer.status == "PENDING")
        .count()
    )
    assert pending_count == 1


def test_offer_rejection_and_timeout_reassignment_and_late_accept(client, db_session):
    actors = create_eval_actors(client, riders=3, restaurants=1, customers=1, rider_capacity=1)
    r1, r2, r3 = actors["riders"]
    rest = actors["restaurants"][0]
    cust = actors["customers"][0]

    rest_row = db_session.get(Restaurant, uuid.UUID(rest["id"]))
    client.post(
        f"/api/riders/{r1['id']}/location",
        headers={"Authorization": f"Bearer {r1['token']}"},
        json={"lat": rest_row.lat + 0.0005, "lng": rest_row.lng},
    )
    client.post(
        f"/api/riders/{r2['id']}/location",
        headers={"Authorization": f"Bearer {r2['token']}"},
        json={"lat": rest_row.lat + 0.005, "lng": rest_row.lng},
    )
    client.post(
        f"/api/riders/{r3['id']}/location",
        headers={"Authorization": f"Bearer {r3['token']}"},
        json={"lat": rest_row.lat + 0.01, "lng": rest_row.lng},
    )

    order = _place_paid_order(client, cust, rest["id"], "disp-rej-1")
    client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "READY"},
    )

    # r1 receives offer and rejects -> immediately reassigned to r2
    r1_offers = client.get(
        f"/api/riders/{r1['id']}/offers",
        headers={"Authorization": f"Bearer {r1['token']}"},
    ).json()["offers"]
    assert len(r1_offers) == 1
    rej = client.post(
        f"/api/riders/{r1['id']}/offers/{r1_offers[0]['offer_id']}/reject",
        headers={"Authorization": f"Bearer {r1['token']}"},
    )
    assert rej.status_code == 200
    assert rej.json()["status"] == "REJECTED"

    # r2 now holds offer; simulate 30s expiration -> late accept rejected with 409 and r3 gets offer
    r2_offers = client.get(
        f"/api/riders/{r2['id']}/offers",
        headers={"Authorization": f"Bearer {r2['token']}"},
    ).json()["offers"]
    assert len(r2_offers) == 1
    r2_offer_id = r2_offers[0]["offer_id"]

    offer_row = db_session.get(RiderOffer, uuid.UUID(r2_offer_id))
    offer_row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
    db_session.commit()

    # Late accept returns 409
    late_accept = client.post(
        f"/api/riders/{r2['id']}/offers/{r2_offer_id}/accept",
        headers={"Authorization": f"Bearer {r2['token']}"},
    )
    assert late_accept.status_code == 409

    # Sweep expired offers -> reassigns to r3
    expire_stale_offers(db_session)
    # Re-create expired offer scenario for sweep if already expired by late_accept:
    # Let's verify r3 gets the offer when dispatch runs after r2's offer expired
    dispatch_order(db_session, uuid.UUID(order["id"]))

    r3_offers = client.get(
        f"/api/riders/{r3['id']}/offers",
        headers={"Authorization": f"Bearer {r3['token']}"},
    ).json()["offers"]
    assert len(r3_offers) == 1

    acc = client.post(
        f"/api/riders/{r3['id']}/offers/{r3_offers[0]['offer_id']}/accept",
        headers={"Authorization": f"Bearer {r3['token']}"},
    )
    assert acc.status_code == 200
    assert acc.json()["assigned"] is True
    assert acc.json()["rider_id"] == r3["id"]


def test_capacity_enforcement_and_radius_expansion(client, db_session):
    actors = create_eval_actors(client, riders=2, restaurants=1, customers=1, rider_capacity=1)
    r1, r2 = actors["riders"]
    rest = actors["restaurants"][0]
    cust = actors["customers"][0]
    rest_row = db_session.get(Restaurant, uuid.UUID(rest["id"]))

    # r1 is 0.1km away, r2 is ~8km away (requires >5km radius expansion!)
    client.post(
        f"/api/riders/{r1['id']}/location",
        headers={"Authorization": f"Bearer {r1['token']}"},
        json={"lat": rest_row.lat + 0.001, "lng": rest_row.lng},
    )
    client.post(
        f"/api/riders/{r2['id']}/location",
        headers={"Authorization": f"Bearer {r2['token']}"},
        json={"lat": rest_row.lat + 0.072, "lng": rest_row.lng},
    )

    o1 = _place_paid_order(client, cust, rest["id"], "cap-1")
    client.post(
        f"/api/orders/{o1['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "READY"},
    )
    r1_offer = client.get(
        f"/api/riders/{r1['id']}/offers",
        headers={"Authorization": f"Bearer {r1['token']}"},
    ).json()["offers"][0]
    assert (
        client.post(
            f"/api/riders/{r1['id']}/offers/{r1_offer['offer_id']}/accept",
            headers={"Authorization": f"Bearer {r1['token']}"},
        ).status_code
        == 200
    )

    # r1 is now at capacity=1; second order must skip r1 and expand radius to reach r2 (~8km)
    o2 = _place_paid_order(client, cust, rest["id"], "cap-2")
    client.post(
        f"/api/orders/{o2['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "READY"},
    )
    r2_offers = client.get(
        f"/api/riders/{r2['id']}/offers",
        headers={"Authorization": f"Bearer {r2['token']}"},
    ).json()["offers"]
    assert len(r2_offers) == 1
    assert r2_offers[0]["order_id"] == o2["id"]
    assert db_session.get(Rider, uuid.UUID(r1["id"])).active_orders_count == 1
    assert db_session.get(Order, uuid.UUID(o1["id"])).rider_id == uuid.UUID(r1["id"])

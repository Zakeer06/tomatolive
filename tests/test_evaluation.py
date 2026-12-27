"""Automated evaluation contract and end-to-end flow tests."""

from app.config import settings
from tests.conftest import create_eval_actors, pay_order_via_webhook


def test_eval_endpoint_disabled_returns_404(client):
    settings.ENABLE_EVAL_ENDPOINTS = False
    resp = client.post(
        "/api/eval/actors",
        json={
            "riders": 2,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 17.3850, "lng": 78.4867},
            "rider_capacity": 2,
        },
    )
    assert resp.status_code == 404


def test_full_end_to_end_evaluation_contract(client):
    actors = create_eval_actors(
        client,
        riders=5,
        restaurants=1,
        customers=1,
        lat=17.3850,
        lng=78.4867,
        rider_capacity=2,
    )
    assert len(actors["riders"]) == 5
    assert all("capacity" in r and r["capacity"] == 2 for r in actors["riders"])
    assert len(actors["restaurants"]) == 1
    assert len(actors["customers"]) == 1

    cust = actors["customers"][0]
    rest = actors["restaurants"][0]

    # Place order
    order_resp = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": "eval-e2e-1"},
        json={
            "restaurant_id": rest["id"],
            "items": [{"name": "Tomato Signature Bowl", "quantity": 1}],
        },
    )
    assert order_resp.status_code == 201
    order = order_resp.json()
    assert {"id", "status", "total"}.issubset(order.keys())

    # Pay via webhook
    wh = pay_order_via_webhook(client, order["id"], order["total"])
    assert wh["status_code"] == 200
    assert wh["json"]["order_status"] == "ACCEPTED"

    # Restaurant marks READY -> async dispatch creates offer
    ready = client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "READY"},
    )
    assert ready.status_code == 200

    # Find which rider received the offer
    assigned_rider = None
    assigned_offer_id = None
    for r in actors["riders"]:
        offers = client.get(
            f"/api/riders/{r['id']}/offers",
            headers={"Authorization": f"Bearer {r['token']}"},
        ).json()["offers"]
        if offers:
            assigned_rider = r
            assigned_offer_id = offers[0]["offer_id"]
            break

    assert assigned_rider is not None
    assert assigned_offer_id is not None

    # Accept, pick up, deliver
    acc = client.post(
        f"/api/riders/{assigned_rider['id']}/offers/{assigned_offer_id}/accept",
        headers={"Authorization": f"Bearer {assigned_rider['token']}"},
    )
    assert acc.status_code == 200
    assert acc.json()["assigned"] is True

    picked = client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {assigned_rider['token']}"},
        json={"status": "PICKED_UP"},
    )
    assert picked.status_code == 200
    assert picked.json()["status"] == "PICKED_UP"

    delivered = client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {assigned_rider['token']}"},
        json={"status": "DELIVERED"},
    )
    assert delivered.status_code == 200
    assert delivered.json()["status"] == "DELIVERED"
    assert delivered.json()["eta_minutes"] == 0

"""AI customer support tool lookup and delay classification tests."""

import uuid

from app.models.order import Order
from app.services.support_service import calculate_order_delay
from tests.conftest import create_eval_actors, pay_order_via_webhook


def test_support_real_order_lookup_and_delay_classification(client, db_session):
    actors = create_eval_actors(client, riders=1, restaurants=1, customers=1)
    cust = actors["customers"][0]
    rest = actors["restaurants"][0]
    rider = actors["riders"][0]

    order = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": "sup-1"},
        json={
            "restaurant_id": rest["id"],
            "items": [{"name": "Tomato Signature Bowl", "quantity": 1}],
        },
    ).json()

    # 1. Unpaid PLACED -> PAYMENT_DELAY
    resp_placed = client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {cust['token']}"},
        json={"question": "Why is my order late?", "order_id": order["id"]},
    )
    assert resp_placed.status_code == 200
    assert resp_placed.json()["status"] == "PLACED"
    assert resp_placed.json()["delay_reason"] == "PAYMENT_DELAY"
    assert resp_placed.json()["source"] == "database"

    # 2. Paid ACCEPTED -> RESTAURANT_PREPARATION_DELAY
    pay_order_via_webhook(client, order["id"], order["total"])
    resp_acc = client.post(
        "/api/support/ask",
        json={"question": "What is the current order status?", "order_id": order["id"]},
    )
    assert resp_acc.status_code == 200
    assert resp_acc.json()["status"] == "ACCEPTED"
    assert resp_acc.json()["delay_reason"] == "RESTAURANT_PREPARATION_DELAY"

    # 3. READY without rider -> RIDER_ASSIGNMENT_DELAY
    order_row = db_session.get(Order, uuid.UUID(order["id"]))
    order_row.status = "READY"
    db_session.commit()
    delay_ready = calculate_order_delay(db_session, order["id"])
    assert delay_ready["classification"] == "RIDER_ASSIGNMENT_DELAY"

    # 4. PICKED_UP with rider -> RIDER_TRAVEL_DELAY and rider location
    order_row.rider_id = uuid.UUID(rider["id"])
    order_row.status = "PICKED_UP"
    db_session.commit()
    resp_rider = client.post(
        "/api/support/ask",
        json={"question": "Where is my delivery rider?", "order_id": order["id"]},
    )
    assert resp_rider.status_code == 200
    assert resp_rider.json()["status"] == "PICKED_UP"
    assert resp_rider.json()["delay_reason"] == "RIDER_TRAVEL_DELAY"
    assert "rider" in resp_rider.json()["answer"].lower()


def test_support_unknown_and_missing_order_id_never_invent_status(client):
    missing_resp = client.post(
        "/api/support/ask",
        json={"question": "Where is my order?"},
    )
    assert missing_resp.status_code == 200
    assert missing_resp.json()["status"] is None
    assert missing_resp.json()["eta_minutes"] is None

    unknown_resp = client.post(
        "/api/support/ask",
        json={"question": "Where is my order?", "order_id": str(uuid.uuid4())},
    )
    assert unknown_resp.status_code == 404

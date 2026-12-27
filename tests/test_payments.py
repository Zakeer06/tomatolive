"""Signed payment webhook tests covering security, idempotency, and validation."""

import json
import time
import uuid

from app.config import settings
from app.utils.signatures import build_signature_header
from tests.conftest import create_eval_actors


def _create_order(client):
    actors = create_eval_actors(client, riders=1, restaurants=1, customers=1)
    cust = actors["customers"][0]
    rest = actors["restaurants"][0]
    order = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": f"pay-{uuid.uuid4()}"},
        json={
            "restaurant_id": rest["id"],
            "items": [{"name": "Tomato Signature Bowl", "quantity": 1}],
        },
    ).json()
    return order, cust


def test_valid_webhook_and_idempotent_duplicate(client):
    order, cust = _create_order(client)
    event_id = f"evt_{uuid.uuid4()}"
    payload = {
        "id": event_id,
        "type": "payment.succeeded",
        "data": {"order_id": order["id"], "amount": order["total"]},
    }
    raw_body = json.dumps(payload).encode("utf-8")
    sig = build_signature_header(settings.PAYMENT_WEBHOOK_SECRET, raw_body)

    first = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert first.status_code == 200
    assert first.json()["payment_status"] == "SUCCEEDED"
    assert first.json()["order_status"] == "ACCEPTED"
    assert first.json()["duplicate"] is False

    # Replay same webhook event ID -> idempotent
    dup = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert dup.status_code == 200
    assert dup.json()["duplicate"] is True

    fetched = client.get(
        f"/api/orders/{order['id']}",
        headers={"Authorization": f"Bearer {cust['token']}"},
    ).json()
    assert fetched["status"] == "ACCEPTED"


def test_missing_invalid_and_expired_signatures_rejected(client):
    order, _ = _create_order(client)
    payload = {
        "id": f"evt_{uuid.uuid4()}",
        "type": "payment.succeeded",
        "data": {"order_id": order["id"], "amount": order["total"]},
    }
    raw_body = json.dumps(payload).encode("utf-8")

    # Missing signature
    missing = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json"},
    )
    assert missing.status_code == 401

    # Forged signature
    forged = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Signature": f"t={int(time.time())},v1={'0' * 64}",
        },
    )
    assert forged.status_code == 401

    # Expired timestamp (> 300s tolerance)
    old_ts = int(time.time()) - 1000
    expired_sig = build_signature_header(
        settings.PAYMENT_WEBHOOK_SECRET, raw_body, timestamp=old_ts
    )
    expired = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": expired_sig},
    )
    assert expired.status_code == 401


def test_wrong_amount_and_nonexistent_order_rejected(client):
    order, cust = _create_order(client)

    wrong_payload = {
        "id": f"evt_{uuid.uuid4()}",
        "type": "payment.succeeded",
        "data": {"order_id": order["id"], "amount": 1.00},
    }
    raw_wrong = json.dumps(wrong_payload).encode("utf-8")
    sig_wrong = build_signature_header(settings.PAYMENT_WEBHOOK_SECRET, raw_wrong)
    resp_wrong = client.post(
        "/api/payments/webhook",
        content=raw_wrong,
        headers={"Content-Type": "application/json", "X-Signature": sig_wrong},
    )
    assert resp_wrong.status_code == 400
    assert resp_wrong.json()["error"]["code"] == "PAYMENT_AMOUNT_MISMATCH"

    # Order must still be PLACED and unpaid
    fetched = client.get(
        f"/api/orders/{order['id']}",
        headers={"Authorization": f"Bearer {cust['token']}"},
    ).json()
    assert fetched["status"] == "PLACED"
    assert fetched["payment_status"] == "PENDING"

    # Nonexistent order
    missing_payload = {
        "id": f"evt_{uuid.uuid4()}",
        "type": "payment.succeeded",
        "data": {"order_id": str(uuid.uuid4()), "amount": 250.00},
    }
    raw_missing = json.dumps(missing_payload).encode("utf-8")
    sig_missing = build_signature_header(settings.PAYMENT_WEBHOOK_SECRET, raw_missing)
    resp_missing = client.post(
        "/api/payments/webhook",
        content=raw_missing,
        headers={"Content-Type": "application/json", "X-Signature": sig_missing},
    )
    assert resp_missing.status_code == 404

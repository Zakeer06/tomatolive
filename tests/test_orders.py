"""Order creation, idempotency, state machine, and cancellation tests."""

from tests.conftest import create_eval_actors, pay_order_via_webhook


def test_order_creation_and_idempotency(client):
    actors = create_eval_actors(client, riders=1, restaurants=1, customers=1)
    cust = actors["customers"][0]
    rest = actors["restaurants"][0]

    # Missing Idempotency-Key fails
    no_key = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust['token']}"},
        json={
            "restaurant_id": rest["id"],
            "items": [{"name": "Tomato Signature Bowl", "quantity": 2}],
        },
    )
    assert no_key.status_code == 400

    # First creation succeeds with server-calculated total (2 * 250 = 500)
    headers = {
        "Authorization": f"Bearer {cust['token']}",
        "Idempotency-Key": "order-key-001",
    }
    first = client.post(
        "/api/orders",
        headers=headers,
        json={
            "restaurant_id": rest["id"],
            "items": [{"name": "Tomato Signature Bowl", "quantity": 2}],
        },
    )
    assert first.status_code == 201
    first_data = first.json()
    assert first_data["status"] == "PLACED"
    assert first_data["total"] == 500.00
    assert first_data["payment_status"] == "PENDING"

    # Duplicate idempotency key returns original order without duplicating
    second = client.post(
        "/api/orders",
        headers=headers,
        json={
            "restaurant_id": rest["id"],
            "items": [{"name": "Tomato Signature Bowl", "quantity": 2}],
        },
    )
    assert second.status_code in (200, 201)
    assert second.json()["id"] == first_data["id"]

    # Same key with different payload returns 409
    mismatch = client.post(
        "/api/orders",
        headers=headers,
        json={
            "restaurant_id": rest["id"],
            "items": [{"name": "Tomato Signature Bowl", "quantity": 3}],
        },
    )
    assert mismatch.status_code == 409


def test_unpaid_order_cannot_become_accepted_and_illegal_transitions(client):
    actors = create_eval_actors(client, riders=1, restaurants=1, customers=1)
    cust = actors["customers"][0]
    rest = actors["restaurants"][0]

    order = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": "unpaid-1"},
        json={
            "restaurant_id": rest["id"],
            "items": [{"name": "Tomato Signature Bowl", "quantity": 1}],
        },
    ).json()

    # Restaurant tries to accept unpaid order -> 409
    unpaid_accept = client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "ACCEPTED"},
    )
    assert unpaid_accept.status_code == 409
    assert unpaid_accept.json()["error"]["code"] == "PAYMENT_REQUIRED"

    # Illegal skip PLACED -> READY -> 409
    illegal = client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "READY"},
    )
    assert illegal.status_code == 409

    # Pay order -> transitions to ACCEPTED
    wh = pay_order_via_webhook(client, order["id"], order["total"])
    assert wh["status_code"] == 200
    assert wh["json"]["order_status"] == "ACCEPTED"

    fetched = client.get(
        f"/api/orders/{order['id']}",
        headers={"Authorization": f"Bearer {cust['token']}"},
    )
    assert fetched.status_code == 200
    assert fetched.json()["id"] == order["id"]
    assert fetched.json()["status"] == "ACCEPTED"
    assert fetched.json()["total"] == 250.00


def test_cancellation_rules_for_customer_restaurant_and_admin(client):
    actors = create_eval_actors(client, riders=1, restaurants=1, customers=1)
    cust = actors["customers"][0]
    rest = actors["restaurants"][0]

    admin_reg = client.post(
        "/api/auth/register",
        json={
            "email": "admin_cancel@tomato.live",
            "password": "AdminPassword123!",
            "full_name": "Admin",
            "role": "ADMIN",
        },
    ).json()

    # 1. Customer cancels before acceptance -> succeeds
    o1 = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": "cancel-1"},
        json={
            "restaurant_id": rest["id"],
            "items": [{"name": "Tomato Signature Bowl", "quantity": 1}],
        },
    ).json()
    c1 = client.post(
        f"/api/orders/{o1['id']}/status",
        headers={"Authorization": f"Bearer {cust['token']}"},
        json={"status": "CANCELLED"},
    )
    assert c1.status_code == 200
    assert c1.json()["status"] == "CANCELLED"

    # 2. Paid/ACCEPTED order: customer cannot cancel (409), restaurant requires reason (400 -> 200)
    o2 = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": "cancel-2"},
        json={
            "restaurant_id": rest["id"],
            "items": [{"name": "Tomato Signature Bowl", "quantity": 1}],
        },
    ).json()
    pay_order_via_webhook(client, o2["id"], o2["total"])

    cust_after = client.post(
        f"/api/orders/{o2['id']}/status",
        headers={"Authorization": f"Bearer {cust['token']}"},
        json={"status": "CANCELLED"},
    )
    assert cust_after.status_code == 409

    rest_no_reason = client.post(
        f"/api/orders/{o2['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "CANCELLED"},
    )
    assert rest_no_reason.status_code == 400

    rest_cancel = client.post(
        f"/api/orders/{o2['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "CANCELLED", "reason": "Kitchen closed due to power outage"},
    )
    assert rest_cancel.status_code == 200
    assert rest_cancel.json()["status"] == "CANCELLED"

    # 3. Admin cancels READY order, and delivered order cannot be cancelled
    o3 = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": "cancel-3"},
        json={
            "restaurant_id": rest["id"],
            "items": [{"name": "Tomato Signature Bowl", "quantity": 1}],
        },
    ).json()
    pay_order_via_webhook(client, o3["id"], o3["total"])
    client.post(
        f"/api/orders/{o3['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "READY"},
    )
    rest_after_ready = client.post(
        f"/api/orders/{o3['id']}/status",
        headers={"Authorization": f"Bearer {rest['token']}"},
        json={"status": "CANCELLED", "reason": "Too late"},
    )
    assert rest_after_ready.status_code == 409

    admin_cancel = client.post(
        f"/api/orders/{o3['id']}/status",
        headers={"Authorization": f"Bearer {admin_reg['access_token']}"},
        json={"status": "CANCELLED", "reason": "Customer requested admin cancellation"},
    )
    assert admin_cancel.status_code == 200
    assert admin_cancel.json()["status"] == "CANCELLED"

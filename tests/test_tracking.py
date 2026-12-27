"""Real-time SSE tracking, Pub/Sub event delivery, and coordinate-based ETA tests."""

import asyncio
import json
import uuid

from app.services.tracking_service import publish_tracking_event, stream_order_events
from tests.conftest import create_eval_actors, pay_order_via_webhook


def test_sse_unauthorized_customer_rejected(client):
    actors = create_eval_actors(client, riders=1, restaurants=1, customers=2)
    c1, c2 = actors["customers"]
    rest = actors["restaurants"][0]

    order = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {c1['token']}", "Idempotency-Key": "sse-auth-1"},
        json={
            "restaurant_id": rest["id"],
            "items": [{"name": "Tomato Signature Bowl", "quantity": 1}],
        },
    ).json()

    forbidden = client.get(
        f"/api/orders/{order['id']}/track",
        headers={"Authorization": f"Bearer {c2['token']}"},
    )
    assert forbidden.status_code == 403


def test_sse_endpoint_streams_initial_state_and_eta(client):
    actors = create_eval_actors(client, riders=1, restaurants=1, customers=1)
    cust = actors["customers"][0]
    rest = actors["restaurants"][0]
    rider = actors["riders"][0]

    order = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust['token']}", "Idempotency-Key": "sse-stream-1"},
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
    offer = client.get(
        f"/api/riders/{rider['id']}/offers",
        headers={"Authorization": f"Bearer {rider['token']}"},
    ).json()["offers"][0]
    client.post(
        f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept",
        headers={"Authorization": f"Bearer {rider['token']}"},
    )
    client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rider['token']}"},
        json={"status": "PICKED_UP"},
    )
    client.post(
        f"/api/orders/{order['id']}/status",
        headers={"Authorization": f"Bearer {rider['token']}"},
        json={"status": "DELIVERED"},
    )

    with client.stream(
        "GET",
        f"/api/orders/{order['id']}/track",
        headers={"Authorization": f"Bearer {cust['token']}"},
    ) as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())
        assert "event: order_status" in body
        assert '"status": "DELIVERED"' in body
        assert "event: eta_update" in body


def test_sse_live_pubsub_events_for_status_and_location(test_env):
    order_id = str(uuid.uuid4())

    async def collect():
        gen = stream_order_events(
            order_id=order_id,
            initial_status="READY",
            initial_eta=12,
            heartbeat_seconds=30.0,
        )
        chunks = []
        # Initial order_status + eta_update
        chunks.append(await gen.__anext__())
        chunks.append(await gen.__anext__())

        async def emit_later():
            await asyncio.sleep(0.1)
            publish_tracking_event(order_id, "rider_location", {"lat": 17.39, "lng": 78.49})
            publish_tracking_event(order_id, "order_status", {"order_id": order_id, "status": "DELIVERED"})

        task = asyncio.create_task(emit_later())
        async for chunk in gen:
            chunks.append(chunk)
        await task
        return "".join(chunks)

    stream_text = asyncio.run(collect())
    assert "event: rider_location" in stream_text
    assert json.dumps({"lat": 17.39, "lng": 78.49}) in stream_text
    assert "event: order_status" in stream_text
    assert '"status": "DELIVERED"' in stream_text

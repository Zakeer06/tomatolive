"""Real-time order tracking event publisher and SSE stream helper."""

import asyncio
import json
import logging
from typing import Any, AsyncGenerator

from app.database import get_async_redis_client, get_redis_client

logger = logging.getLogger(__name__)


def tracking_channel(order_id: str) -> str:
    """Redis Pub/Sub channel name for an order."""
    return f"order_tracking:{order_id}"


def publish_tracking_event(order_id: str, event_type: str, data: dict[str, Any]) -> None:
    """Publish a structured tracking event to Redis Pub/Sub."""
    payload = json.dumps({"event": event_type, "data": data})
    try:
        redis_client = get_redis_client()
        redis_client.publish(tracking_channel(order_id), payload)
    except Exception as exc:
        logger.warning("Failed to publish tracking event for order %s: %s", order_id, exc)


def format_sse(event: str, data: dict[str, Any]) -> str:
    """Format an event and JSON payload according to the SSE protocol."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def stream_order_events(
    order_id: str,
    initial_status: str,
    initial_eta: int | None,
    rider_coords: tuple[float, float] | None = None,
    heartbeat_seconds: float = 15.0,
) -> AsyncGenerator[str, None]:
    """Subscribe to Redis Pub/Sub and yield Server-Sent Events for an order."""
    yield format_sse(
        "order_status",
        {"order_id": order_id, "status": initial_status},
    )
    if rider_coords is not None:
        yield format_sse(
            "rider_location",
            {"lat": rider_coords[0], "lng": rider_coords[1]},
        )
    if initial_eta is not None:
        yield format_sse("eta_update", {"eta_minutes": initial_eta})

    if initial_status in ("DELIVERED", "CANCELLED"):
        return

    redis_async = get_async_redis_client()
    pubsub = redis_async.pubsub()
    channel = tracking_channel(order_id)
    await pubsub.subscribe(channel)

    try:
        loop = asyncio.get_running_loop()
        last_heartbeat = loop.time()

        while True:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if message and message.get("data"):
                raw_data = message["data"]
                if isinstance(raw_data, bytes):
                    raw_data = raw_data.decode("utf-8")
                try:
                    parsed = json.loads(raw_data)
                    ev_name = parsed.get("event", "message")
                    ev_data = parsed.get("data", {})
                except json.JSONDecodeError:
                    ev_name = "message"
                    ev_data = {"raw": str(raw_data)}

                yield format_sse(ev_name, ev_data)

                if ev_name == "order_status" and ev_data.get("status") in (
                    "DELIVERED",
                    "CANCELLED",
                ):
                    break

            now = loop.time()
            if now - last_heartbeat >= heartbeat_seconds:
                yield format_sse("heartbeat", {"order_id": order_id})
                last_heartbeat = now

            await asyncio.sleep(0.05)
    except asyncio.CancelledError:
        logger.debug("SSE client disconnected for order %s", order_id)
        raise
    finally:
        try:
            await pubsub.unsubscribe(channel)
            if hasattr(pubsub, "aclose"):
                await pubsub.aclose()
            else:
                await pubsub.close()
        except Exception:
            pass

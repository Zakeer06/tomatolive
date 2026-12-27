"""Server-Sent Events (SSE) real-time order tracking endpoint."""

import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenError, NotFoundError
from app.core.permissions import UserRole
from app.database import get_db
from app.dependencies import AuthContext, require_roles
from app.models.order import Order
from app.services.location_service import get_rider_latest_coords
from app.services.tracking_service import stream_order_events

router = APIRouter(prefix="/api/orders", tags=["Tracking"])


@router.get("/{order_id}/track")
async def track_order(
    order_id: uuid.UUID,
    request: Request,
    auth: AuthContext = Depends(require_roles(UserRole.CUSTOMER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Stream real-time order status, rider location, and ETA updates via SSE."""
    order = db.get(Order, order_id)
    if order is None:
        raise NotFoundError("Order not found", code="ORDER_NOT_FOUND")

    if auth.role == UserRole.CUSTOMER and order.customer_id != auth.actor_id:
        raise ForbiddenError("Customers can only track their own orders")

    rider_coords = None
    if order.rider_id is not None:
        rider_coords = get_rider_latest_coords(db, order.rider_id)

    initial_status = order.status
    initial_eta = order.eta_minutes
    order_id_str = str(order.id)

    async def event_generator():
        async for chunk in stream_order_events(
            order_id=order_id_str,
            initial_status=initial_status,
            initial_eta=initial_eta,
            rider_coords=rider_coords,
        ):
            if await request.is_disconnected():
                break
            yield chunk

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

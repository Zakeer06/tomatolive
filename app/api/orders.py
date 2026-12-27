"""Order management API endpoints."""

import uuid

from fastapi import APIRouter, Depends, Header, Response, status
from sqlalchemy.orm import Session

from app.core.permissions import UserRole
from app.database import get_db
from app.dependencies import AuthContext, get_current_auth, require_roles
from app.schemas.order import (
    CreateOrderRequest,
    OrderResponse,
    UpdateOrderStatusRequest,
)
from app.services.order_service import (
    create_order,
    get_order_for_actor,
    transition_order_status,
)

router = APIRouter(prefix="/api/orders", tags=["Orders"])


@router.post("", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
def create_new_order(
    payload: CreateOrderRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    auth: AuthContext = Depends(require_roles(UserRole.CUSTOMER)),
    db: Session = Depends(get_db),
) -> OrderResponse:
    """Place a new food order (customer only, requires Idempotency-Key header)."""
    order_resp, created = create_order(db, auth, payload, idempotency_key)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return order_resp


@router.post("/{order_id}/status", response_model=OrderResponse)
def update_order_status(
    order_id: uuid.UUID,
    payload: UpdateOrderStatusRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> OrderResponse:
    """Transition an order through its lifecycle state machine."""
    return transition_order_status(db, auth, order_id, payload)


@router.get("/{order_id}", response_model=OrderResponse)
def get_order(
    order_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> OrderResponse:
    """Get order details (always includes id, status, and total)."""
    return get_order_for_actor(db, auth, order_id)

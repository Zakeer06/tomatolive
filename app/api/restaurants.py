"""Restaurant endpoints."""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.permissions import UserRole
from app.database import get_db
from app.dependencies import AuthContext, require_roles
from app.schemas.order import OrderResponse
from app.services.order_service import list_restaurant_orders

router = APIRouter(prefix="/api/restaurants", tags=["Restaurants"])


@router.get("/{restaurant_id}/orders", response_model=list[OrderResponse])
def get_restaurant_orders(
    restaurant_id: uuid.UUID,
    auth: AuthContext = Depends(require_roles(UserRole.RESTAURANT, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> list[OrderResponse]:
    """List orders for a specific restaurant."""
    return list_restaurant_orders(db, auth, restaurant_id)

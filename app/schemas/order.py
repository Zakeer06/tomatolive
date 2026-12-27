"""Order creation, status transition, and response schemas."""

from datetime import datetime
from decimal import Decimal
import uuid

from pydantic import BaseModel, Field


class OrderItemInput(BaseModel):
    menu_item_id: uuid.UUID | None = None
    name: str | None = Field(default=None, max_length=255)
    quantity: int = Field(ge=1, le=100)
    unit_price: Decimal | None = Field(default=None, gt=0)
    price: Decimal | None = Field(default=None, gt=0)


class CreateOrderRequest(BaseModel):
    restaurant_id: uuid.UUID
    items: list[OrderItemInput] = Field(min_length=1)
    delivery_lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    delivery_lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    delivery_address: str | None = Field(default=None, max_length=500)


class UpdateOrderStatusRequest(BaseModel):
    status: str = Field(min_length=1, max_length=32)
    reason: str | None = Field(default=None, max_length=500)


class OrderItemResponse(BaseModel):
    id: str
    item_name: str
    quantity: int
    unit_price: float
    subtotal: float


class OrderResponse(BaseModel):
    id: str
    status: str
    total: float
    customer_id: str
    restaurant_id: str
    rider_id: str | None = None
    payment_status: str
    eta_minutes: int | None = None
    delivery_lat: float
    delivery_lng: float
    items: list[OrderItemResponse] = []
    created_at: datetime
    updated_at: datetime

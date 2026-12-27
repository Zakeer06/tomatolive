"""Payment webhook payload and response schemas."""

from decimal import Decimal
from pydantic import BaseModel, Field


class PaymentWebhookData(BaseModel):
    order_id: str = Field(min_length=1)
    amount: Decimal = Field(gt=0)


class PaymentWebhookPayload(BaseModel):
    id: str = Field(min_length=1, max_length=255)
    type: str = Field(min_length=1, max_length=100)
    data: PaymentWebhookData


class PaymentWebhookResponse(BaseModel):
    received: bool = True
    event_id: str
    order_id: str
    payment_status: str
    order_status: str
    duplicate: bool = False

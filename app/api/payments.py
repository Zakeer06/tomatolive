"""Payment webhook API endpoint."""

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas.payment import PaymentWebhookResponse
from app.services.payment_service import process_payment_webhook

router = APIRouter(prefix="/api/payments", tags=["Payments"])


@router.post("/webhook", response_model=PaymentWebhookResponse)
async def payment_webhook(
    request: Request,
    x_signature: str | None = Header(default=None, alias="X-Signature"),
    db: Session = Depends(get_db),
) -> PaymentWebhookResponse:
    """Process signed payment webhook events idempotently."""
    raw_body = await request.body()
    return process_payment_webhook(db, raw_body, x_signature)

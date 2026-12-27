"""Signed payment webhook verification, idempotency, and order acceptance."""

from datetime import datetime, timezone
from decimal import Decimal
import json
import uuid

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.database import is_postgres
from app.models.order import Order, OrderStatusHistory
from app.models.payment import Payment, PaymentWebhookEvent
from app.schemas.payment import PaymentWebhookPayload, PaymentWebhookResponse
from app.services.eta_service import compute_order_eta
from app.services.tracking_service import publish_tracking_event
from app.utils.signatures import verify_webhook_signature


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def process_payment_webhook(
    db: Session,
    raw_body: bytes,
    signature_header: str | None,
) -> PaymentWebhookResponse:
    """Verify HMAC-SHA256 signature, enforce idempotency, validate amount, and accept order."""
    verify_webhook_signature(
        header_value=signature_header,
        raw_body=raw_body,
        secret=settings.PAYMENT_WEBHOOK_SECRET,
        tolerance_seconds=settings.WEBHOOK_TOLERANCE_SECONDS,
    )

    try:
        raw_dict = json.loads(raw_body.decode("utf-8"))
        payload = PaymentWebhookPayload.model_validate(raw_dict)
    except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as exc:
        raise BadRequestError("Invalid webhook JSON payload", code="INVALID_WEBHOOK_PAYLOAD") from exc

    try:
        order_uuid = uuid.UUID(payload.data.order_id)
    except ValueError as exc:
        raise NotFoundError("Order not found", code="ORDER_NOT_FOUND") from exc

    # Idempotent check before processing
    existing_event = (
        db.query(PaymentWebhookEvent)
        .filter(PaymentWebhookEvent.event_id == payload.id)
        .first()
    )
    if existing_event is not None:
        order = db.get(Order, order_uuid)
        return PaymentWebhookResponse(
            received=True,
            event_id=payload.id,
            order_id=str(order_uuid),
            payment_status=order.payment_status if order else "UNKNOWN",
            order_status=order.status if order else "UNKNOWN",
            duplicate=True,
        )

    order_q = (
        db.query(Order)
        .options(selectinload(Order.restaurant))
        .filter(Order.id == order_uuid)
    )
    if is_postgres(db):
        order_q = order_q.with_for_update()
    order = order_q.first()
    if order is None:
        raise NotFoundError("Order not found", code="ORDER_NOT_FOUND")

    expected_amount = Decimal(order.total).quantize(Decimal("0.01"))
    received_amount = Decimal(payload.data.amount).quantize(Decimal("0.01"))
    if expected_amount != received_amount:
        raise BadRequestError(
            f"Payment amount mismatch: expected {expected_amount}, received {received_amount}",
            code="PAYMENT_AMOUNT_MISMATCH",
        )

    if order.status == "CANCELLED":
        raise ConflictError("Cannot process payment for a cancelled order", code="ORDER_CANCELLED")

    now = utcnow()
    payment = db.query(Payment).filter(Payment.order_id == order.id).first()
    if payment is None:
        payment = Payment(order_id=order.id, amount=expected_amount, status="PENDING")
        db.add(payment)
        db.flush()

    webhook_record = PaymentWebhookEvent(
        event_id=payload.id,
        event_type=payload.type,
        order_id=order.id,
        payload=raw_dict,
        processed_at=now,
    )

    transitioned_to_accepted = False
    if payload.type == "payment.succeeded":
        payment.status = "SUCCEEDED"
        payment.provider_event_id = payload.id
        payment.paid_at = now
        order.payment_status = "SUCCEEDED"

        if order.status == "PLACED":
            order.status = "ACCEPTED"
            order.accepted_at = now
            order.eta_minutes = compute_order_eta(order, restaurant=order.restaurant)
            db.add(
                OrderStatusHistory(
                    order_id=order.id,
                    from_status="PLACED",
                    to_status="ACCEPTED",
                    changed_by_role="PAYMENT_WEBHOOK",
                    note=f"Payment succeeded via event {payload.id}",
                )
            )
            transitioned_to_accepted = True
    elif payload.type == "payment.failed":
        if payment.status != "SUCCEEDED":
            payment.status = "FAILED"
            payment.provider_event_id = payload.id
            order.payment_status = "FAILED"
    else:
        raise BadRequestError(
            f"Unsupported webhook event type '{payload.type}'",
            code="UNSUPPORTED_WEBHOOK_EVENT",
        )

    try:
        db.add(webhook_record)
        db.commit()
    except IntegrityError:
        db.rollback()
        refreshed = db.get(Order, order.id)
        return PaymentWebhookResponse(
            received=True,
            event_id=payload.id,
            order_id=str(order.id),
            payment_status=refreshed.payment_status if refreshed else "UNKNOWN",
            order_status=refreshed.status if refreshed else "UNKNOWN",
            duplicate=True,
        )

    if transitioned_to_accepted:
        publish_tracking_event(
            str(order.id),
            "order_status",
            {"order_id": str(order.id), "status": "ACCEPTED"},
        )
        if order.eta_minutes is not None:
            publish_tracking_event(
                str(order.id),
                "eta_update",
                {"eta_minutes": order.eta_minutes},
            )

    return PaymentWebhookResponse(
        received=True,
        event_id=payload.id,
        order_id=str(order.id),
        payment_status=order.payment_status,
        order_status=order.status,
        duplicate=False,
    )

"""Tool-backed AI customer support service with deterministic fallback."""

from datetime import datetime, timezone
import json
import logging
from typing import Any
import uuid

import httpx
from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.core.exceptions import ForbiddenError, NotFoundError
from app.core.permissions import UserRole
from app.dependencies import AuthContext
from app.models.order import Order, OrderStatusHistory
from app.models.rider import Rider
from app.schemas.support import SupportAskRequest, SupportAskResponse
from app.services.location_service import get_rider_latest_coords

logger = logging.getLogger(__name__)


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def get_order_details(db: Session, order_id: str) -> dict[str, Any]:
    """Backend tool: fetch authoritative order details from the database."""
    try:
        order_uuid = uuid.UUID(str(order_id))
    except ValueError as exc:
        raise NotFoundError("Order not found", code="ORDER_NOT_FOUND") from exc

    order = (
        db.query(Order)
        .options(selectinload(Order.items), selectinload(Order.restaurant))
        .filter(Order.id == order_uuid)
        .first()
    )
    if order is None:
        raise NotFoundError("Order not found", code="ORDER_NOT_FOUND")

    return {
        "order_id": str(order.id),
        "customer_id": str(order.customer_id),
        "restaurant_id": str(order.restaurant_id),
        "restaurant_name": order.restaurant.name if order.restaurant else None,
        "rider_id": str(order.rider_id) if order.rider_id else None,
        "status": order.status,
        "payment_status": order.payment_status,
        "total": float(order.total),
        "eta_minutes": order.eta_minutes,
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "accepted_at": order.accepted_at.isoformat() if order.accepted_at else None,
        "ready_at": order.ready_at.isoformat() if order.ready_at else None,
        "picked_up_at": order.picked_up_at.isoformat() if order.picked_up_at else None,
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
    }


def get_rider_location(db: Session, order_id: str) -> dict[str, Any] | None:
    """Backend tool: fetch real-time rider coordinates for an assigned order."""
    try:
        order_uuid = uuid.UUID(str(order_id))
    except ValueError:
        return None

    order = db.get(Order, order_uuid)
    if order is None or order.rider_id is None:
        return None

    coords = get_rider_latest_coords(db, order.rider_id)
    rider = db.get(Rider, order.rider_id)
    if coords is None:
        return None

    return {
        "rider_id": str(order.rider_id),
        "lat": coords[0],
        "lng": coords[1],
        "is_online": rider.is_online if rider else None,
        "last_seen": rider.last_seen.isoformat() if rider and rider.last_seen else None,
    }


def get_order_status_history(db: Session, order_id: str) -> list[dict[str, Any]]:
    """Backend tool: retrieve immutable status transition history for an order."""
    try:
        order_uuid = uuid.UUID(str(order_id))
    except ValueError:
        return []

    rows = (
        db.query(OrderStatusHistory)
        .filter(OrderStatusHistory.order_id == order_uuid)
        .order_by(OrderStatusHistory.changed_at.asc())
        .all()
    )
    return [
        {
            "from_status": r.from_status,
            "to_status": r.to_status,
            "changed_by_role": r.changed_by_role,
            "note": r.note,
            "changed_at": r.changed_at.isoformat() if r.changed_at else None,
        }
        for r in rows
    ]


def calculate_order_delay(db: Session, order_id: str) -> dict[str, Any]:
    """Backend tool: classify delay cause using real timestamps and status history."""
    try:
        order_uuid = uuid.UUID(str(order_id))
    except ValueError as exc:
        raise NotFoundError("Order not found", code="ORDER_NOT_FOUND") from exc

    order = db.get(Order, order_uuid)
    if order is None:
        raise NotFoundError("Order not found", code="ORDER_NOT_FOUND")

    now = datetime.now(timezone.utc)
    created_at = _ensure_utc(order.created_at)
    accepted_at = _ensure_utc(order.accepted_at)
    ready_at = _ensure_utc(order.ready_at)
    picked_up_at = _ensure_utc(order.picked_up_at)

    classification = "UNKNOWN"
    details = "No active delay detected."

    if order.status == "PLACED":
        elapsed = (now - created_at).total_seconds() if created_at else 0.0
        if order.payment_status != "SUCCEEDED":
            classification = "PAYMENT_DELAY"
            details = f"Order is waiting for payment confirmation (elapsed {int(elapsed // 60)} min)."
        else:
            classification = "RESTAURANT_PREPARATION_DELAY"
            details = "Payment succeeded; waiting for restaurant acceptance."

    elif order.status == "ACCEPTED":
        ref = accepted_at or created_at
        elapsed = (now - ref).total_seconds() if ref else 0.0
        if elapsed > 120:
            classification = "RESTAURANT_PREPARATION_DELAY"
            details = f"Restaurant has been preparing this order for {int(elapsed // 60)} minutes."
        else:
            classification = "RESTAURANT_PREPARATION_DELAY"
            details = "Order is currently being prepared by the restaurant."

    elif order.status == "READY":
        ref = ready_at or accepted_at or created_at
        elapsed = (now - ref).total_seconds() if ref else 0.0
        if order.rider_id is None:
            classification = "RIDER_ASSIGNMENT_DELAY"
            details = f"Order is ready and waiting for a rider assignment ({int(elapsed // 60)} min)."
        else:
            classification = "RIDER_TRAVEL_DELAY"
            details = "A rider is assigned and heading to the restaurant for pickup."

    elif order.status == "PICKED_UP":
        ref = picked_up_at or ready_at or created_at
        elapsed = (now - ref).total_seconds() if ref else 0.0
        classification = "RIDER_TRAVEL_DELAY"
        details = f"Rider is in transit to delivery destination ({int(elapsed // 60)} min since pickup)."

    elif order.status == "DELIVERED":
        classification = "UNKNOWN"
        details = "Order has already been delivered."

    elif order.status == "CANCELLED":
        classification = "UNKNOWN"
        details = f"Order was cancelled ({order.cancellation_reason or 'no reason specified'})."

    return {
        "order_id": str(order.id),
        "classification": classification,
        "details": details,
    }


def _build_deterministic_answer(
    question: str,
    details: dict[str, Any],
    rider_loc: dict[str, Any] | None,
    history: list[dict[str, Any]],
    delay_info: dict[str, Any],
) -> str:
    q = question.lower()
    status = details["status"]
    eta = details.get("eta_minutes")
    eta_text = f" Estimated delivery time is {eta} minutes." if eta is not None and status not in ("DELIVERED", "CANCELLED") else ""

    if any(word in q for word in ("late", "delay", "slow", "taking long", "why")):
        return (
            f"Your order is currently {status}. "
            f"Delay assessment ({delay_info['classification']}): {delay_info['details']}{eta_text}"
        )

    if any(word in q for word in ("rider", "driver", "courier")):
        if rider_loc is not None:
            return (
                f"Your order is currently {status}. Your delivery rider is at coordinates "
                f"({rider_loc['lat']:.4f}, {rider_loc['lng']:.4f}).{eta_text}"
            )
        if details.get("rider_id"):
            return f"Your order is currently {status} and has an assigned rider.{eta_text}"
        return f"Your order is currently {status}. No delivery rider has been assigned yet.{eta_text}"

    if any(word in q for word in ("eta", "when", "time", "arrive", "how long")):
        if status == "DELIVERED":
            return "Your order has already been DELIVERED."
        if status == "CANCELLED":
            return "Your order was CANCELLED."
        if eta is not None:
            return f"Your order is currently {status}. Estimated delivery time is {eta} minutes."
        return f"Your order is currently {status}."

    if status == "PLACED":
        if details["payment_status"] != "SUCCEEDED":
            return "Your order is currently PLACED and awaiting payment confirmation."
        return f"Your order is currently PLACED and waiting for the restaurant.{eta_text}"
    if status == "ACCEPTED":
        return f"Your order is currently ACCEPTED and being prepared by the restaurant.{eta_text}"
    if status == "READY":
        if rider_loc is not None:
            return (
                f"Your order is READY for pickup. Assigned rider is at "
                f"({rider_loc['lat']:.4f}, {rider_loc['lng']:.4f}).{eta_text}"
            )
        return f"Your order is READY and awaiting rider pickup.{eta_text}"
    if status == "PICKED_UP":
        loc_text = (
            f" Rider is at ({rider_loc['lat']:.4f}, {rider_loc['lng']:.4f})."
            if rider_loc
            else ""
        )
        return f"Your order is currently PICKED_UP. Your rider is on the way.{loc_text}{eta_text}"
    if status == "DELIVERED":
        return "Your order has been DELIVERED."
    if status == "CANCELLED":
        return "Your order was CANCELLED."

    return f"Order status: {status} (history entries: {len(history)}).{eta_text}"


def _try_llm_answer(
    question: str,
    details: dict[str, Any],
    rider_loc: dict[str, Any] | None,
    history: list[dict[str, Any]],
    delay_info: dict[str, Any],
) -> tuple[str | None, str]:
    """Optionally call configured OpenAI-compatible LLM grounded strictly in tool output."""
    if not settings.AI_API_KEY:
        return None, "database"

    model = settings.AI_MODEL or "gpt-4o-mini"
    tool_context = json.dumps(
        {
            "order_details": details,
            "rider_location": rider_loc,
            "status_history": history,
            "delay_analysis": delay_info,
        },
        indent=2,
    )
    try:
        resp = httpx.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {settings.AI_API_KEY}"},
            json={
                "model": model,
                "temperature": 0.0,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are Tomato Live customer support. Answer strictly using the "
                            "provided database tool outputs. Never invent statuses, coordinates, or ETAs."
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"Question: {question}\n\nVerified Database Tool Output:\n{tool_context}",
                    },
                ],
            },
            timeout=5.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            text = data["choices"][0]["message"]["content"].strip()
            if text:
                return text, "llm+database"
    except Exception as exc:
        logger.warning("External LLM unavailable, using deterministic fallback: %s", exc)

    return None, "database"


def answer_support_question(
    db: Session,
    req: SupportAskRequest,
    auth: AuthContext | None = None,
) -> SupportAskResponse:
    """Answer customer support queries strictly from verified database tool outputs."""
    if not req.order_id or not req.order_id.strip():
        return SupportAskResponse(
            answer="Please provide an order_id so I can check your real-time order status and ETA.",
            order_id=None,
            status=None,
            eta_minutes=None,
            delay_reason=None,
            source="database",
        )

    order_id = req.order_id.strip()
    details = get_order_details(db, order_id)

    if auth is not None and auth.role == UserRole.CUSTOMER:
        if str(auth.actor_id) != details["customer_id"]:
            raise ForbiddenError("You can only ask support about your own orders")

    rider_loc = get_rider_location(db, order_id)
    history = get_order_status_history(db, order_id)
    delay_info = calculate_order_delay(db, order_id)

    llm_answer, source = _try_llm_answer(
        req.question, details, rider_loc, history, delay_info
    )
    answer = llm_answer or _build_deterministic_answer(
        req.question, details, rider_loc, history, delay_info
    )

    return SupportAskResponse(
        answer=answer,
        order_id=details["order_id"],
        status=details["status"],
        eta_minutes=details["eta_minutes"],
        delay_reason=delay_info["classification"],
        source=source,
    )

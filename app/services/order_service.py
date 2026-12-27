"""Order creation, idempotency, state machine, and cancellation business logic."""

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import logging
import uuid

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from app.core.permissions import UserRole
from app.database import is_postgres
from app.dependencies import AuthContext
from app.models.customer import Customer
from app.models.offer import RiderAssignment, RiderOffer
from app.models.order import IdempotencyKey, Order, OrderItem, OrderStatusHistory
from app.models.payment import Payment
from app.models.restaurant import MenuItem, Restaurant
from app.models.rider import Rider
from app.schemas.order import (
    CreateOrderRequest,
    OrderItemResponse,
    OrderResponse,
    UpdateOrderStatusRequest,
)
from app.services.eta_service import compute_order_eta
from app.services.tracking_service import publish_tracking_event

logger = logging.getLogger(__name__)

ALLOWED_FORWARD_TRANSITIONS: dict[str, str] = {
    "PLACED": "ACCEPTED",
    "ACCEPTED": "READY",
    "READY": "PICKED_UP",
    "PICKED_UP": "DELIVERED",
}

VALID_STATUSES = {"PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def order_to_response(order: Order) -> OrderResponse:
    """Serialize an Order ORM instance into the required API response format."""
    return OrderResponse(
        id=str(order.id),
        status=order.status,
        total=float(Decimal(order.total).quantize(Decimal("0.01"))),
        customer_id=str(order.customer_id),
        restaurant_id=str(order.restaurant_id),
        rider_id=str(order.rider_id) if order.rider_id else None,
        payment_status=order.payment_status,
        eta_minutes=order.eta_minutes,
        delivery_lat=order.delivery_lat,
        delivery_lng=order.delivery_lng,
        items=[
            OrderItemResponse(
                id=str(item.id),
                item_name=item.item_name,
                quantity=item.quantity,
                unit_price=float(Decimal(item.unit_price).quantize(Decimal("0.01"))),
                subtotal=float(Decimal(item.subtotal).quantize(Decimal("0.01"))),
            )
            for item in order.items
        ],
        created_at=order.created_at,
        updated_at=order.updated_at,
    )


def _hash_order_request(req: CreateOrderRequest) -> str:
    canonical = {
        "restaurant_id": str(req.restaurant_id),
        "items": [
            {
                "menu_item_id": str(i.menu_item_id) if i.menu_item_id else None,
                "name": i.name,
                "quantity": i.quantity,
                "unit_price": str(i.unit_price or i.price or ""),
            }
            for i in req.items
        ],
        "delivery_lat": req.delivery_lat,
        "delivery_lng": req.delivery_lng,
    }
    encoded = json.dumps(canonical, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _load_order(db: Session, order_id: uuid.UUID, for_update: bool = False) -> Order:
    stmt = (
        db.query(Order)
        .options(selectinload(Order.items), selectinload(Order.restaurant))
        .filter(Order.id == order_id)
    )
    if for_update and is_postgres(db):
        stmt = stmt.with_for_update()
    order = stmt.first()
    if order is None:
        raise NotFoundError("Order not found", code="ORDER_NOT_FOUND")
    return order


def create_order(
    db: Session,
    auth: AuthContext,
    req: CreateOrderRequest,
    idempotency_key: str | None,
) -> tuple[OrderResponse, bool]:
    """Create a new order with server-side pricing and per-customer idempotency."""
    if not idempotency_key or not idempotency_key.strip():
        raise BadRequestError("Idempotency-Key header is required", code="MISSING_IDEMPOTENCY_KEY")
    key_value = idempotency_key.strip()

    if auth.role != UserRole.CUSTOMER or auth.actor_id is None:
        raise ForbiddenError("Only customers can place orders")

    customer = db.get(Customer, auth.actor_id)
    if customer is None:
        raise NotFoundError("Customer profile not found")

    req_hash = _hash_order_request(req)
    existing_key = (
        db.query(IdempotencyKey)
        .filter(
            IdempotencyKey.customer_id == customer.id,
            IdempotencyKey.idempotency_key == key_value,
        )
        .first()
    )
    if existing_key is not None:
        if existing_key.request_hash != req_hash:
            raise ConflictError(
                "Idempotency-Key was already used with a different request payload",
                code="IDEMPOTENCY_CONFLICT",
            )
        original = _load_order(db, existing_key.order_id)
        return order_to_response(original), False

    restaurant = db.get(Restaurant, req.restaurant_id)
    if restaurant is None:
        raise NotFoundError("Restaurant not found", code="RESTAURANT_NOT_FOUND")
    if not restaurant.is_open:
        raise ConflictError("Restaurant is currently closed", code="RESTAURANT_CLOSED")

    resolved_items: list[OrderItem] = []
    total = Decimal("0.00")

    for item_in in req.items:
        menu_item: MenuItem | None = None
        if item_in.menu_item_id is not None:
            menu_item = (
                db.query(MenuItem)
                .filter(
                    MenuItem.id == item_in.menu_item_id,
                    MenuItem.restaurant_id == restaurant.id,
                )
                .first()
            )
            if menu_item is None or not menu_item.is_available:
                raise BadRequestError(
                    f"Menu item {item_in.menu_item_id} is invalid or unavailable",
                    code="INVALID_MENU_ITEM",
                )
            unit_price = Decimal(menu_item.price).quantize(Decimal("0.01"))
            item_name = menu_item.name
        elif item_in.name and item_in.name.strip():
            clean_name = item_in.name.strip()
            menu_item = (
                db.query(MenuItem)
                .filter(
                    MenuItem.restaurant_id == restaurant.id,
                    func.lower(MenuItem.name) == clean_name.lower(),
                )
                .first()
            )
            if menu_item is not None:
                if not menu_item.is_available:
                    raise BadRequestError(
                        f"Menu item '{clean_name}' is unavailable",
                        code="INVALID_MENU_ITEM",
                    )
                unit_price = Decimal(menu_item.price).quantize(Decimal("0.01"))
                item_name = menu_item.name
            else:
                supplied_price = item_in.unit_price if item_in.unit_price is not None else item_in.price
                if supplied_price is None or Decimal(supplied_price) <= 0:
                    raise BadRequestError(
                        f"Item '{clean_name}' not found on restaurant menu",
                        code="INVALID_MENU_ITEM",
                    )
                unit_price = Decimal(supplied_price).quantize(Decimal("0.01"))
                item_name = clean_name
        else:
            raise BadRequestError("Each order item must specify menu_item_id or name")

        subtotal = (unit_price * item_in.quantity).quantize(Decimal("0.01"))
        total += subtotal
        resolved_items.append(
            OrderItem(
                menu_item_id=menu_item.id if menu_item else None,
                item_name=item_name,
                quantity=item_in.quantity,
                unit_price=unit_price,
                subtotal=subtotal,
            )
        )

    delivery_lat = req.delivery_lat if req.delivery_lat is not None else customer.lat
    delivery_lng = req.delivery_lng if req.delivery_lng is not None else customer.lng

    order = Order(
        customer_id=customer.id,
        restaurant_id=restaurant.id,
        status="PLACED",
        payment_status="PENDING",
        total=total.quantize(Decimal("0.01")),
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
        delivery_address=req.delivery_address or customer.default_address,
    )
    order.eta_minutes = compute_order_eta(order, restaurant=restaurant)
    order.items = resolved_items

    try:
        db.add(order)
        db.flush()

        db.add(
            OrderStatusHistory(
                order_id=order.id,
                from_status=None,
                to_status="PLACED",
                changed_by_user_id=auth.user.id,
                changed_by_role=auth.role.value,
                note="Order placed by customer",
            )
        )
        db.add(
            Payment(
                order_id=order.id,
                amount=order.total,
                status="PENDING",
            )
        )
        db.add(
            IdempotencyKey(
                customer_id=customer.id,
                idempotency_key=key_value,
                order_id=order.id,
                request_hash=req_hash,
            )
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        existing_key = (
            db.query(IdempotencyKey)
            .filter(
                IdempotencyKey.customer_id == customer.id,
                IdempotencyKey.idempotency_key == key_value,
            )
            .first()
        )
        if existing_key is not None:
            if existing_key.request_hash != req_hash:
                raise ConflictError(
                    "Idempotency-Key conflict", code="IDEMPOTENCY_CONFLICT"
                ) from None
            original = _load_order(db, existing_key.order_id)
            return order_to_response(original), False
        raise

    created = _load_order(db, order.id)
    return order_to_response(created), True


def get_order_for_actor(db: Session, auth: AuthContext, order_id: uuid.UUID) -> OrderResponse:
    """Fetch an order with role-based access enforcement."""
    order = _load_order(db, order_id)
    if auth.role == UserRole.CUSTOMER and order.customer_id != auth.actor_id:
        raise ForbiddenError("You can only view your own orders")
    if auth.role == UserRole.RESTAURANT and order.restaurant_id != auth.actor_id:
        raise ForbiddenError("You can only view orders for your restaurant")
    if auth.role == UserRole.RIDER and order.rider_id != auth.actor_id:
        # Also allow a rider who holds an offer for this order
        has_offer = (
            db.query(RiderOffer)
            .filter(RiderOffer.order_id == order.id, RiderOffer.rider_id == auth.actor_id)
            .first()
        )
        if has_offer is None:
            raise ForbiddenError("You are not assigned to this order")
    return order_to_response(order)


def _enqueue_dispatch_job(order_id: str) -> None:
    """Publish asynchronous dispatch job to Celery without blocking the HTTP request."""
    from app.workers.dispatch_worker import dispatch_order_task

    try:
        dispatch_order_task.delay(order_id)
    except Exception as exc:
        logger.warning("Failed to enqueue dispatch task for order %s: %s", order_id, exc)


def transition_order_status(
    db: Session,
    auth: AuthContext,
    order_id: uuid.UUID,
    req: UpdateOrderStatusRequest,
) -> OrderResponse:
    """Validate permissions, enforce state machine transitions, and publish events."""
    target_status = req.status.strip().upper()
    if target_status not in VALID_STATUSES:
        raise BadRequestError(f"Invalid order status '{req.status}'", code="INVALID_STATUS")

    order = _load_order(db, order_id, for_update=True)
    current_status = order.status

    if target_status == "CANCELLED":
        return _handle_cancellation(db, auth, order, req.reason)

    expected_next = ALLOWED_FORWARD_TRANSITIONS.get(current_status)
    if expected_next != target_status:
        raise ConflictError(
            f"Illegal order status transition from {current_status} to {target_status}",
            code="ILLEGAL_STATUS_TRANSITION",
        )

    now = utcnow()

    if target_status == "ACCEPTED":
        if auth.role not in (UserRole.RESTAURANT, UserRole.ADMIN):
            raise ForbiddenError("Only the restaurant or admin can accept an order")
        if auth.role == UserRole.RESTAURANT and order.restaurant_id != auth.actor_id:
            raise ForbiddenError("You can only accept orders for your restaurant")
        if order.payment_status != "SUCCEEDED":
            raise ConflictError(
                "Order cannot become ACCEPTED until payment succeeds",
                code="PAYMENT_REQUIRED",
            )
        order.accepted_at = now

    elif target_status == "READY":
        if auth.role not in (UserRole.RESTAURANT, UserRole.ADMIN):
            raise ForbiddenError("Only the restaurant or admin can mark an order READY")
        if auth.role == UserRole.RESTAURANT and order.restaurant_id != auth.actor_id:
            raise ForbiddenError("You can only update orders for your restaurant")
        order.ready_at = now

    elif target_status == "PICKED_UP":
        if auth.role not in (UserRole.RIDER, UserRole.ADMIN):
            raise ForbiddenError("Only the assigned rider or admin can mark an order PICKED_UP")
        if order.rider_id is None:
            raise ConflictError(
                "Order has no assigned rider yet",
                code="RIDER_NOT_ASSIGNED",
            )
        if auth.role == UserRole.RIDER and order.rider_id != auth.actor_id:
            raise ForbiddenError("Only the assigned rider can mark this order PICKED_UP")
        order.picked_up_at = now

    elif target_status == "DELIVERED":
        if auth.role not in (UserRole.RIDER, UserRole.ADMIN):
            raise ForbiddenError("Only the assigned rider or admin can mark an order DELIVERED")
        if order.rider_id is None:
            raise ConflictError("Order has no assigned rider", code="RIDER_NOT_ASSIGNED")
        if auth.role == UserRole.RIDER and order.rider_id != auth.actor_id:
            raise ForbiddenError("Only the assigned rider can mark this order DELIVERED")
        order.delivered_at = now
        order.eta_minutes = 0

        assignment = (
            db.query(RiderAssignment)
            .filter(RiderAssignment.order_id == order.id, RiderAssignment.status == "ACTIVE")
            .first()
        )
        if assignment is not None:
            assignment.status = "COMPLETED"
            assignment.completed_at = now

        if order.rider_id is not None:
            db.query(Rider).filter(
                Rider.id == order.rider_id, Rider.active_orders_count > 0
            ).update(
                {Rider.active_orders_count: Rider.active_orders_count - 1},
                synchronize_session=False,
            )

    order.status = target_status
    if target_status != "DELIVERED":
        rider_lat = rider_lng = None
        if order.rider_id is not None:
            rider = db.get(Rider, order.rider_id)
            if rider is not None:
                rider_lat, rider_lng = rider.current_lat, rider.current_lng
        order.eta_minutes = compute_order_eta(
            order, restaurant=order.restaurant, rider_lat=rider_lat, rider_lng=rider_lng
        )

    db.add(
        OrderStatusHistory(
            order_id=order.id,
            from_status=current_status,
            to_status=target_status,
            changed_by_user_id=auth.user.id,
            changed_by_role=auth.role.value,
            note=req.reason,
        )
    )
    db.commit()

    updated = _load_order(db, order.id)

    publish_tracking_event(
        str(updated.id),
        "order_status",
        {"order_id": str(updated.id), "status": updated.status},
    )
    if updated.eta_minutes is not None:
        publish_tracking_event(
            str(updated.id),
            "eta_update",
            {"eta_minutes": updated.eta_minutes},
        )

    if target_status == "READY":
        _enqueue_dispatch_job(str(updated.id))

    return order_to_response(updated)


def _handle_cancellation(
    db: Session,
    auth: AuthContext,
    order: Order,
    reason: str | None,
) -> OrderResponse:
    """Enforce role-specific cancellation rules and release rider resources."""
    current_status = order.status

    if current_status == "DELIVERED":
        raise ConflictError("Delivered orders cannot be cancelled", code="ORDER_ALREADY_DELIVERED")
    if current_status == "CANCELLED":
        raise ConflictError("Order is already cancelled", code="ORDER_ALREADY_CANCELLED")

    if auth.role == UserRole.CUSTOMER:
        if order.customer_id != auth.actor_id:
            raise ForbiddenError("You can only cancel your own orders")
        if current_status != "PLACED":
            raise ConflictError(
                "Customers cannot cancel an order after restaurant acceptance",
                code="CANCELLATION_NOT_ALLOWED",
            )
    elif auth.role == UserRole.RESTAURANT:
        if order.restaurant_id != auth.actor_id:
            raise ForbiddenError("You can only cancel orders for your restaurant")
        if current_status not in ("PLACED", "ACCEPTED"):
            raise ConflictError(
                "Restaurant cannot cancel an order after preparation is completed",
                code="CANCELLATION_NOT_ALLOWED",
            )
        if not reason or not reason.strip():
            raise BadRequestError(
                "A cancellation reason is required when a restaurant cancels an order",
                code="CANCELLATION_REASON_REQUIRED",
            )
    elif auth.role == UserRole.ADMIN:
        if not reason or not reason.strip():
            reason = "Cancelled by administrator"
    else:
        raise ForbiddenError("Riders are not permitted to cancel orders")

    now = utcnow()
    order.status = "CANCELLED"
    order.cancellation_reason = reason.strip() if reason else "Cancelled by customer"
    order.cancelled_by_user_id = auth.user.id
    order.cancelled_at = now
    order.eta_minutes = 0

    # Cancel any pending offers
    db.query(RiderOffer).filter(
        RiderOffer.order_id == order.id, RiderOffer.status == "PENDING"
    ).update(
        {RiderOffer.status: "CANCELLED", RiderOffer.responded_at: now},
        synchronize_session=False,
    )

    # Release active rider assignment if present
    active_assignment = (
        db.query(RiderAssignment)
        .filter(RiderAssignment.order_id == order.id, RiderAssignment.status == "ACTIVE")
        .first()
    )
    if active_assignment is not None:
        active_assignment.status = "CANCELLED"
        active_assignment.completed_at = now
        db.query(Rider).filter(
            Rider.id == active_assignment.rider_id, Rider.active_orders_count > 0
        ).update(
            {Rider.active_orders_count: Rider.active_orders_count - 1},
            synchronize_session=False,
        )

    db.add(
        OrderStatusHistory(
            order_id=order.id,
            from_status=current_status,
            to_status="CANCELLED",
            changed_by_user_id=auth.user.id,
            changed_by_role=auth.role.value,
            note=f"AUDIT CANCEL: {order.cancellation_reason}",
        )
    )
    db.commit()

    updated = _load_order(db, order.id)
    publish_tracking_event(
        str(updated.id),
        "order_status",
        {"order_id": str(updated.id), "status": "CANCELLED"},
    )
    return order_to_response(updated)


def list_restaurant_orders(
    db: Session,
    auth: AuthContext,
    restaurant_id: uuid.UUID,
) -> list[OrderResponse]:
    """List all orders belonging to a restaurant."""
    if auth.role == UserRole.RESTAURANT and auth.actor_id != restaurant_id:
        raise ForbiddenError("You can only view orders for your own restaurant")
    if auth.role not in (UserRole.RESTAURANT, UserRole.ADMIN):
        raise ForbiddenError("Insufficient permissions")

    orders = (
        db.query(Order)
        .options(selectinload(Order.items), selectinload(Order.restaurant))
        .filter(Order.restaurant_id == restaurant_id)
        .order_by(Order.created_at.desc())
        .all()
    )
    return [order_to_response(o) for o in orders]

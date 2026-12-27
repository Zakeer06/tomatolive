"""Asynchronous dispatch, offer lifecycle, and concurrency-safe rider assignment."""

from datetime import datetime, timedelta, timezone
import logging
import uuid

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.core.permissions import UserRole
from app.database import get_redis_client, is_postgres
from app.dependencies import AuthContext
from app.models.offer import RiderAssignment, RiderOffer
from app.models.order import Order
from app.models.rider import Rider
from app.schemas.rider import OfferActionResponse, OfferItem, RiderOffersResponse
from app.services.eta_service import compute_order_eta
from app.services.location_service import find_nearby_eligible_riders
from app.services.tracking_service import publish_tracking_event

logger = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _acquire_dispatch_lock(order_id: str) -> bool:
    """Acquire a short-lived Redis lock to prevent duplicate dispatch workers from racing."""
    try:
        redis_client = get_redis_client()
        return bool(redis_client.set(f"dispatch_lock:{order_id}", "1", nx=True, ex=10))
    except Exception:
        return True


def _release_dispatch_lock(order_id: str) -> None:
    try:
        redis_client = get_redis_client()
        redis_client.delete(f"dispatch_lock:{order_id}")
    except Exception:
        pass


def _schedule_offer_expiration(offer_id: str, delay_seconds: int) -> None:
    """Schedule Celery timeout task for an offer when running with an async broker."""
    from app.workers.celery_app import celery_app
    from app.workers.offer_worker import expire_offer_task

    if celery_app.conf.task_always_eager:
        return
    try:
        expire_offer_task.apply_async(args=[offer_id], countdown=delay_seconds)
    except Exception as exc:
        logger.warning("Could not schedule offer timeout for %s: %s", offer_id, exc)


def _enqueue_redispatch(order_id: str) -> None:
    from app.workers.dispatch_worker import dispatch_order_task

    try:
        dispatch_order_task.delay(order_id)
    except Exception as exc:
        logger.warning("Could not enqueue redispatch for order %s: %s", order_id, exc)


def dispatch_order(db: Session, order_id: uuid.UUID) -> RiderOffer | None:
    """Find the nearest eligible rider and create a 30-second delivery offer."""
    order_id_str = str(order_id)
    if not _acquire_dispatch_lock(order_id_str):
        logger.info("Dispatch lock already held for order %s; skipping duplicate job", order_id_str)
        return None

    try:
        stmt = (
            db.query(Order)
            .options(selectinload(Order.restaurant))
            .filter(Order.id == order_id)
        )
        if is_postgres(db):
            stmt = stmt.with_for_update()
        order = stmt.first()

        if order is None or order.status != "READY" or order.rider_id is not None:
            return None

        existing_assignment = (
            db.query(RiderAssignment)
            .filter(RiderAssignment.order_id == order.id)
            .first()
        )
        if existing_assignment is not None:
            return None

        now = utcnow()
        pending_offers = (
            db.query(RiderOffer)
            .filter(RiderOffer.order_id == order.id, RiderOffer.status == "PENDING")
            .all()
        )
        for pending in pending_offers:
            if _ensure_utc(pending.expires_at) > now:
                # Active non-expired offer already exists; do not duplicate
                return pending
            pending.status = "EXPIRED"
            pending.responded_at = now

        # Exclude riders who already received an offer for this order
        prior_offers = (
            db.query(RiderOffer.rider_id)
            .filter(RiderOffer.order_id == order.id)
            .all()
        )
        excluded_ids = {row[0] for row in prior_offers}

        rest = order.restaurant
        if rest is None:
            return None

        # Count active pending offers per rider so burst dispatches spread across available capacity
        from sqlalchemy import func as sa_func

        pending_counts_rows = (
            db.query(RiderOffer.rider_id, sa_func.count(RiderOffer.id))
            .filter(RiderOffer.status == "PENDING", RiderOffer.expires_at > now)
            .group_by(RiderOffer.rider_id)
            .all()
        )
        pending_by_rider = {row[0]: int(row[1]) for row in pending_counts_rows}

        selected_rider: Rider | None = None
        radius = float(settings.DISPATCH_RADIUS_KM)
        max_radius = max(radius, float(settings.MAX_DISPATCH_RADIUS_KM))
        step_km = 5.0

        while radius <= max_radius:
            candidates = find_nearby_eligible_riders(
                db,
                lat=rest.lat,
                lng=rest.lng,
                radius_km=radius,
                excluded_rider_ids=excluded_ids,
            )
            if candidates:
                unreserved = [
                    (r, d)
                    for r, d in candidates
                    if (r.active_orders_count + pending_by_rider.get(r.id, 0)) < r.capacity
                ]
                pool = unreserved if unreserved else candidates
                pool.sort(
                    key=lambda pair: (
                        round(pair[1], 4),
                        pair[0].active_orders_count + pending_by_rider.get(pair[0].id, 0),
                    )
                )
                selected_rider = pool[0][0]
                break
            radius += step_km

        if selected_rider is None:
            db.commit()
            return None

        expires_at = now + timedelta(seconds=settings.OFFER_TIMEOUT_SECONDS)
        offer = RiderOffer(
            order_id=order.id,
            rider_id=selected_rider.id,
            status="PENDING",
            expires_at=expires_at,
        )
        try:
            db.add(offer)
            db.commit()
            db.refresh(offer)
        except IntegrityError:
            db.rollback()
            existing = (
                db.query(RiderOffer)
                .filter(
                    RiderOffer.order_id == order.id,
                    RiderOffer.rider_id == selected_rider.id,
                    RiderOffer.status == "PENDING",
                )
                .first()
            )
            return existing

        _schedule_offer_expiration(str(offer.id), settings.OFFER_TIMEOUT_SECONDS)
        return offer
    finally:
        _release_dispatch_lock(order_id_str)


def list_rider_offers(
    db: Session,
    auth: AuthContext,
    rider_id: uuid.UUID,
) -> RiderOffersResponse:
    """Return active, non-expired pending offers for the authenticated rider."""
    if auth.role == UserRole.RIDER and auth.actor_id != rider_id:
        raise ForbiddenError("Riders can only view their own offers")
    if auth.role not in (UserRole.RIDER, UserRole.ADMIN):
        raise ForbiddenError("Insufficient permissions")

    rider = db.get(Rider, rider_id)
    if rider is None:
        raise NotFoundError("Rider not found", code="RIDER_NOT_FOUND")

    now = utcnow()
    offers = (
        db.query(RiderOffer)
        .join(Order, RiderOffer.order_id == Order.id)
        .filter(
            RiderOffer.rider_id == rider_id,
            RiderOffer.status == "PENDING",
            RiderOffer.expires_at > now,
            Order.status == "READY",
            Order.rider_id.is_(None),
        )
        .order_by(RiderOffer.created_at.asc())
        .all()
    )
    return RiderOffersResponse(
        offers=[
            OfferItem(offer_id=str(o.id), order_id=str(o.order_id))
            for o in offers
        ]
    )


def accept_offer(
    db: Session,
    auth: AuthContext,
    rider_id: uuid.UUID,
    offer_id: uuid.UUID,
) -> OfferActionResponse:
    """Atomically accept a delivery offer with DB locks, constraints, and capacity checks."""
    if auth.role != UserRole.RIDER or auth.actor_id != rider_id:
        raise ForbiddenError("Only the intended rider can accept this offer")

    offer = db.get(RiderOffer, offer_id)
    if offer is None:
        raise NotFoundError("Offer not found", code="OFFER_NOT_FOUND")
    if offer.rider_id != rider_id:
        raise ForbiddenError("This offer belongs to another rider")

    now = utcnow()

    try:
        # Lock order, rider, and offer rows on PostgreSQL in deterministic order
        order_q = (
            db.query(Order)
            .options(selectinload(Order.restaurant))
            .filter(Order.id == offer.order_id)
        )
        rider_q = db.query(Rider).filter(Rider.id == rider_id)
        offer_q = db.query(RiderOffer).filter(RiderOffer.id == offer_id)

        if is_postgres(db):
            order_q = order_q.with_for_update()
            rider_q = rider_q.with_for_update()
            offer_q = offer_q.with_for_update()

        order = order_q.first()
        rider = rider_q.first()
        locked_offer = offer_q.first()

        if order is None or rider is None or locked_offer is None:
            raise NotFoundError("Order, rider, or offer not found")

        if locked_offer.status != "PENDING":
            raise ConflictError(
                f"Offer is already {locked_offer.status}",
                code="OFFER_NOT_PENDING",
            )

        if _ensure_utc(locked_offer.expires_at) <= now:
            locked_offer.status = "EXPIRED"
            locked_offer.responded_at = now
            db.commit()
            raise ConflictError("Offer has expired", code="OFFER_EXPIRED")

        if order.status != "READY" or order.rider_id is not None:
            raise ConflictError(
                "Order is already assigned or not in READY state",
                code="ORDER_ALREADY_ASSIGNED",
            )

        if not rider.is_online:
            raise ConflictError("Offline riders cannot accept offers", code="RIDER_OFFLINE")

        # Atomic conditional increment on rider capacity
        rider_upd = db.execute(
            update(Rider)
            .where(
                Rider.id == rider.id,
                Rider.is_online.is_(True),
                Rider.active_orders_count < Rider.capacity,
            )
            .values(active_orders_count=Rider.active_orders_count + 1)
        )
        if rider_upd.rowcount != 1:
            db.execute(
                update(RiderOffer)
                .where(RiderOffer.id == locked_offer.id, RiderOffer.status == "PENDING")
                .values(status="REJECTED", responded_at=now)
            )
            db.commit()
            _enqueue_redispatch(str(order.id))
            raise ConflictError(
                "Rider capacity limit reached",
                code="CAPACITY_EXCEEDED",
            )

        # Atomic conditional assignment on order
        order_upd = db.execute(
            update(Order)
            .where(
                Order.id == order.id,
                Order.status == "READY",
                Order.rider_id.is_(None),
            )
            .values(rider_id=rider.id)
        )
        if order_upd.rowcount != 1:
            db.rollback()
            raise ConflictError(
                "Order has already been assigned to another rider",
                code="ORDER_ALREADY_ASSIGNED",
            )

        # Atomic conditional update on offer
        offer_upd = db.execute(
            update(RiderOffer)
            .where(
                RiderOffer.id == locked_offer.id,
                RiderOffer.status == "PENDING",
            )
            .values(status="ACCEPTED", responded_at=now)
        )
        if offer_upd.rowcount != 1:
            db.rollback()
            raise ConflictError("Offer is no longer pending", code="OFFER_NOT_PENDING")

        # Authoritative unique assignment record (unique constraint on order_id)
        assignment = RiderAssignment(
            order_id=order.id,
            rider_id=rider.id,
            offer_id=locked_offer.id,
            status="ACTIVE",
            assigned_at=now,
        )
        db.add(assignment)

        # Cancel any remaining pending offers on this order
        db.execute(
            update(RiderOffer)
            .where(
                RiderOffer.order_id == order.id,
                RiderOffer.id != locked_offer.id,
                RiderOffer.status == "PENDING",
            )
            .values(status="CANCELLED", responded_at=now)
        )

        # Refresh ETA with rider location
        eta = compute_order_eta(
            order,
            restaurant=order.restaurant,
            rider_lat=rider.current_lat,
            rider_lng=rider.current_lng,
        )
        db.execute(
            update(Order)
            .where(Order.id == order.id)
            .values(eta_minutes=eta)
        )

        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError(
            "Order has already been assigned to another rider",
            code="ORDER_ALREADY_ASSIGNED",
        ) from None

    publish_tracking_event(
        str(order.id),
        "rider_assigned",
        {"order_id": str(order.id), "rider_id": str(rider.id)},
    )
    if rider.current_lat is not None and rider.current_lng is not None:
        publish_tracking_event(
            str(order.id),
            "rider_location",
            {"lat": rider.current_lat, "lng": rider.current_lng},
        )
    publish_tracking_event(str(order.id), "eta_update", {"eta_minutes": eta})

    return OfferActionResponse(
        offer_id=str(offer.id),
        order_id=str(order.id),
        status="ACCEPTED",
        assigned=True,
        rider_id=str(rider.id),
    )


def reject_offer(
    db: Session,
    auth: AuthContext,
    rider_id: uuid.UUID,
    offer_id: uuid.UUID,
) -> OfferActionResponse:
    """Reject a pending delivery offer and immediately trigger reassignment."""
    if auth.role != UserRole.RIDER or auth.actor_id != rider_id:
        raise ForbiddenError("Only the intended rider can reject this offer")

    offer = db.get(RiderOffer, offer_id)
    if offer is None:
        raise NotFoundError("Offer not found", code="OFFER_NOT_FOUND")
    if offer.rider_id != rider_id:
        raise ForbiddenError("This offer belongs to another rider")

    now = utcnow()
    upd = db.execute(
        update(RiderOffer)
        .where(RiderOffer.id == offer.id, RiderOffer.status == "PENDING")
        .values(status="REJECTED", responded_at=now)
    )
    if upd.rowcount != 1:
        db.rollback()
        raise ConflictError(
            f"Offer cannot be rejected (status: {offer.status})",
            code="OFFER_NOT_PENDING",
        )
    db.commit()

    _enqueue_redispatch(str(offer.order_id))

    return OfferActionResponse(
        offer_id=str(offer.id),
        order_id=str(offer.order_id),
        status="REJECTED",
        assigned=False,
        rider_id=str(rider_id),
    )


def expire_single_offer(db: Session, offer_id: uuid.UUID, now: datetime | None = None) -> bool:
    """Expire one timed-out offer and trigger dispatch to the next rider."""
    ref_time = now or utcnow()
    offer = db.get(RiderOffer, offer_id)
    if offer is None or offer.status != "PENDING":
        return False

    if _ensure_utc(offer.expires_at) > ref_time:
        return False

    upd = db.execute(
        update(RiderOffer)
        .where(RiderOffer.id == offer.id, RiderOffer.status == "PENDING")
        .values(status="EXPIRED", responded_at=ref_time)
    )
    db.commit()
    if upd.rowcount == 1:
        order = db.get(Order, offer.order_id)
        if order is not None and order.status == "READY" and order.rider_id is None:
            dispatch_order(db, order.id)
        return True
    return False


def expire_stale_offers(db: Session, now: datetime | None = None) -> int:
    """Sweep all expired pending offers and reassign unassigned READY orders."""
    ref_time = now or utcnow()
    expired_offers = (
        db.query(RiderOffer)
        .filter(RiderOffer.status == "PENDING", RiderOffer.expires_at <= ref_time)
        .all()
    )
    if not expired_offers:
        return 0

    order_ids: set[uuid.UUID] = set()
    expired_count = 0
    for offer in expired_offers:
        upd = db.execute(
            update(RiderOffer)
            .where(RiderOffer.id == offer.id, RiderOffer.status == "PENDING")
            .values(status="EXPIRED", responded_at=ref_time)
        )
        if upd.rowcount == 1:
            expired_count += 1
            order_ids.add(offer.order_id)

    db.commit()

    for order_id in order_ids:
        order = db.get(Order, order_id)
        if order is not None and order.status == "READY" and order.rider_id is None:
            dispatch_order(db, order_id)

    return expired_count

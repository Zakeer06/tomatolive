"""Rider geolocation ingestion, Redis GEO indexing, and offline detection."""

from datetime import datetime, timedelta, timezone
import logging
import uuid

from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.core.exceptions import ForbiddenError, NotFoundError
from app.core.permissions import UserRole
from app.database import get_redis_client
from app.dependencies import AuthContext
from app.models.location import RiderLocation
from app.models.order import Order
from app.models.rider import Rider
from app.schemas.rider import LocationUpdateRequest, LocationUpdateResponse
from app.services.eta_service import compute_order_eta
from app.services.tracking_service import publish_tracking_event
from app.utils.geo import haversine_km
from app.utils.validators import validate_coordinates

logger = logging.getLogger(__name__)

RIDERS_GEO_KEY = "riders:geo"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _rider_loc_hash_key(rider_id: uuid.UUID | str) -> str:
    return f"rider:loc:{rider_id}"


def set_rider_geo(rider_id: uuid.UUID | str, lat: float, lng: float, last_seen: datetime) -> None:
    """Store latest rider coordinates in Redis GEO and hash metadata."""
    try:
        redis_client = get_redis_client()
        redis_client.geoadd(RIDERS_GEO_KEY, (float(lng), float(lat), str(rider_id)))
        redis_client.hset(
            _rider_loc_hash_key(rider_id),
            mapping={
                "lat": str(lat),
                "lng": str(lng),
                "last_seen": last_seen.isoformat(),
            },
        )
        redis_client.expire(_rider_loc_hash_key(rider_id), settings.RIDER_OFFLINE_SECONDS * 4)
    except Exception as exc:
        logger.warning("Failed to update Redis GEO for rider %s: %s", rider_id, exc)


def remove_rider_geo(rider_id: uuid.UUID | str) -> None:
    """Remove an offline rider from the active Redis GEO index."""
    try:
        redis_client = get_redis_client()
        redis_client.zrem(RIDERS_GEO_KEY, str(rider_id))
    except Exception as exc:
        logger.warning("Failed to remove rider %s from Redis GEO: %s", rider_id, exc)


def get_rider_latest_coords(db: Session, rider_id: uuid.UUID) -> tuple[float, float] | None:
    """Read rider's latest coordinates from Redis first, falling back to DB."""
    try:
        redis_client = get_redis_client()
        data = redis_client.hgetall(_rider_loc_hash_key(rider_id))
        if data and "lat" in data and "lng" in data:
            return float(data["lat"]), float(data["lng"])
    except Exception:
        pass

    rider = db.get(Rider, rider_id)
    if rider and rider.current_lat is not None and rider.current_lng is not None:
        return rider.current_lat, rider.current_lng
    return None


def update_rider_location(
    db: Session,
    auth: AuthContext,
    rider_id: uuid.UUID,
    req: LocationUpdateRequest,
) -> LocationUpdateResponse:
    """Ingest rider GPS ping, update Redis GEO, persist selective checkpoints, and emit SSE."""
    if auth.role != UserRole.RIDER or auth.actor_id != rider_id:
        raise ForbiddenError("Riders can only update their own location")

    lat, lng = validate_coordinates(req.lat, req.lng)
    rider = db.get(Rider, rider_id)
    if rider is None:
        raise NotFoundError("Rider not found", code="RIDER_NOT_FOUND")

    now = utcnow()
    rider.current_lat = lat
    rider.current_lng = lng
    rider.last_seen = now
    rider.is_online = True

    # Persist selective location checkpoint only when rider moved >= 200m or >= 60s elapsed
    last_checkpoint = (
        db.query(RiderLocation)
        .filter(RiderLocation.rider_id == rider.id)
        .order_by(RiderLocation.recorded_at.desc())
        .first()
    )
    should_persist = False
    if last_checkpoint is None:
        should_persist = True
    else:
        recorded_at = last_checkpoint.recorded_at
        if recorded_at.tzinfo is None:
            recorded_at = recorded_at.replace(tzinfo=timezone.utc)
        elapsed = (now - recorded_at).total_seconds()
        moved_km = haversine_km(last_checkpoint.lat, last_checkpoint.lng, lat, lng)
        if elapsed >= 60.0 or moved_km >= 0.2:
            should_persist = True

    if should_persist:
        db.add(RiderLocation(rider_id=rider.id, lat=lat, lng=lng, recorded_at=now))

    # Update ETA for active orders assigned to this rider
    active_orders = (
        db.query(Order)
        .options(selectinload(Order.restaurant))
        .filter(
            Order.rider_id == rider.id,
            Order.status.in_(["READY", "PICKED_UP"]),
        )
        .all()
    )
    eta_updates: list[tuple[str, int]] = []
    for order in active_orders:
        new_eta = compute_order_eta(
            order, restaurant=order.restaurant, rider_lat=lat, rider_lng=lng
        )
        order.eta_minutes = new_eta
        eta_updates.append((str(order.id), new_eta))

    db.commit()

    set_rider_geo(rider.id, lat, lng, now)

    for order_id_str, new_eta in eta_updates:
        publish_tracking_event(order_id_str, "rider_location", {"lat": lat, "lng": lng})
        publish_tracking_event(order_id_str, "eta_update", {"eta_minutes": new_eta})

    return LocationUpdateResponse(
        rider_id=str(rider.id),
        lat=lat,
        lng=lng,
        last_seen=now,
        is_online=True,
    )


def find_nearby_eligible_riders(
    db: Session,
    lat: float,
    lng: float,
    radius_km: float,
    excluded_rider_ids: set[uuid.UUID] | None = None,
) -> list[tuple[Rider, float]]:
    """Return available online riders within radius_km sorted by ascending distance."""
    excluded = excluded_rider_ids or set()
    now = utcnow()
    cutoff = now - timedelta(seconds=settings.RIDER_OFFLINE_SECONDS)

    geo_distances: dict[str, float] = {}
    try:
        redis_client = get_redis_client()
        results = redis_client.georadius(
            RIDERS_GEO_KEY,
            float(lng),
            float(lat),
            float(radius_km),
            unit="km",
            withdist=True,
            sort="ASC",
        )
        for member, dist in results:
            geo_distances[str(member)] = float(dist)
    except Exception as exc:
        logger.warning("Redis GEORADIUS lookup failed, falling back to DB query: %s", exc)

    if geo_distances:
        candidate_ids = []
        for rid_str in geo_distances:
            try:
                rid_uuid = uuid.UUID(rid_str)
                if rid_uuid not in excluded:
                    candidate_ids.append(rid_uuid)
            except ValueError:
                continue

        if candidate_ids:
            riders = (
                db.query(Rider)
                .filter(
                    Rider.id.in_(candidate_ids),
                    Rider.is_online.is_(True),
                    Rider.active_orders_count < Rider.capacity,
                )
                .all()
            )
            eligible: list[tuple[Rider, float]] = []
            for rider in riders:
                if rider.last_seen is not None:
                    ls = (
                        rider.last_seen
                        if rider.last_seen.tzinfo is not None
                        else rider.last_seen.replace(tzinfo=timezone.utc)
                    )
                    if ls < cutoff:
                        continue
                dist = geo_distances.get(str(rider.id), 9999.0)
                eligible.append((rider, dist))
            eligible.sort(key=lambda pair: pair[1])
            if eligible:
                return eligible

    # Fallback: query DB directly and sync Redis GEO
    riders = (
        db.query(Rider)
        .filter(
            Rider.is_online.is_(True),
            Rider.active_orders_count < Rider.capacity,
            Rider.current_lat.isnot(None),
            Rider.current_lng.isnot(None),
        )
        .all()
    )
    eligible_db: list[tuple[Rider, float]] = []
    for rider in riders:
        if rider.id in excluded:
            continue
        if rider.last_seen is not None:
            ls = (
                rider.last_seen
                if rider.last_seen.tzinfo is not None
                else rider.last_seen.replace(tzinfo=timezone.utc)
            )
            if ls < cutoff:
                continue
        dist = haversine_km(lat, lng, rider.current_lat, rider.current_lng)
        if dist <= radius_km:
            eligible_db.append((rider, dist))
            set_rider_geo(rider.id, rider.current_lat, rider.current_lng, rider.last_seen or now)

    eligible_db.sort(key=lambda pair: pair[1])
    return eligible_db


def mark_stale_riders_offline(db: Session, now: datetime | None = None) -> int:
    """Mark riders inactive for >= RIDER_OFFLINE_SECONDS as OFFLINE and remove from GEO."""
    ref_time = now or utcnow()
    cutoff = ref_time - timedelta(seconds=settings.RIDER_OFFLINE_SECONDS)

    stale_riders = (
        db.query(Rider)
        .filter(
            Rider.is_online.is_(True),
            (Rider.last_seen.is_(None)) | (Rider.last_seen < cutoff),
        )
        .all()
    )
    if not stale_riders:
        return 0

    for rider in stale_riders:
        rider.is_online = False
        remove_rider_geo(rider.id)

    db.commit()
    return len(stale_riders)

"""Automated evaluation hooks and operational metrics/health endpoints."""

from datetime import datetime, timezone
import math
import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import settings
from app.core.exceptions import NotFoundError
from app.core.permissions import UserRole
from app.core.security import create_access_token, hash_password
from app.database import get_db
from app.dependencies import AuthContext, require_roles
from app.models.customer import Customer
from app.models.offer import RiderAssignment, RiderOffer
from app.models.order import Order
from app.models.restaurant import MenuItem, Restaurant
from app.models.rider import Rider
from app.models.user import User
from app.services.location_service import set_rider_geo

router = APIRouter(tags=["Evaluation & Ops"])


class NearCoordinates(BaseModel):
    lat: float = Field(ge=-90.0, le=90.0)
    lng: float = Field(ge=-180.0, le=180.0)


class EvalActorsRequest(BaseModel):
    riders: int = Field(default=10, ge=0, le=1000)
    restaurants: int = Field(default=2, ge=0, le=200)
    customers: int = Field(default=5, ge=0, le=500)
    near: NearCoordinates
    rider_capacity: int = Field(default=2, ge=1, le=20)


class EvalRiderOut(BaseModel):
    id: str
    token: str
    capacity: int


class EvalActorOut(BaseModel):
    id: str
    token: str


class EvalActorsResponse(BaseModel):
    riders: list[EvalRiderOut]
    restaurants: list[EvalActorOut]
    customers: list[EvalActorOut]


def _offset_coords(lat: float, lng: float, index: int) -> tuple[float, float]:
    """Generate small deterministic coordinate offsets (~100m-1.5km) around a center."""
    angle = (index * 137.5) * math.pi / 180.0
    radius_deg = 0.001 + (index % 12) * 0.001
    new_lat = max(-89.9, min(89.9, lat + radius_deg * math.sin(angle)))
    new_lng = max(-179.9, min(179.9, lng + radius_deg * math.cos(angle)))
    return round(new_lat, 6), round(new_lng, 6)


@router.post("/api/eval/actors", response_model=EvalActorsResponse)
def create_eval_actors(
    payload: EvalActorsRequest,
    db: Session = Depends(get_db),
) -> EvalActorsResponse:
    """Create real actors, tokens, and initial Redis GEO coordinates for automated evaluation."""
    if not settings.ENABLE_EVAL_ENDPOINTS:
        raise NotFoundError("Not found")

    batch_tag = uuid.uuid4().hex[:8]
    now = datetime.now(timezone.utc)
    shared_hash = hash_password("EvalPass123!")

    created_riders: list[tuple[Rider, User, float, float]] = []
    created_restaurants: list[tuple[Restaurant, User]] = []
    created_customers: list[tuple[Customer, User]] = []

    for i in range(payload.riders):
        r_lat, r_lng = _offset_coords(payload.near.lat, payload.near.lng, i)
        user = User(
            id=uuid.uuid4(),
            email=f"eval_rider_{batch_tag}_{i}@tomato.test",
            password_hash=shared_hash,
            full_name=f"Eval Rider {i}",
            role=UserRole.RIDER.value,
            is_active=True,
        )
        rider = Rider(
            id=uuid.uuid4(),
            user_id=user.id,
            vehicle_type="BIKE",
            capacity=payload.rider_capacity,
            active_orders_count=0,
            is_online=True,
            current_lat=r_lat,
            current_lng=r_lng,
            last_seen=now,
        )
        db.add(user)
        db.add(rider)
        created_riders.append((rider, user, r_lat, r_lng))

    for i in range(payload.restaurants):
        rest_lat, rest_lng = _offset_coords(payload.near.lat, payload.near.lng, i + 100)
        user = User(
            id=uuid.uuid4(),
            email=f"eval_rest_{batch_tag}_{i}@tomato.test",
            password_hash=shared_hash,
            full_name=f"Eval Restaurant {i}",
            role=UserRole.RESTAURANT.value,
            is_active=True,
        )
        restaurant = Restaurant(
            id=uuid.uuid4(),
            user_id=user.id,
            name=f"Eval Kitchen {i}",
            address=f"Street {i}, Near Eval Hub",
            lat=rest_lat,
            lng=rest_lng,
            is_open=True,
        )
        db.add(user)
        db.add(restaurant)
        db.add_all(
            [
                MenuItem(restaurant_id=restaurant.id, name="Tomato Signature Bowl", price=250.00),
                MenuItem(restaurant_id=restaurant.id, name="Margherita Pizza", price=300.00),
                MenuItem(restaurant_id=restaurant.id, name="Classic Burger", price=150.00),
            ]
        )
        created_restaurants.append((restaurant, user))

    for i in range(payload.customers):
        cust_lat, cust_lng = _offset_coords(payload.near.lat, payload.near.lng, i + 200)
        user = User(
            id=uuid.uuid4(),
            email=f"eval_cust_{batch_tag}_{i}@tomato.test",
            password_hash=shared_hash,
            full_name=f"Eval Customer {i}",
            role=UserRole.CUSTOMER.value,
            is_active=True,
        )
        customer = Customer(
            id=uuid.uuid4(),
            user_id=user.id,
            phone="9999999999",
            default_address=f"Apt {i}, Eval Residency",
            lat=cust_lat,
            lng=cust_lng,
        )
        db.add(user)
        db.add(customer)
        created_customers.append((customer, user))

    db.commit()

    riders_out: list[EvalRiderOut] = []
    for rider, user, r_lat, r_lng in created_riders:
        set_rider_geo(rider.id, r_lat, r_lng, now)
        token = create_access_token(
            subject=str(user.id), role=UserRole.RIDER.value, actor_id=str(rider.id)
        )
        riders_out.append(
            EvalRiderOut(id=str(rider.id), token=token, capacity=rider.capacity)
        )

    restaurants_out: list[EvalActorOut] = []
    for restaurant, user in created_restaurants:
        token = create_access_token(
            subject=str(user.id),
            role=UserRole.RESTAURANT.value,
            actor_id=str(restaurant.id),
        )
        restaurants_out.append(EvalActorOut(id=str(restaurant.id), token=token))

    customers_out: list[EvalActorOut] = []
    for customer, user in created_customers:
        token = create_access_token(
            subject=str(user.id),
            role=UserRole.CUSTOMER.value,
            actor_id=str(customer.id),
        )
        customers_out.append(EvalActorOut(id=str(customer.id), token=token))

    return EvalActorsResponse(
        riders=riders_out,
        restaurants=restaurants_out,
        customers=customers_out,
    )


@router.get("/api/health")
def health_check() -> dict[str, str]:
    """Liveness health check."""
    return {"status": "ok", "service": settings.APP_NAME}


@router.get("/api/admin/metrics")
def admin_metrics(
    _auth: AuthContext = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    """Operational metrics for admin monitoring."""
    return {
        "total_orders": db.query(Order).count(),
        "ready_orders": db.query(Order).filter(Order.status == "READY").count(),
        "active_assignments": db.query(RiderAssignment)
        .filter(RiderAssignment.status == "ACTIVE")
        .count(),
        "pending_offers": db.query(RiderOffer).filter(RiderOffer.status == "PENDING").count(),
        "online_riders": db.query(Rider).filter(Rider.is_online.is_(True)).count(),
    }

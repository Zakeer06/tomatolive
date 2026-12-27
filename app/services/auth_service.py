"""Authentication and user registration business logic."""

from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, UnauthorizedError
from app.core.permissions import UserRole
from app.core.security import create_access_token, hash_password, verify_password
from app.models.customer import Customer
from app.models.restaurant import MenuItem, Restaurant
from app.models.rider import Rider
from app.models.user import User
from app.schemas.auth import LoginRequest, RegisterRequest, TokenResponse


def register_user(db: Session, req: RegisterRequest) -> TokenResponse:
    """Register a user and create their role-specific profile."""
    normalized_email = req.email.lower().strip()
    existing = db.query(User).filter(User.email == normalized_email).first()
    if existing is not None:
        raise ConflictError("An account with this email already exists", code="EMAIL_EXISTS")

    user = User(
        email=normalized_email,
        password_hash=hash_password(req.password),
        full_name=req.full_name.strip(),
        role=req.role.value,
        is_active=True,
    )
    db.add(user)
    db.flush()

    actor_id: str | None = None
    if req.role == UserRole.CUSTOMER:
        customer = Customer(
            user_id=user.id,
            phone=req.phone,
            default_address=req.default_address or req.address,
            lat=req.lat if req.lat is not None else 17.3850,
            lng=req.lng if req.lng is not None else 78.4867,
        )
        db.add(customer)
        db.flush()
        actor_id = str(customer.id)
    elif req.role == UserRole.RESTAURANT:
        restaurant = Restaurant(
            user_id=user.id,
            name=(req.restaurant_name or req.full_name).strip(),
            address=req.address or "",
            lat=req.lat if req.lat is not None else 17.3850,
            lng=req.lng if req.lng is not None else 78.4867,
            is_open=True,
        )
        db.add(restaurant)
        db.flush()
        # Seed default menu items so newly registered restaurants are immediately orderable
        db.add_all(
            [
                MenuItem(restaurant_id=restaurant.id, name="Tomato Signature Bowl", price=250.00),
                MenuItem(restaurant_id=restaurant.id, name="Margherita Pizza", price=300.00),
                MenuItem(restaurant_id=restaurant.id, name="Classic Burger", price=150.00),
            ]
        )
        actor_id = str(restaurant.id)
    elif req.role == UserRole.RIDER:
        rider = Rider(
            user_id=user.id,
            vehicle_type=req.vehicle_type or "BIKE",
            capacity=req.capacity,
            active_orders_count=0,
            is_online=True,
            current_lat=req.lat,
            current_lng=req.lng,
        )
        db.add(rider)
        db.flush()
        actor_id = str(rider.id)

    db.commit()
    token = create_access_token(subject=str(user.id), role=user.role, actor_id=actor_id)
    return TokenResponse(
        access_token=token,
        user_id=str(user.id),
        role=user.role,
        actor_id=actor_id,
    )


def authenticate_user(db: Session, req: LoginRequest) -> TokenResponse:
    """Validate credentials and issue a JWT access token."""
    normalized_email = req.email.lower().strip()
    user = db.query(User).filter(User.email == normalized_email).first()
    if user is None or not verify_password(req.password, user.password_hash):
        raise UnauthorizedError("Invalid email or password", code="INVALID_CREDENTIALS")
    if not user.is_active:
        raise UnauthorizedError("User account is disabled", code="ACCOUNT_DISABLED")

    actor_id: str | None = None
    if user.role == UserRole.CUSTOMER.value and user.customer_profile:
        actor_id = str(user.customer_profile.id)
    elif user.role == UserRole.RESTAURANT.value and user.restaurant_profile:
        actor_id = str(user.restaurant_profile.id)
    elif user.role == UserRole.RIDER.value and user.rider_profile:
        actor_id = str(user.rider_profile.id)

    token = create_access_token(subject=str(user.id), role=user.role, actor_id=actor_id)
    return TokenResponse(
        access_token=token,
        user_id=str(user.id),
        role=user.role,
        actor_id=actor_id,
    )

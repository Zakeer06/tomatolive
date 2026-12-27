"""FastAPI dependencies for authentication, authorization, and database sessions."""

from dataclasses import dataclass
import uuid

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.core.permissions import UserRole
from app.core.security import decode_access_token
from app.database import get_db
from app.models.customer import Customer
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass
class AuthContext:
    """Authenticated user and resolved role-specific actor profile ID."""

    user: User
    role: UserRole
    actor_id: uuid.UUID | None


def get_current_auth(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> AuthContext:
    """Authenticate Bearer JWT and resolve the user and actor profile."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("Authentication required")

    payload = decode_access_token(credentials.credentials)
    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except ValueError as exc:
        raise UnauthorizedError("Invalid authentication token") from exc

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise UnauthorizedError("User account not found or inactive")

    role = UserRole(user.role)
    actor_id: uuid.UUID | None = None
    if role == UserRole.CUSTOMER:
        profile = db.query(Customer).filter(Customer.user_id == user.id).first()
        actor_id = profile.id if profile else None
    elif role == UserRole.RESTAURANT:
        profile = db.query(Restaurant).filter(Restaurant.user_id == user.id).first()
        actor_id = profile.id if profile else None
    elif role == UserRole.RIDER:
        profile = db.query(Rider).filter(Rider.user_id == user.id).first()
        actor_id = profile.id if profile else None

    return AuthContext(user=user, role=role, actor_id=actor_id)


def require_roles(*allowed_roles: UserRole):
    """Dependency factory enforcing that the authenticated user has an allowed role."""

    def _checker(auth: AuthContext = Depends(get_current_auth)) -> AuthContext:
        if auth.role not in allowed_roles:
            raise ForbiddenError(
                f"Role {auth.role.value} is not authorized for this operation"
            )
        return auth

    return _checker

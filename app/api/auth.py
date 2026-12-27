"""Authentication API endpoints."""

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import AuthContext, get_current_auth
from app.schemas.auth import LoginRequest, RegisterRequest, TokenResponse, UserMeResponse
from app.services.auth_service import authenticate_user, register_user

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)) -> TokenResponse:
    """Register a new user (CUSTOMER, RESTAURANT, RIDER, or ADMIN)."""
    return register_user(db, payload)


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> TokenResponse:
    """Authenticate with email and password and receive a JWT access token."""
    return authenticate_user(db, payload)


@router.get("/me", response_model=UserMeResponse)
def me(auth: AuthContext = Depends(get_current_auth)) -> UserMeResponse:
    """Return the authenticated user's profile."""
    return UserMeResponse(
        id=str(auth.user.id),
        email=auth.user.email,
        full_name=auth.user.full_name,
        role=auth.user.role,
        actor_id=str(auth.actor_id) if auth.actor_id else None,
        is_active=auth.user.is_active,
        created_at=auth.user.created_at,
    )

"""Authentication and user profile schemas."""

from datetime import datetime
from pydantic import BaseModel, EmailStr, Field

from app.core.permissions import UserRole


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=6, max_length=128)
    full_name: str = Field(min_length=1, max_length=255)
    role: UserRole = UserRole.CUSTOMER
    phone: str | None = Field(default=None, max_length=32)
    default_address: str | None = Field(default=None, max_length=500)
    restaurant_name: str | None = Field(default=None, max_length=255)
    address: str | None = Field(default=None, max_length=500)
    lat: float | None = Field(default=17.3850, ge=-90.0, le=90.0)
    lng: float | None = Field(default=78.4867, ge=-180.0, le=180.0)
    vehicle_type: str | None = Field(default="BIKE", max_length=64)
    capacity: int = Field(default=2, ge=1, le=10)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    role: str
    actor_id: str | None = None


class UserMeResponse(BaseModel):
    id: str
    email: EmailStr
    full_name: str
    role: str
    actor_id: str | None = None
    is_active: bool
    created_at: datetime

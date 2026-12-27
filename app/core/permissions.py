"""Role definitions and authorization helpers."""

from enum import Enum


class UserRole(str, Enum):
    """Supported platform user roles."""

    CUSTOMER = "CUSTOMER"
    RESTAURANT = "RESTAURANT"
    RIDER = "RIDER"
    ADMIN = "ADMIN"

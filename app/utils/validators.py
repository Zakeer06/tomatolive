"""Coordinate and input validation helpers."""

from app.core.exceptions import BadRequestError


def validate_coordinates(lat: float, lng: float) -> tuple[float, float]:
    """Ensure latitude and longitude are finite and within WGS84 bounds."""
    if not (-90.0 <= lat <= 90.0):
        raise BadRequestError("Latitude must be between -90 and 90", code="INVALID_COORDINATES")
    if not (-180.0 <= lng <= 180.0):
        raise BadRequestError("Longitude must be between -180 and 180", code="INVALID_COORDINATES")
    return float(lat), float(lng)

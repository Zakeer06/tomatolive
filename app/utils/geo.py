"""Geospatial distance and ETA calculation helpers."""

import math


EARTH_RADIUS_KM = 6371.0088


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Calculate great-circle distance in kilometers between two WGS84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_KM * c


def travel_minutes(distance_km: float, speed_kmh: float = 25.0) -> int:
    """Convert distance in km to integer travel minutes at a given speed."""
    if distance_km <= 0:
        return 1
    effective_speed = max(5.0, float(speed_kmh))
    minutes = math.ceil((distance_km / effective_speed) * 60.0)
    return max(1, minutes)

"""Coordinate-based delivery ETA calculation service."""

from app.config import settings
from app.models.order import Order
from app.models.restaurant import Restaurant
from app.utils.geo import haversine_km, travel_minutes


def compute_order_eta(
    order: Order,
    restaurant: Restaurant | None = None,
    rider_lat: float | None = None,
    rider_lng: float | None = None,
) -> int:
    """Compute realistic ETA in minutes from real coordinates and order status."""
    if order.status in ("DELIVERED", "CANCELLED"):
        return 0

    rest = restaurant or order.restaurant
    if rest is None:
        return 15

    speed = settings.AVERAGE_RIDER_SPEED_KMH
    rest_to_dest_km = haversine_km(rest.lat, rest.lng, order.delivery_lat, order.delivery_lng)
    rest_to_dest_min = travel_minutes(rest_to_dest_km, speed)

    if order.status == "PICKED_UP":
        if rider_lat is not None and rider_lng is not None:
            leg_km = haversine_km(rider_lat, rider_lng, order.delivery_lat, order.delivery_lng)
            return travel_minutes(leg_km, speed)
        return rest_to_dest_min

    if order.status == "READY":
        if rider_lat is not None and rider_lng is not None:
            to_rest_km = haversine_km(rider_lat, rider_lng, rest.lat, rest.lng)
            return travel_minutes(to_rest_km, speed) + rest_to_dest_min + 2
        return rest_to_dest_min + 5

    # PLACED or ACCEPTED: include kitchen preparation buffer
    prep_buffer = 10 if order.status == "PLACED" else 8
    return rest_to_dest_min + prep_buffer

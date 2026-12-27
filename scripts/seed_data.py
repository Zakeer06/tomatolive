"""Seed sample restaurants, customers, and riders for local development."""

from datetime import datetime, timezone
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.permissions import UserRole
from app.core.security import hash_password
from app.database import Base, SessionLocal, engine
from app.models.customer import Customer
from app.models.restaurant import MenuItem, Restaurant
from app.models.rider import Rider
from app.models.user import User
from app.services.location_service import set_rider_geo


def seed() -> None:
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if db.query(Restaurant).count() > 0:
            print("Database already seeded.")
            return

        now = datetime.now(timezone.utc)
        pw_hash = hash_password("Tomato123!")

        rest_user = User(
            email="kitchen@tomato.live",
            password_hash=pw_hash,
            full_name="Hyderabad Spice Kitchen",
            role=UserRole.RESTAURANT.value,
        )
        db.add(rest_user)
        db.flush()
        rest = Restaurant(
            user_id=rest_user.id,
            name="Hyderabad Spice Kitchen",
            address="Banjara Hills, Hyderabad",
            lat=17.4126,
            lng=78.4398,
            is_open=True,
        )
        db.add(rest)
        db.flush()
        db.add_all(
            [
                MenuItem(restaurant_id=rest.id, name="Chicken Biryani", price=250.00),
                MenuItem(restaurant_id=rest.id, name="Paneer Tikka Bowl", price=220.00),
            ]
        )

        cust_user = User(
            email="customer@tomato.live",
            password_hash=pw_hash,
            full_name="Aarav Customer",
            role=UserRole.CUSTOMER.value,
        )
        db.add(cust_user)
        db.flush()
        db.add(
            Customer(
                user_id=cust_user.id,
                phone="9876543210",
                default_address="Hitech City, Hyderabad",
                lat=17.4435,
                lng=78.3772,
            )
        )

        for idx in range(1, 6):
            r_user = User(
                email=f"rider{idx}@tomato.live",
                password_hash=pw_hash,
                full_name=f"Rider {idx}",
                role=UserRole.RIDER.value,
            )
            db.add(r_user)
            db.flush()
            r_lat = 17.4126 + (idx * 0.003)
            r_lng = 78.4398 + (idx * 0.003)
            rider = Rider(
                user_id=r_user.id,
                vehicle_type="BIKE",
                capacity=2,
                active_orders_count=0,
                is_online=True,
                current_lat=r_lat,
                current_lng=r_lng,
                last_seen=now,
            )
            db.add(rider)
            db.flush()
            set_rider_geo(rider.id, r_lat, r_lng, now)

        db.commit()
        print("Seeded 1 restaurant, 1 customer, and 5 online riders.")
    finally:
        db.close()


if __name__ == "__main__":
    seed()

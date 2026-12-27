"""CLI helper to create an initial ADMIN user."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.permissions import UserRole
from app.core.security import hash_password
from app.database import Base, SessionLocal, engine
from app.models.user import User


def main() -> None:
    parser = argparse.ArgumentParser(description="Create an admin user for Tomato Live.")
    parser.add_argument("--email", default="admin@tomato.live")
    parser.add_argument("--password", default="AdminPass123!")
    parser.add_argument("--name", default="Tomato Admin")
    args = parser.parse_args()

    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        existing = db.query(User).filter(User.email == args.email.lower()).first()
        if existing:
            print(f"Admin user already exists: {existing.email} (id={existing.id})")
            return
        admin = User(
            email=args.email.lower(),
            password_hash=hash_password(args.password),
            full_name=args.name,
            role=UserRole.ADMIN.value,
            is_active=True,
        )
        db.add(admin)
        db.commit()
        print(f"Created admin user: {admin.email} (id={admin.id})")
    finally:
        db.close()


if __name__ == "__main__":
    main()

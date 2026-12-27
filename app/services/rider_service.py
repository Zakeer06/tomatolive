"""Rider profile and status helpers."""

import uuid
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.models.rider import Rider


def get_rider_by_id(db: Session, rider_id: uuid.UUID) -> Rider:
    rider = db.get(Rider, rider_id)
    if rider is None:
        raise NotFoundError("Rider not found", code="RIDER_NOT_FOUND")
    return rider

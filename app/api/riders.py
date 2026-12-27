"""Rider endpoints for location updates and delivery offer handling."""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.permissions import UserRole
from app.database import get_db
from app.dependencies import AuthContext, require_roles
from app.schemas.rider import (
    LocationUpdateRequest,
    LocationUpdateResponse,
    OfferActionResponse,
    RiderOffersResponse,
)
from app.services.dispatch_service import accept_offer, list_rider_offers, reject_offer
from app.services.location_service import update_rider_location

router = APIRouter(prefix="/api/riders", tags=["Riders"])


@router.post("/{rider_id}/location", response_model=LocationUpdateResponse)
def post_rider_location(
    rider_id: uuid.UUID,
    payload: LocationUpdateRequest,
    auth: AuthContext = Depends(require_roles(UserRole.RIDER)),
    db: Session = Depends(get_db),
) -> LocationUpdateResponse:
    """Ingest rider GPS ping, update Redis GEO, and broadcast tracking updates."""
    return update_rider_location(db, auth, rider_id, payload)


@router.get("/{rider_id}/offers", response_model=RiderOffersResponse)
def get_rider_offers(
    rider_id: uuid.UUID,
    auth: AuthContext = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> RiderOffersResponse:
    """Fetch active delivery offers for a rider."""
    return list_rider_offers(db, auth, rider_id)


@router.post("/{rider_id}/offers/{offer_id}/accept", response_model=OfferActionResponse)
def post_accept_offer(
    rider_id: uuid.UUID,
    offer_id: uuid.UUID,
    auth: AuthContext = Depends(require_roles(UserRole.RIDER)),
    db: Session = Depends(get_db),
) -> OfferActionResponse:
    """Atomically accept a delivery offer."""
    return accept_offer(db, auth, rider_id, offer_id)


@router.post("/{rider_id}/offers/{offer_id}/reject", response_model=OfferActionResponse)
def post_reject_offer(
    rider_id: uuid.UUID,
    offer_id: uuid.UUID,
    auth: AuthContext = Depends(require_roles(UserRole.RIDER)),
    db: Session = Depends(get_db),
) -> OfferActionResponse:
    """Reject a delivery offer and trigger immediate reassignment."""
    return reject_offer(db, auth, rider_id, offer_id)

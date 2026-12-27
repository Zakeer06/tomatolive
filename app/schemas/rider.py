"""Rider location and delivery offer schemas."""

from datetime import datetime
from pydantic import BaseModel, Field


class LocationUpdateRequest(BaseModel):
    lat: float = Field(ge=-90.0, le=90.0)
    lng: float = Field(ge=-180.0, le=180.0)


class LocationUpdateResponse(BaseModel):
    rider_id: str
    lat: float
    lng: float
    last_seen: datetime
    is_online: bool


class OfferItem(BaseModel):
    offer_id: str
    order_id: str


class RiderOffersResponse(BaseModel):
    offers: list[OfferItem]


class OfferActionResponse(BaseModel):
    offer_id: str
    order_id: str
    status: str
    assigned: bool
    rider_id: str

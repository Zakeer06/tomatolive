"""AI customer support request and response schemas."""

from pydantic import BaseModel, Field


class SupportAskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    order_id: str | None = None


class SupportAskResponse(BaseModel):
    answer: str
    order_id: str | None = None
    status: str | None = None
    eta_minutes: int | None = None
    delay_reason: str | None = None
    source: str = "database"

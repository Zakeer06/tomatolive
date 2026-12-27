"""FastAPI application entrypoint for Tomato Live."""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    auth,
    evaluation,
    orders,
    payments,
    restaurants,
    riders,
    support,
    tracking,
)
from app.config import settings
from app.core.exceptions import register_exception_handlers
from app.core.middleware import RequestContextMiddleware
import app.database as db_module
import app.models  # noqa: F401 - ensure all SQLAlchemy models are registered


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize database metadata in dev/test when tables are not yet migrated."""
    if settings.APP_ENV in ("development", "test"):
        db_module.Base.metadata.create_all(bind=db_module.engine)
    yield


app = FastAPI(
    title=settings.APP_NAME,
    version="1.0.0",
    description=(
        "Tomato Live — Food Order Dispatch and Real-Time Tracking Backend with "
        "atomic concurrency control, Redis GEO dispatch, SSE tracking, signed webhooks, "
        "and tool-grounded AI customer support."
    ),
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RequestContextMiddleware)

register_exception_handlers(app)

app.include_router(auth.router)
app.include_router(orders.router)
app.include_router(restaurants.router)
app.include_router(riders.router)
app.include_router(tracking.router)
app.include_router(payments.router)
app.include_router(support.router)
app.include_router(evaluation.router)


@app.get("/", tags=["Health"])
def root() -> dict[str, str]:
    """Root welcome endpoint."""
    return {"service": settings.APP_NAME, "docs": "/docs", "health": "/api/health"}

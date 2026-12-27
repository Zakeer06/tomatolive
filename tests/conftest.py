"""Shared pytest fixtures for isolated DB, FakeRedis Pub/Sub/GEO, and FastAPI TestClient."""

import json
import uuid

import fakeredis
import fakeredis.aioredis
from fastapi.testclient import TestClient
import pytest

from app.config import settings
from app.database import Base, SessionLocal, configure_database, get_db, set_redis_override
import app.database as db_module
from app.main import app
from app.utils.signatures import build_signature_header
from app.workers.celery_app import celery_app


@pytest.fixture()
def test_env(tmp_path):
    """Provision an isolated SQLite WAL database and shared FakeRedis instance per test."""
    db_path = tmp_path / "test_tomato.db"
    db_url = f"sqlite:///{db_path.as_posix()}"

    configure_database(db_url)
    Base.metadata.drop_all(bind=db_module.engine)
    Base.metadata.create_all(bind=db_module.engine)

    fake_server = fakeredis.FakeServer()
    fake_sync = fakeredis.FakeRedis(server=fake_server, decode_responses=True)
    fake_async = fakeredis.aioredis.FakeRedis(server=fake_server, decode_responses=True)
    set_redis_override(fake_sync, fake_async)

    prev_eager = celery_app.conf.task_always_eager
    prev_eval = settings.ENABLE_EVAL_ENDPOINTS
    prev_rate_limit = settings.RATE_LIMIT_ENABLED
    celery_app.conf.task_always_eager = True
    settings.ENABLE_EVAL_ENDPOINTS = True
    settings.RATE_LIMIT_ENABLED = False

    def override_get_db():
        db = db_module.SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    yield {
        "db_url": db_url,
        "redis_sync": fake_sync,
        "redis_async": fake_async,
    }

    app.dependency_overrides.clear()
    set_redis_override(None, None)
    celery_app.conf.task_always_eager = prev_eager
    settings.ENABLE_EVAL_ENDPOINTS = prev_eval
    settings.RATE_LIMIT_ENABLED = prev_rate_limit
    db_module.engine.dispose()


@pytest.fixture()
def client(test_env):
    """Return a FastAPI TestClient wired to the isolated test environment."""
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def db_session(test_env):
    """Return a SQLAlchemy Session bound to the isolated test database."""
    session = db_module.SessionLocal()
    try:
        yield session
    finally:
        session.close()


def create_eval_actors(
    client: TestClient,
    riders: int = 3,
    restaurants: int = 1,
    customers: int = 1,
    lat: float = 17.3850,
    lng: float = 78.4867,
    rider_capacity: int = 2,
) -> dict:
    resp = client.post(
        "/api/eval/actors",
        json={
            "riders": riders,
            "restaurants": restaurants,
            "customers": customers,
            "near": {"lat": lat, "lng": lng},
            "rider_capacity": rider_capacity,
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def pay_order_via_webhook(
    client: TestClient,
    order_id: str,
    amount: float,
    event_id: str | None = None,
    event_type: str = "payment.succeeded",
) -> dict:
    payload = {
        "id": event_id or f"evt_{uuid.uuid4().hex}",
        "type": event_type,
        "data": {"order_id": order_id, "amount": amount},
    }
    raw_body = json.dumps(payload).encode("utf-8")
    sig = build_signature_header(settings.PAYMENT_WEBHOOK_SECRET, raw_body)
    resp = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    return {"status_code": resp.status_code, "json": resp.json()}

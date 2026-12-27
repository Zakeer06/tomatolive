"""Database engine, session management, and Redis client providers."""

from collections.abc import Generator
import logging
import threading
from typing import Any

import redis
import redis.asyncio as aioredis
from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    """Base SQLAlchemy 2.0 declarative model."""


def _create_engine(database_url: str):
    if database_url.startswith("sqlite"):
        eng = create_engine(
            database_url,
            connect_args={"check_same_thread": False, "timeout": 30},
            future=True,
        )

        @event.listens_for(eng, "connect")
        def _sqlite_pragma(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA busy_timeout=15000;")
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.close()

        return eng

    return create_engine(
        database_url,
        pool_pre_ping=True,
        pool_size=20,
        max_overflow=30,
        future=True,
    )


engine = _create_engine(settings.DATABASE_URL)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def configure_database(database_url: str) -> None:
    """Reconfigure engine and SessionLocal (useful for tests or local fallback)."""
    global engine, SessionLocal
    engine = _create_engine(database_url)
    SessionLocal = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )


def is_postgres(session: Session | None = None) -> bool:
    """Return True if the active database backend is PostgreSQL."""
    bind = session.get_bind() if session is not None else engine
    return bind.dialect.name == "postgresql"


def get_db() -> Generator[Session, None, None]:
    """Yield a SQLAlchemy database session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


_redis_lock = threading.Lock()
_redis_override: Any = None
_async_redis_override: Any = None
_fallback_server: Any = None
_fallback_sync_client: Any = None
_fallback_async_client: Any = None
_real_sync_client: Any = None
_fallback_until_ts: float = 0.0


def set_redis_override(sync_client: Any, async_client: Any = None) -> None:
    """Override Redis clients (e.g. in tests)."""
    global _redis_override, _async_redis_override
    with _redis_lock:
        _redis_override = sync_client
        _async_redis_override = async_client


def _get_fallback_redis_pair():
    global _fallback_server, _fallback_sync_client, _fallback_async_client
    import fakeredis
    import fakeredis.aioredis

    with _redis_lock:
        if _fallback_server is None:
            _fallback_server = fakeredis.FakeServer()
        if _fallback_sync_client is None:
            _fallback_sync_client = fakeredis.FakeRedis(
                server=_fallback_server, decode_responses=True
            )
        if _fallback_async_client is None:
            _fallback_async_client = fakeredis.aioredis.FakeRedis(
                server=_fallback_server, decode_responses=True
            )
        return _fallback_sync_client, _fallback_async_client


def get_redis_client() -> Any:
    """Return a synchronous Redis client, with fast cached local fallback if offline."""
    global _real_sync_client, _fallback_until_ts
    import time

    if _redis_override is not None:
        return _redis_override

    now = time.monotonic()
    if settings.APP_ENV in ("development", "test") and now < _fallback_until_ts:
        sync_fb, _ = _get_fallback_redis_pair()
        return sync_fb

    if _real_sync_client is None:
        _real_sync_client = redis.Redis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=0.3,
            socket_timeout=2.0,
        )

    try:
        _real_sync_client.ping()
        return _real_sync_client
    except Exception:
        if settings.APP_ENV in ("development", "test"):
            with _redis_lock:
                _fallback_until_ts = time.monotonic() + 30.0
            logger.warning(
                "Redis unavailable at %s; using in-process FakeRedis fallback.",
                settings.REDIS_URL,
            )
            sync_fb, _ = _get_fallback_redis_pair()
            return sync_fb
        raise


def get_async_redis_client() -> Any:
    """Return an asynchronous Redis client for SSE Pub/Sub."""
    import time

    if _async_redis_override is not None:
        return _async_redis_override

    if settings.APP_ENV in ("development", "test"):
        if time.monotonic() < _fallback_until_ts:
            _, async_fb = _get_fallback_redis_pair()
            return async_fb
        # Trigger sync probe/fallback caching
        client = get_redis_client()
        _, async_fb = _get_fallback_redis_pair()
        if client is _fallback_sync_client:
            return async_fb

    return aioredis.from_url(settings.REDIS_URL, decode_responses=True)

"""Celery Beat task for marking stale riders offline."""

import logging

import app.database as db_module
from app.services.location_service import mark_stale_riders_offline
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(name="app.workers.offline_worker.mark_offline_riders_task")
def mark_offline_riders_task() -> int:
    """Periodic task that transitions inactive riders to OFFLINE."""
    db = db_module.SessionLocal()
    try:
        count = mark_stale_riders_offline(db)
        if count:
            logger.info("Marked %d stale rider(s) offline", count)
        return count
    finally:
        db.close()

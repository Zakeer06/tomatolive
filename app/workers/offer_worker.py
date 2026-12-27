"""Celery worker tasks for offer timeout and stale offer cleanup."""

import logging
import uuid

import app.database as db_module
from app.services.dispatch_service import expire_single_offer, expire_stale_offers
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(name="app.workers.offer_worker.expire_offer_task")
def expire_offer_task(offer_id: str) -> bool:
    """Expire a specific offer after its 30s window and trigger reassignment."""
    db = db_module.SessionLocal()
    try:
        expired = expire_single_offer(db, uuid.UUID(offer_id))
        if expired:
            logger.info("Expired offer %s and triggered reassignment", offer_id)
        return expired
    finally:
        db.close()


@celery_app.task(name="app.workers.offer_worker.expire_stale_offers_task")
def expire_stale_offers_task() -> int:
    """Periodic safety sweep expiring any timed-out pending offers."""
    db = db_module.SessionLocal()
    try:
        count = expire_stale_offers(db)
        if count:
            logger.info("Swept %d expired offer(s)", count)
        return count
    finally:
        db.close()

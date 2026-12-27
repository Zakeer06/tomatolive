"""Celery worker task for asynchronous order dispatch."""

import logging
import uuid

import app.database as db_module
from app.services.dispatch_service import dispatch_order
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(
    name="app.workers.dispatch_worker.dispatch_order_task",
    bind=True,
    max_retries=5,
    default_retry_delay=5,
)
def dispatch_order_task(self, order_id: str) -> str | None:
    """Asynchronously select nearest available rider and create a 30s offer."""
    db = db_module.SessionLocal()
    try:
        offer = dispatch_order(db, uuid.UUID(order_id))
        if offer is not None:
            logger.info("Dispatched order %s -> offer %s (rider %s)", order_id, offer.id, offer.rider_id)
            return str(offer.id)
        logger.info("No eligible rider found yet for order %s", order_id)
        return None
    except Exception as exc:
        logger.exception("Error dispatching order %s: %s", order_id, exc)
        raise self.retry(exc=exc)
    finally:
        db.close()

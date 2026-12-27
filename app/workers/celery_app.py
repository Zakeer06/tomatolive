"""Celery application and Beat schedule configuration."""

from celery import Celery

from app.config import settings

celery_app = Celery(
    "tomato_live",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
    include=[
        "app.workers.dispatch_worker",
        "app.workers.offer_worker",
        "app.workers.offline_worker",
    ],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_always_eager=settings.CELERY_TASK_ALWAYS_EAGER,
    task_eager_propagates=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    beat_schedule={
        "mark-offline-riders": {
            "task": "app.workers.offline_worker.mark_offline_riders_task",
            "schedule": 15.0,
        },
        "expire-stale-offers": {
            "task": "app.workers.offer_worker.expire_stale_offers_task",
            "schedule": 5.0,
        },
    },
)

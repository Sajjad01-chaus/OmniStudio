from celery import Celery
from celery.signals import setup_logging

from .config import get_settings
from .db import get_session_factory
from .logging_config import configure_logging
from .publisher import JobProcessor, MockPublisher
from .schemas import Platform

settings = get_settings()
celery = Celery("omnistudio", broker=settings.redis_url)
celery.conf.update(
    timezone="UTC",
    task_ignore_result=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    beat_schedule={
        "scan-publish-jobs": {
            "task": "publishing.scan_due",
            "schedule": settings.dispatch_interval_seconds,
            "options": {"expires": max(15, settings.dispatch_interval_seconds * 3)},
        },
    },
)


@setup_logging.connect
def setup_celery_logging(**_kwargs: object) -> None:
    configure_logging()


@celery.task(name="publishing.scan_due", acks_late=True)
def scan_due() -> int:
    providers = {platform: MockPublisher(platform) for platform in Platform}
    return JobProcessor(get_session_factory(), settings, providers).drain()

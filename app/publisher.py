import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from random import uniform
from typing import Protocol
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .db import utcnow
from .models import MockReceipt, PublishAttempt, PublishJob, ReviewEvent, Revision
from .schemas import Content, Decision, Platform

logger = logging.getLogger(__name__)


class DeliveryError(Exception):
    def __init__(self, code: str, *, retryable: bool) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable


class PublishingProvider(Protocol):
    def deliver(self, job: PublishJob, content: Content, now: datetime) -> MockReceipt: ...


class MockPublisher:
    def __init__(self, platform: Platform) -> None:
        self.platform = platform

    def deliver(self, job: PublishJob, content: Content, now: datetime) -> MockReceipt:
        if not content.caption:
            raise DeliveryError("empty_caption", retryable=False)
        if job.simulate_failure and job.attempt_count == 1:
            raise DeliveryError("mock_transient_failure", retryable=True)
        return MockReceipt(
            idempotency_key=job.idempotency_key, platform=self.platform,
            reference=f"mock-{self.platform}-{job.id.hex}", published_at=now,
        )


@dataclass(frozen=True)
class Claim:
    job_id: UUID
    token: UUID


class JobProcessor:
    def __init__(
        self, sessions: sessionmaker[Session], settings: Settings,
        providers: Mapping[Platform, PublishingProvider],
    ) -> None:
        self.sessions = sessions
        self.settings = settings
        self.providers = providers

    def reclaim(self, now: datetime) -> None:
        with self.sessions.begin() as session:
            expired = session.scalars(
                select(PublishJob).where(PublishJob.state == "processing", PublishJob.lease_until <= now)
                .order_by(PublishJob.lease_until).limit(50).with_for_update(skip_locked=True)
            )
            for job in expired:
                self._fail(session, job, now, DeliveryError("worker_lease_expired", retryable=True))

    def claim(self, now: datetime) -> Claim | None:
        with self.sessions.begin() as session:
            job = session.scalar(
                select(PublishJob).where(PublishJob.state.in_(["queued", "scheduled"]), PublishJob.available_at <= now)
                .order_by(PublishJob.available_at, PublishJob.id).limit(1).with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            token = uuid4()
            job.state = "processing"
            job.attempt_count += 1
            job.lease_token = token
            job.lease_until = now + timedelta(seconds=self.settings.publish_lease_seconds)
            session.add(PublishAttempt(job_id=job.id, number=job.attempt_count, started_at=now))
            return Claim(job.id, token)

    def process(self, claim: Claim, now: datetime) -> None:
        with self.sessions.begin() as session:
            job = session.scalar(select(PublishJob).where(
                PublishJob.id == claim.job_id, PublishJob.state == "processing",
                PublishJob.lease_token == claim.token, PublishJob.lease_until > now,
            ).with_for_update())
            if job is None:
                return
            revision = session.get(Revision, job.revision_id)
            if revision is None:
                self._fail(session, job, now, DeliveryError("revision_missing", retryable=False))
                return
            decision = session.scalar(select(ReviewEvent.decision).where(ReviewEvent.revision_id == revision.id)
                                      .order_by(ReviewEvent.sequence.desc()).limit(1))
            if revision.validation_state != "passed" or decision != Decision.APPROVED:
                self._fail(session, job, now, DeliveryError("approval_required", retryable=False))
                return
            try:
                receipt = self.providers[Platform(job.platform)].deliver(job, Content.model_validate(revision.content), now)
            except ValidationError:
                self._fail(session, job, now, DeliveryError("invalid_revision", retryable=False))
                return
            except DeliveryError as error:
                self._fail(session, job, now, error)
                return
            receipt.media_id = revision.media_id
            session.add(receipt)
            attempt = session.get_one(PublishAttempt, (job.id, job.attempt_count))
            attempt.outcome = "published"
            attempt.finished_at = now
            job.state = "published"
            job.published_at = now
            job.error_code = None
            job.lease_token = None
            job.lease_until = None
        logger.info("mock_publication_committed", extra=self._log_fields(job))

    def _fail(self, session: Session, job: PublishJob, now: datetime, error: DeliveryError) -> None:
        attempt = session.get_one(PublishAttempt, (job.id, job.attempt_count))
        attempt.finished_at = now
        attempt.error_code = error.code
        job.error_code = error.code
        job.lease_token = None
        job.lease_until = None
        if error.retryable and job.attempt_count < self.settings.publish_max_attempts:
            delay = min(15 * 2 ** (job.attempt_count - 1), 180) + uniform(0, 3)
            job.available_at = now + timedelta(seconds=delay)
            job.state = "queued"
            attempt.outcome = "retry_scheduled"
        else:
            job.state = "failed"
            attempt.outcome = "failed"
        logger.warning("publishing_attempt_failed", extra={**self._log_fields(job), "error_code": error.code})

    @staticmethod
    def _log_fields(job: PublishJob) -> dict[str, object]:
        return {"job_id": job.id, "platform": job.platform, "attempt": job.attempt_count}

    def drain(self, limit: int = 25) -> int:
        self.reclaim(utcnow())
        for completed in range(limit):
            claim = self.claim(utcnow())
            if claim is None:
                return completed
            self.process(claim, utcnow())
        return limit

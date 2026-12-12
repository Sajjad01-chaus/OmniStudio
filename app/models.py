from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index, JSON, LargeBinary, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .db import utcnow


class Base(DeclarativeBase):
    pass


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    token_digest: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Post(Base):
    __tablename__ = "posts"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id"), index=True)
    brief: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MediaAsset(Base):
    __tablename__ = "media_assets"
    __table_args__ = (UniqueConstraint("post_id", "id"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    post_id: Mapped[UUID] = mapped_column(ForeignKey("posts.id"))
    filename: Mapped[str] = mapped_column(String(160))
    content_type: Mapped[str] = mapped_column(String(50))
    size_bytes: Mapped[int]
    data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)


class Revision(Base):
    __tablename__ = "post_revisions"
    __table_args__ = (
        UniqueConstraint("post_id", "number"),
        UniqueConstraint("post_id", "id"),
        ForeignKeyConstraint(["post_id", "media_id"], ["media_assets.post_id", "media_assets.id"], name="fk_revision_media_post"),
        CheckConstraint("validation_state IN ('passed','blocked','unchecked')", name="ck_revision_validation"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    post_id: Mapped[UUID] = mapped_column(ForeignKey("posts.id"))
    media_id: Mapped[UUID | None] = mapped_column(Uuid)
    number: Mapped[int]
    content: Mapped[dict[str, Any]] = mapped_column(JSON)
    verification_facts: Mapped[list[str]] = mapped_column(JSON)
    validation_state: Mapped[str] = mapped_column(String(16))
    findings: Mapped[list[str]] = mapped_column(JSON)
    model: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ReviewEvent(Base):
    __tablename__ = "review_events"
    __table_args__ = (
        UniqueConstraint("revision_id", "sequence"),
        CheckConstraint("decision IN ('approved','rejected')", name="ck_review_decision"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    revision_id: Mapped[UUID] = mapped_column(ForeignKey("post_revisions.id"))
    sequence: Mapped[int]
    decision: Mapped[str] = mapped_column(String(16))
    actor: Mapped[str] = mapped_column(String(80))
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PublishJob(Base):
    __tablename__ = "publish_jobs"
    __table_args__ = (
        UniqueConstraint("post_id", "platform"),
        ForeignKeyConstraint(["post_id", "revision_id"], ["post_revisions.post_id", "post_revisions.id"]),
        CheckConstraint("platform IN ('facebook','instagram')", name="ck_job_platform"),
        CheckConstraint("state IN ('queued','scheduled','processing','published','failed')", name="ck_job_state"),
        Index("ix_jobs_due", "state", "available_at"),
        Index("ix_jobs_lease", "state", "lease_until"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    post_id: Mapped[UUID]
    revision_id: Mapped[UUID]
    platform: Mapped[str] = mapped_column(String(16))
    idempotency_key: Mapped[str] = mapped_column(String(120), unique=True)
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(String(16))
    attempt_count: Mapped[int] = mapped_column(default=0)
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    simulate_failure: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PublishAttempt(Base):
    __tablename__ = "publish_attempts"

    job_id: Mapped[UUID] = mapped_column(ForeignKey("publish_jobs.id"), primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(String(24))
    error_code: Mapped[str | None] = mapped_column(String(80))


class ScheduleChange(Base):
    __tablename__ = "publish_schedule_changes"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("publish_jobs.id"), index=True)
    previous_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MockReceipt(Base):
    __tablename__ = "mock_receipts"

    idempotency_key: Mapped[str] = mapped_column(ForeignKey("publish_jobs.idempotency_key"), primary_key=True)
    reference: Mapped[str] = mapped_column(String(80), unique=True)
    platform: Mapped[str] = mapped_column(String(16))
    media_id: Mapped[UUID | None] = mapped_column(ForeignKey("media_assets.id", name="fk_mock_receipt_media"))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AiQuota(Base):
    __tablename__ = "ai_quota"

    scope: Mapped[str] = mapped_column(String(64), primary_key=True)
    reset_day: Mapped[date] = mapped_column(Date, primary_key=True)
    requests: Mapped[int]

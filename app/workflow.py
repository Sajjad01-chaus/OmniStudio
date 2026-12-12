from datetime import UTC
from uuid import UUID

from sqlalchemy import LargeBinary, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .ai import ValidationResult
from .config import Settings
from .db import utcnow
from .errors import Problem
from .media import WORKSPACE_LIMIT
from .models import AiQuota, MediaAsset, MockReceipt, Post, PublishAttempt, PublishJob, ReviewEvent, Revision, ScheduleChange, Workspace
from .schemas import (
    AttemptView, Brief, Content, Dashboard, Decision, HistoryEntry, JobDetail, JobView, MediaView,
    PostSummary, PostView, Publish, Reschedule, Review, ReviewView, RevisionView, ScheduleChangeView,
)


class Workflow:
    def __init__(self, session: Session, workspace_id: UUID) -> None:
        self.session = session
        self.workspace_id = workspace_id

    def get_post(self, post_id: UUID, *, lock: bool = False) -> Post:
        stmt = select(Post).where(Post.id == post_id, Post.workspace_id == self.workspace_id)
        post = self.session.scalar(stmt.with_for_update() if lock else stmt)
        if post is None:
            raise Problem(404, "post_not_found", "This post does not exist in your workspace.")
        return post

    def latest(self, post_id: UUID) -> Revision | None:
        return self.session.scalar(
            select(Revision).where(Revision.post_id == post_id).order_by(Revision.number.desc()).limit(1)
        )

    def latest_review(self, revision: Revision | None) -> ReviewEvent | None:
        if revision is None:
            return None
        return self.session.scalar(
            select(ReviewEvent).where(ReviewEvent.revision_id == revision.id).order_by(ReviewEvent.sequence.desc()).limit(1)
        )

    def jobs_for(self, post_id: UUID) -> list[PublishJob]:
        return list(self.session.scalars(select(PublishJob).where(PublishJob.post_id == post_id).order_by(PublishJob.platform)))

    def create(self, brief: Brief) -> Post:
        post = Post(workspace_id=self.workspace_id, brief=brief.model_dump())
        self.session.add(post)
        self.session.commit()
        return post

    def assert_editable(self, post_id: UUID, expected: UUID | None) -> Revision | None:
        latest = self.latest(post_id)
        if (latest.id if latest else None) != expected:
            raise Problem(409, "stale_revision", "This draft changed. Reload it and try again.")
        if self.jobs_for(post_id):
            raise Problem(409, "post_locked", "Publishing has started. Create a new post to change the copy.")
        return latest

    def get_media(self, post_id: UUID, media_id: UUID) -> MediaAsset:
        asset = self.session.scalar(select(MediaAsset).join(Post, Post.id == MediaAsset.post_id).where(
            MediaAsset.id == media_id, MediaAsset.post_id == post_id, Post.workspace_id == self.workspace_id,
        ))
        if asset is None:
            raise Problem(404, "media_not_found", "This attachment does not exist for this post.")
        return asset

    def store_media(self, post_id: UUID, filename: str, content_type: str, data: bytes) -> MediaView:
        self.session.execute(select(Workspace.id).where(Workspace.id == self.workspace_id).with_for_update()).scalar_one()
        self.get_post(post_id, lock=True)
        if self.jobs_for(post_id):
            raise Problem(409, "post_locked", "Publishing has started. Create a new post to change the attachment.")
        used = self.session.scalar(select(func.sum(MediaAsset.size_bytes)).join(Post, Post.id == MediaAsset.post_id)
                                   .where(Post.workspace_id == self.workspace_id)) or 0
        if used + len(data) > WORKSPACE_LIMIT:
            raise Problem(413, "workspace_media_limit", "This workspace has reached its attachment storage limit.")
        asset = MediaAsset(post_id=post_id, filename=filename, content_type=content_type, size_bytes=len(data), data=data)
        self.session.add(asset)
        self.session.commit()
        return MediaView.model_validate(asset)

    def media_slice(self, asset: MediaAsset, start: int, length: int) -> bytes:
        query = select(func.substr(MediaAsset.data, start + 1, length, type_=LargeBinary)).where(MediaAsset.id == asset.id)
        return self.session.execute(query).scalar_one()

    def save_revision(
        self,
        post_id: UUID,
        expected: UUID | None,
        content: Content,
        validation: ValidationResult,
        model: str | None,
        *,
        media_id: UUID | None = None,
        update_media: bool = False,
    ) -> PostView:
        post = self.get_post(post_id, lock=True)
        latest = self.assert_editable(post_id, expected)
        brief = Brief.model_validate(post.brief)
        if update_media and media_id is not None:
            self.get_media(post_id, media_id)
        if not update_media and latest is not None:
            media_id = latest.media_id
        self.session.add(Revision(
            post_id=post_id,
            media_id=media_id,
            number=latest.number + 1 if latest else 1,
            content=content.model_dump(),
            verification_facts=brief.facts,
            validation_state=validation.state,
            findings=validation.findings,
            model=model,
        ))
        self.session.commit()
        return self.view(post)

    def review(self, post_id: UUID, review: Review, actor: str) -> PostView:
        post = self.get_post(post_id, lock=True)
        current = self.assert_editable(post_id, review.revision_id)
        if current is None:
            raise Problem(409, "draft_required", "Generate or save a draft first.")
        if review.decision == Decision.APPROVED and current.validation_state != "passed":
            raise Problem(409, "validation_required", "Resolve validation findings before approving.")
        previous = self.latest_review(current)
        self.session.add(ReviewEvent(
            revision_id=current.id, sequence=previous.sequence + 1 if previous else 1,
            decision=review.decision, reason=review.reason, actor=actor,
        ))
        self.session.commit()
        return self.view(post)

    def publish(self, post_id: UUID, payload: Publish, settings: Settings) -> list[JobView]:
        self.get_post(post_id, lock=True)
        current = self.latest(post_id)
        if current is None or current.id != payload.revision_id:
            raise Problem(409, "stale_revision", "Only the current revision can be published.")
        event = self.latest_review(current)
        if current.validation_state != "passed" or event is None or event.decision != Decision.APPROVED:
            raise Problem(409, "approval_required", "Approve this revision before publishing.")
        if payload.simulate_failure and not settings.mock_failures_enabled:
            raise Problem(422, "simulation_disabled", "Mock failure simulation is disabled.")
        now = utcnow()
        scheduled_for = payload.scheduled_for.astimezone(UTC) if payload.scheduled_for else None
        existing = {job.platform: job for job in self.jobs_for(post_id)}
        jobs: list[PublishJob] = []
        for platform in sorted(payload.platforms):
            job = existing.get(platform)
            if job:
                if job.requested_at != scheduled_for or job.simulate_failure != payload.simulate_failure:
                    raise Problem(409, "schedule_conflict", f"This post already has a different {platform} job.")
            else:
                if scheduled_for and scheduled_for <= now:
                    raise Problem(422, "schedule_in_past", "Choose a date and time in the future.")
                job = PublishJob(
                    post_id=post_id, revision_id=current.id, platform=platform,
                    idempotency_key=f"{post_id}:{platform}", requested_at=scheduled_for,
                    available_at=scheduled_for or now, state="scheduled" if scheduled_for else "queued",
                    simulate_failure=payload.simulate_failure,
                )
                self.session.add(job)
            jobs.append(job)
        self.session.commit()
        return [JobView.model_validate(job) for job in jobs]

    def reserve_ai(self, settings: Settings) -> None:
        today = utcnow().date()
        for scope, limit in (
            ("global", settings.ai_global_daily_limit), (str(self.workspace_id), settings.ai_workspace_daily_limit),
        ):
            stmt = insert(AiQuota).values(scope=scope, reset_day=today, requests=1)
            row = self.session.scalar(stmt.on_conflict_do_update(
                index_elements=[AiQuota.scope, AiQuota.reset_day],
                set_={"requests": AiQuota.requests + 1},
                where=AiQuota.requests < limit,
            ).returning(AiQuota.requests))
            if row is None:
                raise Problem(429, "ai_quota_exceeded", "The demo AI request limit has been reached for today.")
        self.session.commit()

    def view(self, post: Post) -> PostView:
        current = self.latest(post.id)
        event = self.latest_review(current)
        revision = RevisionView.model_validate(current) if current else None
        if current and revision and current.media_id:
            revision.media = MediaView.model_validate(self.get_media(post.id, current.media_id))
        entries = self.session.execute(
            select(Revision.number, ReviewEvent).join(ReviewEvent, ReviewEvent.revision_id == Revision.id)
            .where(Revision.post_id == post.id).order_by(Revision.number.desc(), ReviewEvent.sequence.desc())
        )
        return PostView(
            id=post.id, brief=Brief.model_validate(post.brief), created_at=post.created_at,
            revision=revision,
            decision=Decision(event.decision) if event else None,
            history=[HistoryEntry(revision=number, event=ReviewView.model_validate(review)) for number, review in entries],
            jobs=[JobView.model_validate(job) for job in self.jobs_for(post.id)],
        )

    def dashboard(self) -> Dashboard:
        current_decision = (
            select(ReviewEvent.decision).join(Revision, Revision.id == ReviewEvent.revision_id)
            .where(Revision.post_id == Post.id, Revision.number == (
                select(Revision.number).where(Revision.post_id == Post.id)
                .order_by(Revision.number.desc()).limit(1).correlate(Post).scalar_subquery()
            )).order_by(ReviewEvent.sequence.desc()).limit(1).correlate(Post).scalar_subquery()
        )
        posts = self.session.execute(
            select(Post, current_decision).where(Post.workspace_id == self.workspace_id).order_by(Post.created_at.desc())
        )
        jobs_by_post: dict[UUID, list[JobView]] = {}
        for job in self.session.scalars(
            select(PublishJob).join(Post, Post.id == PublishJob.post_id)
            .where(Post.workspace_id == self.workspace_id).order_by(PublishJob.platform)
        ):
            jobs_by_post.setdefault(job.post_id, []).append(JobView.model_validate(job))

        summaries = [
            PostSummary(id=post.id, topic=post.brief["topic"], business=post.brief["business"],
                        decision=decision, jobs=jobs_by_post.get(post.id, []))
            for post, decision in posts
        ]
        return Dashboard(
            total_posts=len(summaries),
            scheduled_posts=sum(any(job.state == "scheduled" for job in post.jobs) for post in summaries),
            published_posts=sum(any(job.state == "published" for job in post.jobs) for post in summaries),
            failed_jobs=sum(job.state == "failed" for post in summaries for job in post.jobs),
            posts=summaries,
        )

    def get_job(self, job_id: UUID, *, lock: bool = False) -> PublishJob:
        stmt = (
            select(PublishJob).join(Post, Post.id == PublishJob.post_id)
            .where(PublishJob.id == job_id, Post.workspace_id == self.workspace_id)
        )
        job = self.session.scalar(stmt.with_for_update(of=PublishJob) if lock else stmt)
        if job is None:
            raise Problem(404, "job_not_found", "This job does not exist in your workspace.")
        return job

    def reschedule(self, job_id: UUID, update: Reschedule) -> JobDetail:
        job = self.get_job(job_id, lock=True)
        if job.state != "scheduled" or job.attempt_count:
            raise Problem(409, "job_not_reschedulable", "Only a scheduled job that has not started can be rescheduled.")
        scheduled_for = update.scheduled_for.astimezone(UTC)
        if scheduled_for == job.available_at:
            return self.job_detail(job)
        if job.available_at != update.expected_available_at:
            raise Problem(409, "stale_schedule", "The schedule changed. Reload the job and try again.")
        if scheduled_for <= utcnow():
            raise Problem(422, "schedule_in_past", "Choose a date and time in the future.")
        self.session.add(ScheduleChange(job_id=job.id, previous_at=job.available_at, scheduled_at=scheduled_for))
        job.available_at = scheduled_for
        self.session.commit()
        return self.job_detail(job)

    def job_detail(self, job: PublishJob) -> JobDetail:
        attempts = self.session.scalars(select(PublishAttempt).where(PublishAttempt.job_id == job.id).order_by(PublishAttempt.number))
        changes = self.session.scalars(
            select(ScheduleChange).where(ScheduleChange.job_id == job.id).order_by(ScheduleChange.changed_at)
        )
        receipt = self.session.get(MockReceipt, job.idempotency_key)
        revision = self.session.get_one(Revision, job.revision_id)
        media_id = receipt.media_id if receipt else revision.media_id
        return JobDetail(
            **JobView.model_validate(job).model_dump(),
            attempts=[AttemptView.model_validate(attempt) for attempt in attempts],
            schedule_changes=[ScheduleChangeView.model_validate(change) for change in changes],
            mock_reference=receipt.reference if receipt else None,
            media=MediaView.model_validate(self.get_media(job.post_id, media_id)) if media_id else None,
        )

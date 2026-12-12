from datetime import datetime
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints


class InputModel(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


Fact = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Hashtag = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^#[^\W_][\w]{0,59}$")]


class Brief(InputModel):
    business: str = Field(min_length=1, max_length=140)
    details: str = Field(min_length=1, max_length=2000)
    topic: str = Field(min_length=1, max_length=280)
    audience: str = Field(min_length=1, max_length=280)
    tone: str = Field(min_length=1, max_length=100)
    facts: list[Fact] = Field(default_factory=list, max_length=16)


class Content(InputModel):
    caption: str = Field(min_length=1, max_length=2000)
    hashtags: list[Hashtag] = Field(max_length=12)
    cta: str = Field(min_length=1, max_length=180)


class Login(InputModel):
    password: str = Field(min_length=1, max_length=128)


class RevisionInput(InputModel):
    expected_revision_id: UUID | None = None
    media_id: UUID | None = None


class Edit(RevisionInput):
    content: Content


class ImageSuggestion(InputModel):
    expected_revision_id: UUID | None = None
    media_id: UUID


class Decision(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"


class Review(InputModel):
    revision_id: UUID
    decision: Decision
    reason: str = Field(default="", max_length=500)


class Platform(StrEnum):
    FACEBOOK = "facebook"
    INSTAGRAM = "instagram"


class Publish(InputModel):
    revision_id: UUID
    platforms: set[Platform] = Field(min_length=1, max_length=2)
    scheduled_for: AwareDatetime | None = None
    simulate_failure: bool = False


class Reschedule(InputModel):
    expected_available_at: AwareDatetime
    scheduled_for: AwareDatetime


class ReadModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ReviewView(ReadModel):
    decision: Decision
    actor: str
    reason: str
    created_at: datetime


class MediaView(ReadModel):
    id: UUID
    post_id: UUID
    filename: str
    content_type: str
    size_bytes: int


class RevisionView(ReadModel):
    id: UUID
    number: int
    content: Content
    validation_state: str
    findings: list[str]
    model: str | None
    created_at: datetime
    media: MediaView | None = None


class HistoryEntry(BaseModel):
    revision: int
    event: ReviewView


class AttemptView(ReadModel):
    number: int
    started_at: datetime
    finished_at: datetime | None
    outcome: str | None
    error_code: str | None


class JobView(ReadModel):
    id: UUID
    platform: Platform
    state: str
    requested_at: datetime | None
    available_at: datetime
    published_at: datetime | None
    attempt_count: int
    error_code: str | None


class ScheduleChangeView(ReadModel):
    previous_at: datetime
    scheduled_at: datetime
    changed_at: datetime


class JobDetail(JobView):
    attempts: list[AttemptView]
    schedule_changes: list[ScheduleChangeView]
    mock_reference: str | None
    media: MediaView | None


class PostView(BaseModel):
    id: UUID
    brief: Brief
    created_at: datetime
    revision: RevisionView | None
    decision: Decision | None
    history: list[HistoryEntry]
    jobs: list[JobView]


class PostSummary(BaseModel):
    id: UUID
    topic: str
    business: str
    decision: Decision | None
    jobs: list[JobView]


class Dashboard(BaseModel):
    total_posts: int
    scheduled_posts: int
    published_posts: int
    failed_jobs: int
    posts: list[PostSummary]


class DemoConfig(BaseModel):
    mock_failure_simulation: bool
    live_ai_configured: bool
    media_max_bytes: int
    image_suggestions_configured: bool

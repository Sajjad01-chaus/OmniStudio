import base64
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from io import BytesIO
from typing import Iterator
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.ai import ValidationResult
from app.config import Settings, get_settings
from app.db import utcnow
from app.main import app, content_engine, session_scope
from app.models import Base, MockReceipt, PublishJob, ReviewEvent
from app.publisher import DeliveryError, JobProcessor, MockPublisher
from app.schemas import Brief, Content, Platform

DRAFT = Content(caption="Make time for a good cup.", hashtags=["#Coffee"], cta="Drop in today.")
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLttAAAAABJRU5ErkJggg==")
BRIEF = {"business": "Coffee Studio", "details": "Coffee shop", "topic": "Coffee break", "audience": "Neighbors", "tone": "Friendly", "facts": []}


class TestEngine:
    __test__ = False
    model = "fake-test-only"
    vision_model = "vision-test-only"

    def generate(self, brief: Brief) -> Content:
        return DRAFT

    def suggest_from_image(self, brief: Brief, image: bytes) -> Content:
        assert image.startswith(b"\xff\xd8\xff")
        return Content(caption="An orange mug for a slow morning.", hashtags=["#Coffee"], cta="Drop in today.")

    def validate(self, brief: Brief, content: Content) -> ValidationResult:
        if "50%" in content.caption:
            return ValidationResult(state="blocked", findings=["Unsupported offer."])
        return ValidationResult(state="passed", findings=[])


@dataclass
class Environment:
    client: TestClient
    sessions: sessionmaker[Session]
    settings: Settings


@pytest.fixture
def env() -> Iterator[Environment]:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a dedicated, migrated PostgreSQL database.")
    engine = create_engine(url)
    sessions = sessionmaker(engine, expire_on_commit=False)
    settings = Settings(database_url=url, groq_api_key="test-key", mock_failures_enabled=True, publish_max_attempts=2)
    assert engine.dialect.name == "postgresql"
    with engine.begin() as connection:
        tables = ", ".join(sorted(Base.metadata.tables))
        connection.execute(text(f"TRUNCATE TABLE {tables}"))
    def test_session() -> Iterator[Session]:
        with sessions() as session:
            yield session

    app.dependency_overrides[session_scope] = test_session
    app.dependency_overrides[content_engine] = TestEngine
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        with TestClient(app) as client:
            assert client.post("/api/session", json={"password": settings.demo_password.get_secret_value()}).status_code == 204
            yield Environment(client, sessions, settings)
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def create_draft(client: TestClient) -> tuple[str, str]:
    post = client.post("/api/posts", json=BRIEF)
    assert post.status_code == 201, post.text
    path = "/api/posts/" + post.json()["id"]
    generated = client.post(path + "/generate", json={})
    assert generated.status_code == 200, generated.text
    return path, generated.json()["revision"]["id"]


def approve(client: TestClient, path: str, revision_id: str) -> None:
    review = client.post(path + "/review", json={"revision_id": revision_id, "decision": "approved"})
    assert review.status_code == 200, review.text


def processor(env: Environment) -> JobProcessor:
    return JobProcessor(env.sessions, env.settings, {platform: MockPublisher(platform) for platform in Platform})


def test_revision_approval_required_and_job_requests_are_idempotent(env: Environment) -> None:
    client = env.client
    path, revision = create_draft(client)
    payload = {"revision_id": revision, "platforms": ["facebook", "instagram"]}
    assert client.post(path + "/publish", json=payload).status_code == 409
    approve(client, path, revision)
    edited = client.post(path + "/edit", json={"expected_revision_id": revision, "content": DRAFT.model_dump()})
    assert edited.status_code == 200, edited.text
    current = edited.json()["revision"]["id"]
    assert edited.json()["decision"] is None
    assert len(edited.json()["history"]) == 1
    assert client.post(path + "/publish", json=payload).status_code == 409
    payload["revision_id"] = current
    assert client.post(path + "/publish", json=payload).status_code == 409
    approve(client, path, current)
    first = client.post(path + "/publish", json=payload)
    repeated = client.post(path + "/publish", json=payload)
    assert first.status_code == repeated.status_code == 200, first.text
    assert len(first.json()) == 2
    assert [job["id"] for job in first.json()] == [job["id"] for job in repeated.json()]
    assert client.post(path + "/edit", json={"expected_revision_id": current, "content": DRAFT.model_dump()}).status_code == 409
    assert processor(env).drain() == 2
    dashboard = client.get("/api/dashboard").json()
    assert dashboard["published_posts"] == 1
    assert dashboard["total_posts"] == 1
    with env.sessions() as session:
        assert session.scalar(select(func.count()).select_from(MockReceipt)) == 2


def test_blocked_copy_cannot_be_approved_and_workspaces_are_isolated(env: Environment) -> None:
    client = env.client
    path, initial = create_draft(client)
    edited = client.post(path + "/edit", json={
        "expected_revision_id": initial, "content": {"caption": "Save 50% today.", "hashtags": [], "cta": "Visit us."},
    })
    assert edited.status_code == 200, edited.text
    assert edited.json()["revision"]["validation_state"] == "blocked"
    revision = edited.json()["revision"]["id"]
    assert client.post(path + "/review", json={"revision_id": revision, "decision": "approved"}).status_code == 409
    rejected = client.post(path + "/review", json={"revision_id": revision, "decision": "rejected", "reason": "Unverified offer"})
    assert rejected.json()["history"][0]["event"]["reason"] == "Unverified offer"
    assert client.post("/api/session", json={"password": env.settings.demo_password.get_secret_value()}).status_code == 204
    assert client.get(path).status_code == 404


def test_future_job_claimed_once_and_transient_failure_is_retried(env: Environment) -> None:
    client = env.client
    path, revision = create_draft(client)
    approve(client, path, revision)
    scheduled = utcnow() + timedelta(minutes=5)
    job_response = client.post(path + "/publish", json={
        "revision_id": revision, "platforms": ["instagram"], "simulate_failure": True, "scheduled_for": scheduled.isoformat(),
    })
    assert job_response.status_code == 200, job_response.text
    job_id = job_response.json()[0]["id"]
    assert job_response.json()[0]["state"] == "scheduled"
    worker = processor(env)
    assert worker.claim(utcnow()) is None
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = [result for result in pool.map(worker.claim, [scheduled, scheduled]) if result is not None]
    assert len(claims) == 1
    worker.process(claims[0], scheduled)
    failed_attempt = client.get("/api/jobs/" + job_id).json()
    assert failed_attempt["state"] == "queued"
    assert failed_attempt["attempts"][0]["outcome"] == "retry_scheduled"
    assert worker.claim(scheduled + timedelta(seconds=10)) is None
    retry_at = scheduled + timedelta(seconds=20)
    claim = worker.claim(retry_at)
    assert claim is not None
    worker.process(claim, retry_at)
    worker.process(claim, retry_at)
    published = client.get("/api/jobs/" + job_id).json()
    assert published["state"] == "published"
    assert published["attempt_count"] == 2
    assert published["mock_reference"].startswith("mock-instagram-")
    with env.sessions() as session:
        assert session.scalar(select(func.count()).select_from(MockReceipt)) == 1


class UnavailablePublisher:
    def deliver(self, job: PublishJob, content: Content, now: datetime) -> MockReceipt:
        raise DeliveryError("provider_unavailable", retryable=True)


def test_reclaims_expired_lease_and_marks_exhausted_job_failed(env: Environment) -> None:
    client = env.client
    path, revision = create_draft(client)
    approve(client, path, revision)
    response = client.post(path + "/publish", json={"revision_id": revision, "platforms": ["facebook"]})
    assert response.status_code == 200, response.text
    job_id = response.json()[0]["id"]
    worker = JobProcessor(env.sessions, env.settings, {Platform.FACEBOOK: UnavailablePublisher()})
    first = worker.claim(utcnow())
    assert first is not None
    recovered_at = utcnow() + timedelta(seconds=env.settings.publish_lease_seconds + 1)
    worker.reclaim(recovered_at)
    worker.process(first, recovered_at)
    retry_at = recovered_at + timedelta(seconds=20)
    retry = worker.claim(retry_at)
    assert retry is not None and retry.job_id == UUID(job_id)
    worker.process(retry, retry_at)
    detail = client.get("/api/jobs/" + job_id).json()
    assert detail["state"] == "failed"
    assert detail["mock_reference"] is None
    assert [attempt["error_code"] for attempt in detail["attempts"]] == ["worker_lease_expired", "provider_unavailable"]
    assert client.get("/api/dashboard").json()["failed_jobs"] == 1


def test_rescheduling_keeps_job_identity_and_respects_worker_claims(env: Environment) -> None:
    client = env.client
    path, revision = create_draft(client)
    approve(client, path, revision)
    old_time = utcnow() + timedelta(minutes=5)
    new_time = old_time + timedelta(minutes=5)
    queued = client.post(path + "/publish", json={
        "revision_id": revision, "platforms": ["instagram"], "scheduled_for": old_time.isoformat(),
    })
    assert queued.status_code == 200
    original_job = queued.json()[0]
    job_path = "/api/jobs/" + original_job["id"]
    payload = {"expected_available_at": old_time.isoformat(), "scheduled_for": new_time.isoformat()}

    moved = client.patch(job_path + "/schedule", json=payload)
    assert moved.status_code == 200, moved.text
    outcome = moved.json()
    assert outcome["id"] == original_job["id"]
    assert outcome["requested_at"] == original_job["requested_at"]
    assert datetime.fromisoformat(outcome["available_at"]) == new_time
    assert len(outcome["schedule_changes"]) == 1
    assert client.patch(job_path + "/schedule", json=payload).json()["schedule_changes"] == outcome["schedule_changes"]
    stale = client.patch(job_path + "/schedule", json={**payload, "scheduled_for": (new_time + timedelta(minutes=2)).isoformat()})
    assert stale.status_code == 409 and stale.json()["code"] == "stale_schedule"

    worker = processor(env)
    assert worker.claim(old_time) is None
    claim = worker.claim(new_time)
    assert claim is not None
    claimed = client.patch(job_path + "/schedule", json=payload)
    assert claimed.status_code == 409 and claimed.json()["code"] == "job_not_reschedulable"
    worker.process(claim, new_time)
    assert client.get(job_path).json()["state"] == "published"

    with TestClient(app) as other_client:
        assert other_client.post("/api/session", json={"password": env.settings.demo_password.get_secret_value()}).status_code == 204
        assert other_client.patch(job_path + "/schedule", json=payload).status_code == 404


def test_worker_refuses_a_job_without_a_current_approval(env: Environment) -> None:
    path, revision = create_draft(env.client)
    approve(env.client, path, revision)
    queued = env.client.post(path + "/publish", json={"revision_id": revision, "platforms": ["facebook"]})
    assert queued.status_code == 200
    with env.sessions.begin() as session:
        approval = session.scalars(select(ReviewEvent).where(ReviewEvent.revision_id == UUID(revision))).one()
        approval.decision = "rejected"

    assert processor(env).drain() == 1
    job = env.client.get("/api/jobs/" + queued.json()[0]["id"]).json()
    assert (job["state"], job["error_code"], job["mock_reference"]) == ("failed", "approval_required", None)


def test_unexpected_error_has_a_correlation_id_and_hides_internal_details(env: Environment) -> None:
    path, revision = create_draft(env.client)

    def unavailable_engine() -> None:
        raise RuntimeError("private adapter details")

    app.dependency_overrides[content_engine] = unavailable_engine
    error = env.client.post(path + "/generate", json={"expected_revision_id": revision})
    assert error.status_code == 500
    assert error.json()["code"] == "internal_error"
    assert error.json()["request_id"] == error.headers["X-Request-ID"]
    assert error.headers["Cache-Control"] == "no-store"
    assert "private adapter details" not in error.text


def test_media_becomes_part_of_the_approved_revision_and_mock_receipt(env: Environment) -> None:
    client = env.client
    path, revision = create_draft(client)
    approve(client, path, revision)
    upload = client.post(path + "/media", params={"filename": "cover.png"}, content=PNG, headers={"Content-Type": "image/png"})
    assert upload.status_code == 201, upload.text
    media = upload.json()
    assert media["size_bytes"] == len(PNG)
    assert client.get(path).json()["revision"]["media"] is None

    edited = client.post(path + "/edit", json={
        "expected_revision_id": revision, "media_id": media["id"], "content": DRAFT.model_dump(),
    })
    assert edited.status_code == 200, edited.text
    current = edited.json()["revision"]
    assert edited.json()["decision"] is None
    assert current["media"] == media
    scheduled_at = utcnow() + timedelta(minutes=2)
    targets = {"revision_id": current["id"], "platforms": ["instagram"], "scheduled_for": scheduled_at.isoformat()}
    assert client.post(path + "/publish", json=targets).json()["code"] == "approval_required"
    approve(client, path, current["id"])
    queued = client.post(path + "/publish", json=targets)
    assert queued.status_code == 200, queued.text
    blocked = client.post(path + "/media", params={"filename": "replacement.png"}, content=PNG, headers={"Content-Type": "image/png"})
    assert blocked.status_code == 409
    worker = processor(env)
    assert worker.claim(utcnow()) is None
    claim = worker.claim(scheduled_at)
    assert claim is not None
    worker.process(claim, scheduled_at)
    job = client.get("/api/jobs/" + queued.json()[0]["id"]).json()
    assert job["state"] == "published" and job["media"] == media
    with env.sessions() as session:
        receipt = session.scalars(select(MockReceipt)).one()
        assert receipt.media_id == UUID(media["id"])


def test_media_validation_private_preview_ranges_and_attachment_removal(env: Environment) -> None:
    client = env.client
    path, revision = create_draft(client)
    invalid = client.post(path + "/media", params={"filename": "fake.png"}, content=b"<html>", headers={"Content-Type": "image/png"})
    assert invalid.status_code == 415 and invalid.json()["code"] == "invalid_media"
    limited = client.post(path + "/media", params={"filename": "big.png"}, content=PNG, headers={"Content-Type": "image/png", "Content-Length": "16777217"})
    assert limited.status_code == 413
    uploaded = client.post(path + "/media", params={"filename": "cover.png"}, content=PNG, headers={"Content-Type": "image/png"})
    assert uploaded.status_code == 201, uploaded.text
    media_id = uploaded.json()["id"]
    preview = path + "/media/" + media_id
    assert client.get(preview).content == PNG
    ranged = client.get(preview, headers={"Range": "bytes=2-7"})
    assert ranged.status_code == 206 and ranged.content == PNG[2:8]
    assert ranged.headers["Content-Range"] == f"bytes 2-7/{len(PNG)}"
    assert client.get(preview, headers={"Range": "bytes=-3"}).content == PNG[-3:]
    assert client.get(preview, headers={"Range": "bytes=999-"}).status_code == 416

    with TestClient(app) as other_client:
        assert other_client.post("/api/session", json={"password": env.settings.demo_password.get_secret_value()}).status_code == 204
        other_path, other_revision = create_draft(other_client)
        assert other_client.get(preview).status_code == 404
        assert other_client.post(other_path + "/edit", json={
            "expected_revision_id": other_revision, "media_id": media_id, "content": DRAFT.model_dump(),
        }).status_code == 404

    next_revision = client.post(path + "/generate", json={"expected_revision_id": revision, "media_id": media_id}).json()["revision"]
    kept = client.post(path + "/generate", json={"expected_revision_id": next_revision["id"]}).json()["revision"]
    assert kept["media"]["id"] == media_id
    removed = client.post(path + "/edit", json={"expected_revision_id": kept["id"], "media_id": None, "content": DRAFT.model_dump()})
    assert removed.json()["revision"]["media"] is None


def test_image_suggestion_creates_a_new_unapproved_revision_and_uses_its_photo(env: Environment) -> None:
    client = env.client
    path, original = create_draft(client)
    approve(client, path, original)
    picture = BytesIO()
    Image.new("RGB", (320, 180), "orange").save(picture, "PNG")
    upload = client.post(path + "/media", params={"filename": "photo.png"}, content=picture.getvalue(), headers={"Content-Type": "image/png"})
    assert upload.status_code == 201, upload.text
    media_id = upload.json()["id"]
    suggestion = client.post(path + "/suggest-from-image", json={"expected_revision_id": original, "media_id": media_id})
    assert suggestion.status_code == 200, suggestion.text
    draft = suggestion.json()
    revision = draft["revision"]
    assert draft["decision"] is None
    assert revision["model"] == "vision-test-only" and revision["media"]["id"] == media_id
    assert revision["content"]["caption"].startswith("An orange mug")
    stale = client.post(path + "/suggest-from-image", json={"expected_revision_id": original, "media_id": media_id})
    assert stale.status_code == 409 and stale.json()["code"] == "stale_revision"
    request = {"revision_id": revision["id"], "platforms": ["facebook"]}
    assert client.post(path + "/publish", json=request).json()["code"] == "approval_required"
    approve(client, path, revision["id"])
    result = client.post(path + "/publish", json=request)
    assert result.status_code == 200, result.text
    assert processor(env).drain() == 1
    receipt = client.get("/api/jobs/" + result.json()[0]["id"]).json()
    assert receipt["state"] == "published" and receipt["media"]["id"] == media_id


def test_image_suggestion_rejects_videos(env: Environment) -> None:
    client = env.client
    path, revision = create_draft(client)
    upload = client.post(path + "/media", params={"filename": "clip.webm"}, content=b"\x1a\x45\xdf\xa3video", headers={"Content-Type": "video/webm"})
    assert upload.status_code == 201, upload.text
    result = client.post(path + "/suggest-from-image", json={"expected_revision_id": revision, "media_id": upload.json()["id"]})
    assert result.status_code == 422 and result.json()["code"] == "image_required"
    assert client.get(path).json()["revision"]["id"] == revision

"""Exercise the running Compose stack with a prevalidated test fixture."""

from datetime import datetime, timedelta
from time import monotonic, sleep
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import select

from app.ai import ValidationResult
from app.config import get_settings
from app.db import get_session_factory, utcnow
from app.main import SESSION_COOKIE, session_digest
from app.models import Workspace
from app.schemas import Content
from app.workflow import Workflow

BRIEF = {
    "business": "Smoke-test Coffee",
    "details": "Local cafe",
    "topic": "Automated publisher smoke test",
    "audience": "Regular customers",
    "tone": "Friendly",
    "facts": [],
}


def require_state(client: httpx.Client, job_id: str, expected_attempts: int) -> dict[str, Any]:
    deadline = monotonic() + 55
    while monotonic() < deadline:
        response = client.get("/api/jobs/" + job_id)
        response.raise_for_status()
        job = response.json()
        if job["state"] == "published":
            assert job["attempt_count"] == expected_attempts, job
            assert job["mock_reference"], job
            return job
        if job["state"] == "failed":
            raise AssertionError(job)
        sleep(1)
    raise TimeoutError(f"Job {job_id} did not publish within 55 seconds.")


def main() -> None:
    with httpx.Client(base_url="http://localhost:8000") as client:
        client.get("/healthz").raise_for_status()
        client.post("/api/session", json={"password": get_settings().demo_password.get_secret_value()}).raise_for_status()
        post = client.post("/api/posts", json=BRIEF).raise_for_status().json()
        with get_session_factory()() as session:
            workspace = session.scalar(select(Workspace.id).where(
                Workspace.token_digest == session_digest(client.cookies[SESSION_COOKIE]),
            ))
            assert workspace is not None
            revision = Workflow(session, workspace).save_revision(
                UUID(post["id"]), None, Content(caption="Drop in for coffee.", hashtags=["#Coffee"], cta="See you soon."),
                ValidationResult(state="passed", findings=[]), "smoke-test-fixture",
            ).revision
            assert revision is not None
        root = "/api/posts/" + post["id"]
        revision_id = str(revision.id)
        client.post(root + "/review", json={"revision_id": revision_id, "decision": "approved"}).raise_for_status()
        immediate = {"revision_id": revision_id, "platforms": ["facebook"]}
        facebook = client.post(root + "/publish", json=immediate).raise_for_status().json()[0]
        duplicate = client.post(root + "/publish", json=immediate).raise_for_status().json()[0]
        assert facebook["id"] == duplicate["id"]
        scheduled_for = utcnow() + timedelta(seconds=8)
        instagram = client.post(root + "/publish", json={
            "revision_id": revision_id, "platforms": ["instagram"],
            "scheduled_for": scheduled_for.isoformat(), "simulate_failure": True,
        }).raise_for_status().json()[0]
        assert instagram["state"] == "scheduled"
        require_state(client, facebook["id"], 1)
        result = require_state(client, instagram["id"], 2)
        assert result["attempts"][0]["error_code"] == "mock_transient_failure"
        assert datetime.fromisoformat(result["attempts"][0]["started_at"]) >= scheduled_for
        dashboard = client.get("/api/dashboard").raise_for_status().json()
        assert dashboard["published_posts"] == 1
        client.delete("/api/session").raise_for_status()
        print("Celery smoke passed: immediate, scheduled, retry, idempotency and mock receipts.")


if __name__ == "__main__":
    main()

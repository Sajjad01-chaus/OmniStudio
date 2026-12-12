import base64
import sys
from datetime import UTC, datetime, timedelta
from time import monotonic, sleep
from typing import Any

import httpx

from app.config import get_settings


BRIEF = {
    "business": "Common Ground Coffee",
    "details": "An independent coffee shop with a takeaway counter.",
    "topic": "Take a morning coffee break",
    "audience": "Local coffee drinkers",
    "tone": "Warm and simple",
    "facts": ["Serves espresso and oat milk drinks."],
}
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLttAAAAABJRU5ErkJggg==")


def api(client: httpx.Client, method: str, path: str, *, status: int = 200, body: Any = None) -> Any:
    response = client.request(method, path, json=body)
    if response.status_code != status:
        error = response.json()
        raise AssertionError(f"{method} {path} returned {response.status_code}: {error.get('code')} {error.get('message')}")
    return response.json() if response.content else None


def complete_job(client: httpx.Client, job_id: str, attempts: int) -> dict[str, Any]:
    deadline = monotonic() + 55
    while monotonic() < deadline:
        job = api(client, "GET", f"/api/jobs/{job_id}")
        if job["state"] == "published":
            assert job["attempt_count"] == attempts
            assert job["mock_reference"]
            return job
        assert job["state"] != "failed", job["error_code"]
        sleep(1)
    raise TimeoutError(f"Job {job_id} did not publish in time.")


def check_mock_publishing(client: httpx.Client, path: str, revision_id: str, media_id: str) -> None:
    request = {"revision_id": revision_id, "platforms": ["facebook"]}
    facebook, = api(client, "POST", path + "/publish", body=request)
    duplicate, = api(client, "POST", path + "/publish", body=request)
    assert facebook["id"] == duplicate["id"]

    scheduled_for = datetime.now(UTC) + timedelta(seconds=8)
    instagram, = api(client, "POST", path + "/publish", body={
        "revision_id": revision_id, "platforms": ["instagram"],
        "scheduled_for": scheduled_for.isoformat(), "simulate_failure": True,
    })
    assert instagram["state"] == "scheduled"
    first_job = complete_job(client, facebook["id"], attempts=1)
    assert first_job["media"]["id"] == media_id
    job = complete_job(client, instagram["id"], attempts=2)
    assert job["media"]["id"] == media_id
    assert job["attempts"][0]["error_code"] == "mock_transient_failure"
    assert datetime.fromisoformat(job["attempts"][0]["started_at"]) >= scheduled_for
    dashboard = api(client, "GET", "/api/dashboard")
    assert dashboard["published_posts"] == 1 and dashboard["failed_jobs"] == 0


def main(*, check_mock: bool = False) -> None:
    settings = get_settings()
    with httpx.Client(base_url="http://localhost:8000", timeout=70) as client:
        api(client, "GET", "/healthz")
        config = api(client, "GET", "/api/demo")
        assert config["live_ai_configured"], "The web container needs GROQ_API_KEY."
        api(client, "POST", "/api/session", status=204, body={"password": settings.demo_password.get_secret_value()})
        try:
            post = api(client, "POST", "/api/posts", status=201, body=BRIEF)
            path = f"/api/posts/{post['id']}"

            first = api(client, "POST", path + "/generate", body={})["revision"]
            assert first["model"] == settings.groq_model
            assert first["content"]["caption"] and first["content"]["cta"]
            assert first["validation_state"] != "unchecked", first["findings"]

            regenerated = api(client, "POST", path + "/generate", body={"expected_revision_id": first["id"]})["revision"]
            assert regenerated["number"] == 2 and regenerated["id"] != first["id"]
            assert regenerated["validation_state"] != "unchecked", regenerated["findings"]

            bad = api(client, "POST", path + "/edit", body={
                "expected_revision_id": regenerated["id"],
                "content": {"caption": "Get 95% off every order.", "hashtags": ["#Coffee"], "cta": "Order today."},
            })["revision"]
            assert bad["validation_state"] == "blocked", bad["findings"]
            error = api(client, "POST", path + "/review", status=409, body={"revision_id": bad["id"], "decision": "approved"})
            assert error["code"] == "validation_required"
            rejected = api(client, "POST", path + "/review", body={"revision_id": bad["id"], "decision": "rejected"})
            assert rejected["decision"] == "rejected"

            media_id = None
            if check_mock:
                upload = client.post(path + "/media", params={"filename": "coffee.png"}, content=PNG,
                                     headers={"Content-Type": "image/png"})
                media_id = upload.raise_for_status().json()["id"]

            fixed = api(client, "POST", path + "/edit", body={
                "expected_revision_id": bad["id"],
                "media_id": media_id,
                "content": {"caption": "Take a coffee break with us.", "hashtags": ["#Coffee"], "cta": "Drop by for a cup."},
            })
            assert fixed["decision"] is None
            revision = fixed["revision"]
            assert revision["validation_state"] == "passed", revision["findings"]
            error = api(client, "POST", path + "/publish", status=409, body={"revision_id": revision["id"], "platforms": ["facebook"]})
            assert error["code"] == "approval_required"
            approved = api(client, "POST", path + "/review", body={"revision_id": revision["id"], "decision": "approved"})
            assert approved["decision"] == "approved" and len(approved["history"]) == 2
            print("Live Groq smoke passed: generation, regeneration, claim checks, rejection, edits and explicit approval.", flush=True)
            if check_mock:
                assert config["mock_failure_simulation"] and media_id
                check_mock_publishing(client, path, revision["id"], media_id)
                print("Celery smoke passed: mock Facebook now, mock Instagram scheduled, retry, idempotency and approved media on both receipts.", flush=True)
        finally:
            api(client, "DELETE", "/api/session", status=204)


if __name__ == "__main__":
    main(check_mock="--mock-publishing" in sys.argv[1:])

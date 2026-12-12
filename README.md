# OmniStudio

I built OmniStudio to help small teams draft social posts, review the copy and media together, and publish on a schedule. The Facebook and Instagram mock adapters let you exercise the full workflow and inspect delivery receipts.

![OmniStudio publishing dashboard with draft, approved, scheduled, and published posts](docs/images/dashboard.png)

*Dashboard captured from the running app using sample posts.*

## Features

- **Draft with AI.** Generate captions, hashtags, and calls to action from a brief. Attach an image or video, or choose **Suggest from image** to draft copy from a photo.
- **Review before publishing.** Check factual claims against supplied business facts. Approve or reject a specific revision of the copy and its attachment. Changes create a new revision and require fresh approval.
- **Publish now or schedule.** Queue a job per destination, reschedule it before the first attempt, and inspect attempts, retries, and mock receipts.
- **Track delivery.** View post totals, scheduled and published counts, terminal failures, and per-platform job status.

## Run locally

Start Docker with Docker Compose. Clone the repository and copy the environment template.

```sh
git clone https://github.com/Sajjad01-chaus/OmniStudio.git
cd OmniStudio
cp .env.example .env
```

In PowerShell, use `Copy-Item .env.example .env`. Set `GROQ_API_KEY` in `.env` for generation and claim checks, then start the stack.

```sh
docker compose up --build -d
```

Open [localhost:8000](http://localhost:8000) and sign in with the local demo password `studio-demo`. Select **New post** and **Use example** to try the workflow. The [OpenAPI docs](http://localhost:8000/docs) describe the API.

Use `docker compose logs -f web worker beat` to follow the application logs. Use `docker compose down` to stop the stack while keeping the PostgreSQL volume.

## Architecture

```mermaid
flowchart LR
    Browser["Browser<br/>React and TypeScript"]
    Web["FastAPI<br/>UI and HTTP API"]
    Groq["Groq<br/>Text and vision models"]
    DB[("PostgreSQL<br/>Revisions, media, jobs, receipts")]
    Beat["Celery Beat"]
    Broker[("Redis broker")]
    Worker["Celery worker"]
    Mock["Facebook and Instagram<br/>Mock providers"]

    Browser <-->|"Same-origin requests"| Web
    Web <-->|"Generate and verify copy"| Groq
    Web <-->|"Save drafts and schedule jobs"| DB
    Beat -->|"Enqueue periodic scans"| Broker
    Broker -->|"Deliver scan tasks"| Worker
    Worker <-->|"Claim due jobs and record results"| DB
    Worker -->|"Simulate delivery"| Mock
```

- **Web and AI.** FastAPI serves the Vite-built React app and API. Groq uses `openai/gpt-oss-20b` for text generation and claim verification by default. `qwen/qwen3.8-27b` handles optional image suggestions. The server sends a resized photo with its metadata removed and keeps the original attachment for review.
- **Data and approval.** SQLAlchemy and Alembic manage the PostgreSQL schema. Each approval belongs to one revision, and review events retain the decision history. Demo sessions scope posts and attachment previews to an isolated workspace.
- **Scheduling and delivery.** PostgreSQL stores due times and retry state. A single Beat service sends scan tasks through Redis. Celery workers claim due jobs with row locks, check the approval, and recover expired leases. A unique post-and-platform job and a durable receipt prevent duplicate mock delivery.
- **Diagnostics.** Job details show attempts and schedule changes. Structured logs capture request IDs, latency, and worker outcomes. `/healthz` checks the database connection and migration table.

### Media limits

Each draft supports one JPEG, PNG, MP4, or WebM attachment up to 16 MB. Image suggestions accept JPEG and PNG images up to 32 megapixels. Claim checks apply to the written copy, and the reviewer approves the media with the revision.

## Tests

CI runs the Python tests against PostgreSQL, builds the frontend, and starts the Compose stack for a Celery publishing smoke test. For local integration tests, set `DATABASE_URL` and `TEST_DATABASE_URL` to a dedicated test database. The suite clears its application tables between tests.

```sh
pip install -r requirements-dev.txt
alembic upgrade head
alembic check
python -m pytest -q
npm --prefix frontend ci
npm --prefix frontend run build
```

With the Docker stack running, use the fixture-based publishing smoke test or run the live Groq workflow with your configured key.

```sh
docker compose exec -T web python - < tests/smoke_celery.py
docker compose exec -T web python - --mock-publishing < tests/smoke_live_groq.py
```

For PowerShell, pipe each script with `Get-Content -Raw`, for example `Get-Content -Raw tests/smoke_celery.py | docker compose exec -T web python -`.

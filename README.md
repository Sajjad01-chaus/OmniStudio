# OmniStudio

I built OmniStudio to take social posts from an AI-generated draft through explicit approval to scheduled delivery. It supports captions, hashtags, calls to action, media attachments, and image-based suggestions. The Facebook and Instagram mock adapters record a simulated delivery receipt for each published job.

## Run locally with Docker

```sh
git clone https://github.com/Sajjad01-chaus/OmniStudio.git
cd OmniStudio
```

1. Start Docker Desktop with the Linux engine.
2. Copy `.env.example` to `.env` and set `GROQ_API_KEY` in that file. The example uses `openai/gpt-oss-20b` and the local demo password `studio-demo`.
3. Run `docker compose up --build -d` and open [http://localhost:8000](http://localhost:8000). API documentation is at [http://localhost:8000/docs](http://localhost:8000/docs).
4. Sign in, select **New post**, and fill the brief or use the example. Generate, edit, approve, and choose destinations. To see a retry, select **Simulate a first-attempt failure** when publishing.
5. Run `docker compose logs -f web worker beat` for runtime logs. Use `docker compose down` to stop the stack. The PostgreSQL volume persists across restarts.

You can open the workspace without a Groq key. Generation and passing claim checks require the key. The app stores it server-side and excludes `.env` from Git and the build context.

## Architecture

The multi-stage Dockerfile builds a React and TypeScript SPA with Vite and packages it alongside FastAPI. The browser uses the same origin for static assets and the API. SQLAlchemy and Alembic own the relational schema. Redis is the Celery broker. A single Beat instance sends periodic scan tasks, and independent Celery worker processes perform publishing. PostgreSQL retains scheduled times and retry state when Beat, Redis, or a worker restarts.

- **Content and verification.** Groq structured outputs return caption, hashtags, and CTA. A second Groq call checks factual statements against business-provided facts. Local validation checks claim excerpts, evidence indexes, and terms including percentages, currencies, and guarantees. Blocked and unavailable checks prevent approval. The process checks the copy against supplied evidence and still requires explicit human review.
- **Media attachments.** A draft can include one JPEG, PNG, MP4, or WebM file up to 16 MB. Upload or replace it in the draft editor, preview it, and save the revision before approval. PostgreSQL stores the file and locks the reference to the approved copy. The mock receipt identifies the attachment it used. The AI claim check covers the text, and the reviewer checks the attachment. Preview URLs require a session in the post's workspace and support video byte ranges. Each workspace has a 128 MB storage budget.
- **Image suggestions.** Select **Suggest from image** on a JPEG or PNG preview to create a new editable draft. The server sends Groq a resized JPEG with source metadata removed and keeps the original attachment for review and publishing. The default `GROQ_VISION_MODEL` is `qwen/qwen3.8-27b`. The text model checks the suggested copy against the business facts before approval. Image suggestions accept photos up to 32 megapixels. Set `GROQ_VISION_MODEL` to an empty value to disable the feature.
- **Approval.** Each edit or regeneration creates a new revision. Review events are append-only. Approval and publish requests check the current revision under a row lock. The first job locks copy for that post, while allowing another destination to be added.
- **Publishing.** One job per post and platform. Retry delays are 15, 30, then 60 seconds plus jitter by default. Workers use `SELECT … FOR UPDATE SKIP LOCKED` to claim due jobs, recheck approval, and recover expired leases. A publishing receipt uses a stable, unique idempotency key and commits alongside the job’s Published status. Before the first attempt, a scheduled job can be rescheduled from Job details. Schedule changes keep the existing job and record both times. Future real provider integrations need provider-side idempotency or delivery reconciliation.
- **Demo access.** Each successful use of the shared demo password creates a separate workspace. The browser stores an opaque cookie. The server stores a token digest, scopes post and job queries to the session’s workspace, and applies daily AI limits per workspace and globally.
- **Dashboard.** Scheduled and Published count distinct posts with matching destination jobs. The counts can overlap if destinations are at different stages. Failed counts terminal jobs. Times are stored as UTC instants and displayed in the browser’s local timezone.
- **Operations.** API errors include a request ID. Structured logs include route templates, latency, outcome, and worker attempt details. Unexpected exceptions return a generic response and log stack locations without exception messages. `/healthz` checks that PostgreSQL and the migration table are accessible.

## Tests

Use a dedicated PostgreSQL test database. The integration suite clears its application tables between tests.

```sh
pip install -r requirements-dev.txt
export DATABASE_URL=postgresql+psycopg://studio:studio@localhost:5432/studio_test
export TEST_DATABASE_URL="$DATABASE_URL"
alembic upgrade head
alembic check
python -m pytest -q
npm --prefix frontend ci
npm --prefix frontend run build
```

CI creates an ephemeral PostgreSQL service and runs these checks. It also starts the Docker stack and checks publishing through Celery and Redis. Run the local workflow with a configured Groq API key from PowerShell.

```powershell
Get-Content -Raw tests/smoke_live_groq.py | docker compose exec -T web python - --mock-publishing
```

The test generates and regenerates copy with Groq, blocks an unsupported offer, checks rejection and explicit approval, and verifies immediate and scheduled mock delivery through Celery with retries and duplicate protection. Both mock receipts include the approved attachment. Omit `--mock-publishing` to stop after approval. To test the publishing stack without a key, run `Get-Content -Raw tests/smoke_celery.py | docker compose exec -T web python -` with the prevalidated fixture.

## Railway deployment

### Provision and configure Railway

1. In a new project, add **PostgreSQL** and **Redis**. Name the services `Postgres` and `Redis` to use the references below as written. Keep both private.
2. Add a GitHub-backed `web` service using `Sajjad01-chaus/OmniStudio` and the root `Dockerfile`. Keep the Dockerfile's default start command. In Settings, set the pre-deploy command to `alembic upgrade head` and the health check path to `/healthz`. Generate a public domain for this service and point it to port `8000`.
3. Set the web variables below. Use the full generated HTTPS origin for `APP_ORIGIN`, without a trailing slash or path. Set `GROQ_API_KEY` privately in Railway. Choose a hosted demo password of at least 12 characters.

   ```env
   DATABASE_URL=${{Postgres.DATABASE_URL}}
   PORT=8000
   APP_ORIGIN=https://YOUR-WEB-DOMAIN
   GROQ_API_KEY=<set-in-Railway>
   GROQ_MODEL=openai/gpt-oss-20b
   GROQ_VISION_MODEL=qwen/qwen3.8-27b
   DEMO_PASSWORD=<set-in-Railway>
   MOCK_FAILURES_ENABLED=true
   ```

4. Deploy `web`. Once `/healthz` returns `200`, add `worker` from the same GitHub repository. Set `DATABASE_URL=${{Postgres.DATABASE_URL}}` and `REDIS_URL=${{Redis.REDIS_URL}}`. Set the start command below. Leave Serverless off and keep the service private.

   ```sh
   celery -A app.celery_app:celery worker --concurrency=2 --loglevel=INFO
   ```

5. Add `beat` from the same repository. Set `REDIS_URL=${{Redis.REDIS_URL}}` and the start command below. Keep one replica, leave Serverless off, and keep the service private.

   ```sh
   celery -A app.celery_app:celery beat --schedule=/tmp/celerybeat-schedule --loglevel=INFO
   ```

### Verify and submit

Open the public URL in a fresh browser. Sign in with the hosted demo password and generate a Groq draft. Approve it and queue an immediate Facebook job. Schedule an Instagram job, optionally enable the first-attempt failure, and close the browser while it is pending. Reopen the **same browser profile** so it retains the workspace cookie. Confirm the scheduled job eventually publishes and its attempt history shows the retry. Check the Railway logs for the matching job and request IDs if an action fails.

Share the public URL, GitHub repository, hosted demo password, and short screen recording with the recruitment team. Use a share link the reviewer can open.

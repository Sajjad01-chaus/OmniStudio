import hashlib
import logging
import secrets
from collections.abc import Awaitable, Callable, Iterator
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from time import perf_counter
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Cookie, Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .ai import ContentEngine, GroqContentEngine
from .config import Settings, get_settings
from .db import get_session_factory, utcnow
from .errors import Problem
from .logging_config import configure_logging, request_id_context
from .media import FILE_LIMIT, IMAGE_TYPES, byte_range, prepare_vision_image, validate_media_type, validate_signature
from .models import Workspace
from .schemas import Brief, Dashboard, DemoConfig, Edit, ImageSuggestion, JobDetail, JobView, Login, MediaView, PostView, Publish, Reschedule, Review, RevisionInput
from .workflow import Workflow

configure_logging()
logger = logging.getLogger(__name__)
app = FastAPI(title="OmniStudio", version="0.1.0")
SESSION_COOKIE = "omnistudio_session"
DEMO_ACTOR = "Demo reviewer"


def session_scope() -> Iterator[Session]:
    with get_session_factory()() as session:
        yield session


Database = Annotated[Session, Depends(session_scope)]
AppSettings = Annotated[Settings, Depends(get_settings)]


def session_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@lru_cache
def content_engine() -> ContentEngine:
    return GroqContentEngine(get_settings())


AI = Annotated[ContentEngine, Depends(content_engine)]


def workspace_access(
    session: Database,
    token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> UUID:
    if not token:
        raise Problem(401, "login_required", "Sign in to open a demo workspace.")
    workspace = session.scalar(select(Workspace.id).where(
        Workspace.token_digest == session_digest(token), Workspace.expires_at > utcnow(),
    ))
    if workspace is None:
        raise Problem(401, "session_expired", "Sign in to create a new demo workspace.")
    return workspace


WorkspaceId = Annotated[UUID, Depends(workspace_access)]


def workflow(session: Database, workspace: WorkspaceId) -> Workflow:
    return Workflow(session, workspace)


Posts = Annotated[Workflow, Depends(workflow)]


def problem_response(status: int, code: str, message: str, **extra: object) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"code": code, "message": message, "request_id": request_id_context.get(), **extra},
    )


@app.middleware("http")
async def request_policy(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    request_id = uuid4().hex
    token = request_id_context.set(request_id)
    started = perf_counter()
    try:
        try:
            origin = request.headers.get("origin")
            if request.method not in {"GET", "HEAD", "OPTIONS"} and origin and origin != get_settings().app_origin:
                response = problem_response(403, "invalid_origin", "This request comes from an unexpected origin.")
            else:
                response = await call_next(request)
        except Exception:
            logger.exception("unexpected_request_error")
            response = problem_response(500, "internal_error", "The request could not be completed. Try again.")
        response.headers["X-Request-ID"] = request_id
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
            route = getattr(request.scope.get("route"), "path", None)
            logger.info("api_request", extra={
                "method": request.method, "route": route, "status": response.status_code,
                "duration_ms": round((perf_counter() - started) * 1000, 2),
            })
        return response
    finally:
        request_id_context.reset(token)


@app.exception_handler(Problem)
async def handle_problem(_request: Request, exc: Problem) -> JSONResponse:
    return problem_response(exc.status, exc.code, exc.message)


@app.exception_handler(RequestValidationError)
async def handle_input_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    fields = [{"field": ".".join(map(str, issue["loc"][1:])), "message": issue["msg"]} for issue in exc.errors()]
    return problem_response(422, "validation_error", "Check the highlighted input values.", fields=fields)


@app.exception_handler(SQLAlchemyError)
async def handle_db_error(_request: Request, exc: SQLAlchemyError) -> JSONResponse:
    logger.error("database_operation_failed", extra={"error_code": type(exc).__name__})
    return problem_response(503, "database_unavailable", "The database could not complete this request. Try again.")


@app.get("/healthz")
def health(session: Database) -> dict[str, str]:
    session.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar_one()
    return {"status": "ok"}


@app.get("/api/demo")
def demo_config(settings: AppSettings) -> DemoConfig:
    ai_configured = bool(settings.groq_api_key.get_secret_value())
    return DemoConfig(
        mock_failure_simulation=settings.mock_failures_enabled,
        live_ai_configured=ai_configured,
        media_max_bytes=FILE_LIMIT,
        image_suggestions_configured=ai_configured and bool(settings.groq_vision_model.strip()),
    )


@app.post("/api/session", status_code=204)
def login(payload: Login, session: Database, settings: AppSettings, response: Response) -> None:
    if not secrets.compare_digest(payload.password.encode(), settings.demo_password.get_secret_value().encode()):
        raise Problem(401, "wrong_password", "The demo password is incorrect.")
    token = secrets.token_urlsafe(32)
    duration = timedelta(days=7)
    session.add(Workspace(token_digest=session_digest(token), expires_at=utcnow() + duration))
    session.commit()
    response.set_cookie(
        SESSION_COOKIE, token, httponly=True, secure=settings.app_origin.startswith("https://"),
        samesite="strict", max_age=int(duration.total_seconds()),
    )


@app.delete("/api/session", status_code=204)
def logout(session: Database, workspace: WorkspaceId, response: Response) -> None:
    stored = session.get(Workspace, workspace)
    if stored is not None:
        stored.expires_at = utcnow()
        session.commit()
    response.delete_cookie(SESSION_COOKIE)


@app.get("/api/dashboard")
def dashboard(posts: Posts) -> Dashboard:
    return posts.dashboard()


@app.post("/api/posts", status_code=201)
def create_post(brief: Brief, posts: Posts) -> PostView:
    return posts.view(posts.create(brief))


@app.get("/api/posts/{post_id}")
def read_post(post_id: UUID, posts: Posts) -> PostView:
    return posts.view(posts.get_post(post_id))


@app.post("/api/posts/{post_id}/generate")
def generate(post_id: UUID, payload: RevisionInput, posts: Posts, ai: AI, settings: AppSettings) -> PostView:
    post = posts.get_post(post_id)
    posts.assert_editable(post_id, payload.expected_revision_id)
    if payload.media_id is not None:
        posts.get_media(post_id, payload.media_id)
    brief = Brief.model_validate(post.brief)
    if not settings.groq_api_key.get_secret_value():
        raise Problem(503, "ai_not_configured", "Set GROQ_API_KEY to enable generation.")
    posts.reserve_ai(settings)
    content = ai.generate(brief)
    validation = ai.validate(brief, content)
    return posts.save_revision(
        post_id, payload.expected_revision_id, content, validation, ai.model,
        media_id=payload.media_id, update_media="media_id" in payload.model_fields_set,
    )


@app.post("/api/posts/{post_id}/suggest-from-image")
def suggest_from_image(post_id: UUID, payload: ImageSuggestion, posts: Posts, ai: AI, settings: AppSettings) -> PostView:
    post = posts.get_post(post_id)
    posts.assert_editable(post_id, payload.expected_revision_id)
    asset = posts.get_media(post_id, payload.media_id)
    if asset.content_type not in IMAGE_TYPES:
        raise Problem(422, "image_required", "Choose a JPEG or PNG attachment for image suggestions.")
    if not settings.groq_api_key.get_secret_value() or not settings.groq_vision_model.strip():
        raise Problem(503, "vision_not_configured", "Image suggestions are unavailable. You can still edit the draft.")
    brief = Brief.model_validate(post.brief)
    image = prepare_vision_image(asset.data)
    posts.reserve_ai(settings)
    content = ai.suggest_from_image(brief, image)
    validation = ai.validate(brief, content)
    return posts.save_revision(
        post_id, payload.expected_revision_id, content, validation, ai.vision_model,
        media_id=payload.media_id, update_media=True,
    )


@app.post("/api/posts/{post_id}/edit")
def edit(post_id: UUID, payload: Edit, posts: Posts, ai: AI, settings: AppSettings) -> PostView:
    post = posts.get_post(post_id)
    posts.assert_editable(post_id, payload.expected_revision_id)
    if payload.media_id is not None:
        posts.get_media(post_id, payload.media_id)
    brief = Brief.model_validate(post.brief)
    if settings.groq_api_key.get_secret_value():
        posts.reserve_ai(settings)
    else:
        posts.session.rollback()
    validation = ai.validate(brief, payload.content)
    return posts.save_revision(
        post_id, payload.expected_revision_id, payload.content, validation, None,
        media_id=payload.media_id, update_media="media_id" in payload.model_fields_set,
    )


@app.post("/api/posts/{post_id}/media", status_code=201)
async def upload_media(
    post_id: UUID, request: Request, posts: Posts,
    filename: Annotated[str, Query(min_length=1, max_length=160)],
) -> MediaView:
    filename = filename.strip()
    if not filename or not filename.isprintable() or "/" in filename or "\\" in filename:
        raise Problem(422, "invalid_filename", "Choose a file with a valid name.")
    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    validate_media_type(content_type)
    content_length = request.headers.get("content-length", "")
    if content_length.isdecimal() and (len(content_length) > 18 or int(content_length) > FILE_LIMIT):
        raise Problem(413, "media_too_large", "Attachments must be 16 MB or smaller.")
    await run_in_threadpool(posts.get_post, post_id)
    await run_in_threadpool(posts.session.rollback)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > FILE_LIMIT:
            raise Problem(413, "media_too_large", "Attachments must be 16 MB or smaller.")
        data.extend(chunk)
    payload = bytes(data)
    validate_signature(content_type, payload)
    return await run_in_threadpool(posts.store_media, post_id, filename, content_type, payload)


@app.get("/api/posts/{post_id}/media/{media_id}", response_class=Response)
def preview_media(
    post_id: UUID, media_id: UUID, posts: Posts, range_header: Annotated[str | None, Header(alias="Range")] = None,
) -> Response:
    asset = posts.get_media(post_id, media_id)
    headers = {"Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff"}
    if range_header:
        limits = byte_range(range_header, asset.size_bytes)
        if limits is None:
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{asset.size_bytes}"})
        start, end = limits
        headers["Content-Range"] = f"bytes {start}-{end}/{asset.size_bytes}"
        return Response(posts.media_slice(asset, start, end - start + 1), status_code=206,
                        media_type=asset.content_type, headers=headers)
    return Response(asset.data, media_type=asset.content_type, headers=headers)


@app.post("/api/posts/{post_id}/review")
def review(post_id: UUID, payload: Review, posts: Posts) -> PostView:
    return posts.review(post_id, payload, DEMO_ACTOR)


@app.post("/api/posts/{post_id}/publish")
def publish(post_id: UUID, payload: Publish, posts: Posts, settings: AppSettings) -> list[JobView]:
    return posts.publish(post_id, payload, settings)


@app.get("/api/jobs/{job_id}")
def read_job(job_id: UUID, posts: Posts) -> JobDetail:
    return posts.job_detail(posts.get_job(job_id))


@app.patch("/api/jobs/{job_id}/schedule")
def reschedule_job(job_id: UUID, payload: Reschedule, posts: Posts) -> JobDetail:
    return posts.reschedule(job_id, payload)


frontend = Path(__file__).resolve().parents[1] / "frontend" / "dist"
if (frontend / "index.html").is_file():
    app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="frontend_assets")

    @app.get("/", include_in_schema=False)
    def serve_frontend() -> FileResponse:
        return FileResponse(frontend / "index.html", headers={"Cache-Control": "no-cache"})

"""Create the publishing workflow tables."""

from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    timestamp = sa.DateTime(timezone=True)
    op.create_table(
        "workspaces",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("token_digest", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", timestamp, nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
    )
    op.create_table(
        "ai_quota",
        sa.Column("scope", sa.String(64), primary_key=True),
        sa.Column("reset_day", sa.Date(), primary_key=True),
        sa.Column("requests", sa.Integer(), nullable=False),
    )
    op.create_table(
        "posts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("brief", sa.JSON(), nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
    )
    op.create_index("ix_posts_workspace_id", "posts", ["workspace_id"])
    op.create_table(
        "post_revisions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("post_id", sa.Uuid(), sa.ForeignKey("posts.id"), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("verification_facts", sa.JSON(), nullable=False),
        sa.Column("validation_state", sa.String(16), nullable=False),
        sa.Column("findings", sa.JSON(), nullable=False),
        sa.Column("model", sa.String(100)),
        sa.Column("created_at", timestamp, nullable=False),
        sa.UniqueConstraint("post_id", "number"),
        sa.UniqueConstraint("post_id", "id"),
        sa.CheckConstraint("validation_state IN ('passed','blocked','unchecked')", name="ck_revision_validation"),
    )
    op.create_table(
        "review_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("revision_id", sa.Uuid(), sa.ForeignKey("post_revisions.id"), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(16), nullable=False),
        sa.Column("actor", sa.String(80), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
        sa.UniqueConstraint("revision_id", "sequence"),
        sa.CheckConstraint("decision IN ('approved','rejected')", name="ck_review_decision"),
    )
    op.create_table(
        "publish_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("post_id", sa.Uuid(), nullable=False),
        sa.Column("revision_id", sa.Uuid(), nullable=False),
        sa.Column("platform", sa.String(16), nullable=False),
        sa.Column("idempotency_key", sa.String(120), nullable=False, unique=True),
        sa.Column("requested_at", timestamp),
        sa.Column("available_at", timestamp, nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("lease_until", timestamp),
        sa.Column("error_code", sa.String(80)),
        sa.Column("published_at", timestamp),
        sa.Column("simulate_failure", sa.Boolean(), nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
        sa.UniqueConstraint("post_id", "platform"),
        sa.ForeignKeyConstraint(["post_id", "revision_id"], ["post_revisions.post_id", "post_revisions.id"]),
        sa.CheckConstraint("platform IN ('facebook','instagram')", name="ck_job_platform"),
        sa.CheckConstraint("state IN ('queued','scheduled','processing','published','failed')", name="ck_job_state"),
    )
    op.create_index("ix_jobs_due", "publish_jobs", ["state", "available_at"])
    op.create_index("ix_jobs_lease", "publish_jobs", ["state", "lease_until"])
    op.create_table(
        "publish_attempts",
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("publish_jobs.id"), primary_key=True),
        sa.Column("number", sa.Integer(), primary_key=True),
        sa.Column("started_at", timestamp, nullable=False),
        sa.Column("finished_at", timestamp),
        sa.Column("outcome", sa.String(24)),
        sa.Column("error_code", sa.String(80)),
    )
    op.create_table(
        "mock_receipts",
        sa.Column("idempotency_key", sa.String(120), sa.ForeignKey("publish_jobs.idempotency_key"), primary_key=True),
        sa.Column("reference", sa.String(80), nullable=False, unique=True),
        sa.Column("platform", sa.String(16), nullable=False),
        sa.Column("published_at", timestamp, nullable=False),
    )


def downgrade() -> None:
    for name in ("mock_receipts", "publish_attempts", "publish_jobs", "review_events", "post_revisions", "posts", "ai_quota", "workspaces"):
        op.drop_table(name)

"""Record changes to scheduled publishing jobs."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    timestamp = sa.DateTime(timezone=True)
    op.create_table(
        "publish_schedule_changes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("publish_jobs.id"), nullable=False),
        sa.Column("previous_at", timestamp, nullable=False),
        sa.Column("scheduled_at", timestamp, nullable=False),
        sa.Column("changed_at", timestamp, nullable=False),
    )
    op.create_index("ix_publish_schedule_changes_job_id", "publish_schedule_changes", ["job_id"])


def downgrade() -> None:
    op.drop_table("publish_schedule_changes")

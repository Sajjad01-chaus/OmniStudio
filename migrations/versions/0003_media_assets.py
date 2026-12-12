"""Store optional media with approved revisions and mock receipts."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "media_assets",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("post_id", sa.Uuid(), sa.ForeignKey("posts.id"), nullable=False),
        sa.Column("filename", sa.String(160), nullable=False),
        sa.Column("content_type", sa.String(50), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.UniqueConstraint("post_id", "id"),
    )
    op.add_column("post_revisions", sa.Column("media_id", sa.Uuid()))
    op.create_foreign_key("fk_revision_media_post", "post_revisions", "media_assets", ["post_id", "media_id"], ["post_id", "id"])
    op.add_column("mock_receipts", sa.Column("media_id", sa.Uuid()))
    op.create_foreign_key("fk_mock_receipt_media", "mock_receipts", "media_assets", ["media_id"], ["id"])


def downgrade() -> None:
    op.drop_constraint("fk_mock_receipt_media", "mock_receipts", type_="foreignkey")
    op.drop_column("mock_receipts", "media_id")
    op.drop_constraint("fk_revision_media_post", "post_revisions", type_="foreignkey")
    op.drop_column("post_revisions", "media_id")
    op.drop_table("media_assets")

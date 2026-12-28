"""Product and post photos; withdrawn alerts."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    op.add_column("alerts", sa.Column("retracted", sa.Boolean, nullable=False, server_default=sa.false()))
    op.create_table(
        "own_product_images",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("own_product_id", sa.Integer, sa.ForeignKey("own_products.id"), nullable=False),
        sa.Column("angle", sa.String(10), nullable=False),
        sa.Column("color", sa.String(100), nullable=False),
        sa.Column("file", sa.String(64), nullable=False),
        sa.Column("phash", sa.String(16), nullable=False),
        sa.Column("width", sa.Integer, nullable=False),
        sa.Column("height", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("own_product_id", "file"),
    )
    op.create_table(
        "post_images",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("post_id", sa.Integer, sa.ForeignKey("posts.id"), nullable=False),
        sa.Column("external_id", sa.BigInteger, nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("file", sa.String(64), nullable=False),
        sa.Column("phash", sa.String(16), nullable=False),
        sa.Column("width", sa.Integer),
        sa.Column("height", sa.Integer),
        sa.Column("duplicate_of", sa.Integer, sa.ForeignKey("post_images.id")),
        sa.UniqueConstraint("post_id", "external_id"),
    )
    op.create_index("ix_post_images_status", "post_images", ["status"])
    op.create_index("ix_post_images_file", "post_images", ["file"])

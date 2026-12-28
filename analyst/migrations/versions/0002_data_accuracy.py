"""Product attributes, data status, price reviews and exchange rates."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def _text(name: str, size: int, default: str = "") -> sa.Column:
    return sa.Column(name, sa.String(size), nullable=False, server_default=default)


def _flag(name: str) -> sa.Column:
    return sa.Column(name, sa.Boolean, nullable=False, server_default=sa.false())


def upgrade() -> None:
    for column in (_text("storage", 20), _text("condition", 10), _text("color", 100),
                   _text("data_status", 10, "confirmed"), _text("review_reason", 300), _flag("approved")):
        op.add_column("offers", column)
    op.create_index("ix_offers_data_status", "offers", ["data_status"])
    op.add_column("product_matches", sa.Column("decided_at", sa.DateTime))

    # product_key alone was unique; now a model may be sold both new and used.
    old = sa.Table(
        "own_products", sa.MetaData(),
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(300), nullable=False),
        sa.Column("product_key", sa.String(300), nullable=False),
        sa.Column("category", sa.String(100), nullable=False),
        sa.Column("price", sa.Float),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("url", sa.String(500), nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
    )
    sqlite = op.get_bind().dialect.name == "sqlite"
    if not sqlite:
        op.drop_constraint("own_products_product_key_key", "own_products", type_="unique")
    with op.batch_alter_table("own_products", copy_from=old, recreate="always" if sqlite else "never") as batch:
        for column in (_text("storage", 20), _text("condition", 10), _text("color", 100),
                       sa.Column("cost", sa.Float), _flag("archived")):
            batch.add_column(column)
        batch.create_unique_constraint("uq_own_products_key_condition", ["product_key", "condition"])

    op.create_table(
        "exchange_rates",
        sa.Column("currency", sa.String(3), primary_key=True),
        sa.Column("day", sa.Date, primary_key=True),
        sa.Column("rate", sa.Float, nullable=False),
        sa.Column("rate_date", sa.Date, nullable=False),
        sa.Column("source", sa.String(50), nullable=False),
        sa.Column("fetched_at", sa.DateTime, nullable=False),
    )
    op.create_table(
        "price_reviews",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("offer_id", sa.Integer, sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("username", sa.String(50), nullable=False),
        sa.Column("decision", sa.String(10), nullable=False),
        sa.Column("old_price", sa.Float),
        sa.Column("old_currency", sa.String(3)),
        sa.Column("new_price", sa.Float),
        sa.Column("new_currency", sa.String(3)),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_price_reviews_offer_id", "price_reviews", ["offer_id"])

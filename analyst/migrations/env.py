"""Alembic entry point; the connection comes from analyst/migrate.py."""

from alembic import context

from analyst.db import Base

connection = context.config.attributes["connection"]
context.configure(connection=connection, target_metadata=Base.metadata)
with context.begin_transaction():
    context.run_migrations()

"""Database upgrades (Alembic). An existing SQLite file is copied to data/backups first."""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Optional

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, inspect

log = logging.getLogger(__name__)


def _config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations").replace("%", "%%"))
    return config


def backup(path: Path, label: str) -> Path:
    folder = path.parent / "backups"
    folder.mkdir(exist_ok=True)
    target = folder / f"{path.stem}-{datetime.now():%Y%m%d-%H%M%S}-before-{label}.db"
    with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(target)) as copy:
        source.backup(copy)
    log.info("Database backup: %s", target)
    return target


def _sqlite_file(engine: Engine) -> Optional[Path]:
    name = engine.url.database
    if engine.dialect.name != "sqlite" or not name or name == ":memory:":
        return None
    return Path(name)


def upgrade(engine: Engine) -> None:
    from .db import Base

    config = _config()
    head = ScriptDirectory.from_config(config).get_current_head()
    with engine.connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
        fresh = current is None and "posts" not in inspect(connection).get_table_names()
    if current == head:
        return
    if fresh:
        with engine.begin() as connection:
            Base.metadata.create_all(connection)
            config.attributes["connection"] = connection
            command.stamp(config, "head")
        return
    path = _sqlite_file(engine)
    if path:
        backup(path, str(head))
    # A separate engine without the foreign_keys pragma: SQLite rebuilds a table by dropping it.
    plain = create_engine(engine.url)
    try:
        with plain.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            if path:
                broken = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
                if broken:
                    raise RuntimeError("the upgrade would break references between tables")
    finally:
        plain.dispose()
    log.info("Database upgraded to %s", head)

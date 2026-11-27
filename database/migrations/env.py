"""Alembic migration environment.

The URL comes from ``config.attributes['database_url']`` (set by app.cli) or,
when run via the ``alembic`` command, from app.settings / .env.
"""
from __future__ import annotations

from alembic import context

import app.models  # noqa: F401  (registers all tables on Base.metadata)
from app.db import Base, make_engine
from app.settings import load_settings

config = context.config
target_metadata = Base.metadata


def _database_url() -> str:
    return config.attributes.get("database_url") or load_settings().database_url


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = make_engine(_database_url())
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            # SQLite cannot ALTER most columns in place; batch mode makes Alembic
            # rebuild the table instead, so future migrations just work.
            render_as_batch=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

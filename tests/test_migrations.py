"""Guards against models and migrations drifting apart.

If you change a model without generating a migration, this test fails and
tells you what is different.
"""
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect

from app.cli import alembic_config
from app.db import Base, make_engine


def test_upgrade_head_matches_models(settings):
    command.upgrade(alembic_config(settings), "head")
    engine = make_engine(settings.database_url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
        tables = set(inspect(conn).get_table_names())
    engine.dispose()
    assert diff == [], f"Models differ from migrations: {diff}"
    assert {"candidate_profiles", "skills", "job_preferences", "execution_logs"} <= tables


def test_downgrade_to_base_and_back(settings):
    cfg = alembic_config(settings)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")

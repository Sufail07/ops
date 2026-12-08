import asyncio
import os
import sys

import psycopg
import pytest
from alembic import command
from alembic.config import Config

if sys.platform == "win32":
    # psycopg refuses Windows' default ProactorEventLoop, which the Procrastinate schema step below
    # runs on. No effect on Linux, where CI and the service run.
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from core.db import Database
from core.notion import mapping as _mapping
from core.settings import get_settings

# Pin the reference schema. Property names are per-workspace configuration
# (config/notion_properties.yaml), and these tests are about mapping logic, not about what one
# Notion database happens to call its columns -- without this, pointing the checkout at a
# different workspace silently breaks seventeen tests that have nothing to do with naming.
# core/notion/mapping.py has its own test for the override path.
_mapping.load_properties()

_S = get_settings()


@pytest.fixture(scope="session")
def test_db_url():
    """Run tests only against the throwaway Neon test branch, never the production branch."""
    url, direct = _S.test_database_url, _S.test_database_url_unpooled or _S.test_database_url
    if not url:
        pytest.skip("TEST_DATABASE_URL not set (create a Neon test branch: neon checkout test --create)")
    assert url != _S.database_url and direct != _S.direct_url, "refusing to run tests against the production database"
    with psycopg.connect(direct, autocommit=True) as c:
        c.execute("DROP SCHEMA IF EXISTS public CASCADE")
        c.execute("CREATE SCHEMA public")
    saved = {k: os.environ.get(k) for k in ("DATABASE_URL", "DATABASE_URL_UNPOOLED")}
    os.environ["DATABASE_URL"], os.environ["DATABASE_URL_UNPOOLED"] = url, direct
    command.upgrade(Config("alembic.ini"), "head")
    import asyncio

    import procrastinate
    qa = procrastinate.App(connector=procrastinate.PsycopgConnector(conninfo=direct))

    async def _apply():
        async with qa.open_async():
            await qa.schema_manager.apply_schema_async()
    asyncio.run(_apply())
    yield url
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture(scope="session")
def _shared_db(test_db_url):
    d = Database(test_db_url)
    d.load_graph_inputs()  # open the pool once per session (Neon connection setup is ~1.5 s)
    yield d
    d.close()


@pytest.fixture()
def db(_shared_db):
    with _shared_db.pool.connection() as c:  # one statement: tests must not pay a round trip per table
        # Every table the migrations create. `events` and `runs` were missing, so a
        # 'meeting.extracted' marker written by one test made that meeting look already-extracted to
        # the next -- which is why existing tests each use their own meeting ids. State surviving
        # between tests is this fixture failing at its only job.
        #
        # `events` is append-only in production and a BEFORE TRUNCATE trigger enforces that
        # (migrations/versions/0001_core_schema.py). The guard is lifted for this one statement and
        # restored immediately: the trigger stays in force everywhere else, and this database is
        # already disposable -- test_db_url drops the whole schema at session start.
        c.execute("ALTER TABLE events DISABLE TRIGGER events_no_truncate")
        try:
            c.execute("TRUNCATE inbox, followups, proposals, risk_events, priority_snapshots, notion_writes, "
                      "edges, tasks, goals, people, alert_outbox, events, runs, slack_clicks, "
                      "meeting_events, meeting_bots CASCADE")
        finally:
            c.execute("ALTER TABLE events ENABLE TRIGGER events_no_truncate")
    return _shared_db

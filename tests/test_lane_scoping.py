"""`--lane` narrows a process to one lane.

The founder wall already holds in Notion (a second integration) and in Postgres (a second
database). What it did not hold in was the *process*: `tick.py` built both lanes, so one run held
both keys and `--notes-pending` returned both lanes' notes in a single array. For the scheduled
job that is merely untidy. For the reading step it is the whole problem, because that is the one
place where an agent is handed the text of a meeting.

These tests are about construction, not queries, so none of them needs a database: what is being
asserted is that the other lane's Database is never opened and its key never reaches a client.
"""
from datetime import date, datetime, timezone

import pytest

from core import runtime as R
from core.lane import FOUNDER, TEAM, Lane
from core.notifier import MemoryNotifier
from core.runtime import Runtime
from core.settings import Settings

# slack_oauth_token and groq_api_key are pinned to None rather than left out: Settings reads the
# repo's .env, so a developer who has either set would otherwise run a different code path here
# than CI does, and these tests would pass or fail depending on whose machine they ran on.
BOTH = dict(database_url="postgresql://team", notion_pat="ntn_team",
            notion_tasks_ds="T", notion_projects_ds="P", notion_meetings_ds="M",
            founder_database_url="postgresql://founder", notion_founder_pat="ntn_founder",
            notion_founder_tasks_ds="FT", notion_founder_projects_ds="FP",
            notion_founder_meetings_ds="FM", founder_slack_ids=("U-FOUNDER",),
            slack_oauth_token=None, groq_api_key=None)


class FakeDatabase:
    """Records every URL a process opened a pool against."""
    opened: list[str] = []

    def __init__(self, url, **kw):
        self.url = url
        FakeDatabase.opened.append(url)

    def close(self):
        pass


@pytest.fixture
def built(monkeypatch):
    """get_runtime with the two things that touch the outside world replaced."""
    FakeDatabase.opened = []
    monkeypatch.setattr(R, "Database", FakeDatabase)
    monkeypatch.setattr(R, "PgRunLog", lambda db: None)
    monkeypatch.setattr(R, "_rt", None)

    def build(only=None, **overrides):
        monkeypatch.setattr(R, "_rt", None)
        monkeypatch.setattr(R, "get_settings", lambda: Settings(**{**BOTH, **overrides}))
        FakeDatabase.opened = []
        return R.get_runtime(only)
    yield build
    R.set_runtime(None)


# ----- the boundary ------------------------------------------------------------------------------
def test_lane_team_never_opens_the_founder_database_or_builds_its_key(built):
    rt = built(TEAM)
    assert set(rt.lanes) == {TEAM}
    assert FakeDatabase.opened == ["postgresql://team"]       # the founder pool was never opened


def test_lane_founder_never_opens_the_team_database_or_builds_its_key(built):
    """The one that matters. A reading step started this way holds no team credential at all --
    not a filtered one, not an unused one."""
    rt = built(FOUNDER)
    assert set(rt.lanes) == {FOUNDER}
    assert FakeDatabase.opened == ["postgresql://founder"]
    assert rt.notion is None                                  # the team Notion key was never built
    assert rt.db.url == "postgresql://founder"                # and there is no team pool to fall back to


def test_without_the_flag_both_lanes_are_built_exactly_as_before(built):
    """The scheduled job keeps its old behaviour: --lane is opt-in, not a new default."""
    rt = built(None)
    assert set(rt.lanes) == {TEAM, FOUNDER}
    assert FakeDatabase.opened == ["postgresql://team", "postgresql://founder"]


def test_a_slack_token_does_not_give_a_founder_only_run_the_shared_notifier(built):
    """The team SlackNotifier carries the shared alerts channel, and it is built over the team
    database. A founder-only run must get the founder lane's own notifier -- the one with no
    channel to fall back to -- or an undeliverable founder message would be broadcast."""
    rt = built(FOUNDER, slack_oauth_token="xoxb-test")
    assert rt.slack is None
    assert rt.notifier is rt.lanes[FOUNDER].notifier
    assert FakeDatabase.opened == ["postgresql://founder"]


# ----- refusing rather than falling back ----------------------------------------------------------
def test_lane_founder_refuses_to_run_when_the_founder_lane_is_not_configured(built):
    """Silently processing the team lane instead would be the worst possible outcome: the caller
    asked for the confidential lane and would be told nothing was pending."""
    with pytest.raises(RuntimeError, match="founder lane is not configured"):
        built(FOUNDER, notion_founder_pat=None)


def test_one_database_for_both_lanes_is_refused_outright(built):
    """Not a warning. If both lanes point at one database every other guarantee is theatre."""
    with pytest.raises(RuntimeError, match="must not share the team database"):
        built(None, founder_database_url="postgresql://team")


# ----- what the agent is handed -------------------------------------------------------------------
class FakeNotion:
    def __init__(self, pages):
        self.pages = pages

    def query_all(self, ds, filter=None):
        return self.pages

    def page_text(self, pid):
        return f"{pid}: a long enough note to clear the forty-character minimum for extraction."


def _lane(name, page_id, db):
    return Lane(name, db, FakeNotion([{
        "id": page_id, "created_time": "2026-11-30T00:00:00Z",
        "properties": {"Meeting name": {"title": [{"plain_text": page_id}]},
                       "Date": {"date": {"start": "2026-11-30"}}}}]),
        MemoryNotifier(), f"{name}-T", f"{name}-P", f"{name}-M",
        frozenset({"U-FOUNDER"}) if name == FOUNDER else frozenset())


def test_a_scoped_run_hands_the_agent_one_lanes_notes_and_only_one(db):
    """The defect this flag closes, stated as the agent sees it: one array, one lane."""
    from core.followups.hours import WorkingHours
    from scripts.tick import _notes_pending

    hours = WorkingHours.from_settings(Settings(database_url="postgresql://x"))
    now = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
    assert hours.local_today(now) == date(2026, 12, 1)

    both = Runtime(db, MemoryNotifier(), lanes={TEAM: _lane(TEAM, "team-note", db),
                                                FOUNDER: _lane(FOUNDER, "founder-note", db)})
    assert {n["lane"] for n in _notes_pending(both, hours, now)} == {TEAM, FOUNDER}

    scoped = Runtime(db, MemoryNotifier(), lanes={FOUNDER: _lane(FOUNDER, "founder-note", db)})
    notes = _notes_pending(scoped, hours, now)
    assert {n["lane"] for n in notes} == {FOUNDER}
    assert [n["meeting_id"] for n in notes] == ["founder-note"]

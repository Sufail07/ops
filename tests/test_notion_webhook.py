"""A Notion page changed. Decide the proposal behind it, and nothing else.

The webhook's only job is speed. The half-hourly sweep already notices somebody moving a task out
of Draft; this makes it seconds by looking at the one page that changed.

Without the dispatch these tests pin, a Notion event fell through to resolve(), which looks for a
meeting bot, finds none, and raises "no lane owns this meeting" -- so every delivery would have
been queued, drained, and failed, forever.
"""
import itertools
from datetime import date

import pytest

from core.lane import TEAM, team_lane
from core.meetings.drain import handle
from core.notifier import MemoryNotifier
from core.notion import mapping as m
from core.runtime import Runtime
from core.settings import Settings

TODAY = date(2026, 12, 12)
CFG = Settings(database_url="postgresql://x", notion_tasks_ds="T", notion_projects_ds="P",
               notion_meetings_ds="M")
# A fresh meeting and page per test. save_proposals is ON CONFLICT DO NOTHING, so reusing one id
# would leave a proposal an earlier test had already decided -- and proposals_by_page only returns
# the undecided, so the next test would silently find nothing.
_n = itertools.count()

DRAFTS = {"tasks": {"status_draft": "Draft", "status_rejected": "Rejected",
                    "ignored_statuses": ["Draft", "Rejected"],
                    "status_map": {"To do": "todo", "Done": "done"}}}


@pytest.fixture
def drafts():
    m.load_properties(DRAFTS)
    yield
    m.load_properties()


class FakeNotion:
    """Returns one page, in whatever status the test is about."""

    def __init__(self, status="Draft", trashed=False, page="p"):
        self.status, self.trashed, self.page = status, trashed, page

    def _request(self, method, path, *a, **k):
        return {"id": self.page, "in_trash": self.trashed, "archived": False,
                "properties": {m.T_STATUS: {"type": "status", "status": {"name": self.status}}}}


def setup(db, status="Draft", trashed=False):
    i = next(_n)
    mtg, page = f"mtg-webhook-{i}", f"page-task-{i}"
    db.save_proposals(mtg, [{"local_id": "t1", "title": "Do the thing", "meeting_title": "Weekly"}])
    db.set_proposal_pages(mtg, {"t1": page})
    lane = team_lane(CFG, db, FakeNotion(status, trashed, page), MemoryNotifier())
    return lane, Runtime(db, MemoryNotifier(), lanes={TEAM: lane}), mtg, page


def event(name="page.properties_updated", page_id="", source="notion"):
    return {"id": 1, "source": source, "event": name,
            "payload": {"id": "evt-1", "type": name, "entity": {"id": page_id, "type": "page"}}}


def status_of(db, mtg, local_id="t1"):
    return db.get_proposal(mtg, local_id)["status"]


# ----- the dispatch, which is the part that was missing -------------------------------------
def test_a_notion_event_never_reaches_the_meeting_machinery(db, drafts):
    """resolve() refuses anything it cannot place, which is right for a Recall webhook and wrong
    here. Before the branch this raised on every single delivery."""
    lane, rt, mtg, page = setup(db)
    assert handle(rt, CFG, lane, event(page_id=page), TODAY)      # returns, rather than raising


def test_an_event_we_do_not_act_on_is_ignored_quietly(db, drafts):
    lane, rt, mtg, page = setup(db)
    assert handle(rt, CFG, lane, event("page.content_updated", page_id=page), TODAY) == "ignored page.content_updated"


def test_an_event_with_no_page_id_is_reported_not_crashed(db, drafts):
    lane, rt, mtg, page = setup(db)
    out = handle(rt, CFG, lane, event(page_id=""), TODAY)
    assert "no page id" in out


# ----- what the change actually meant --------------------------------------------------------
def test_leaving_draft_approves_the_proposal(db, drafts):
    lane, rt, mtg, page = setup(db, status="To do")
    handle(rt, CFG, lane, event(page_id=page), TODAY)
    assert status_of(db, mtg) == "Approved"


def test_moving_to_rejected_rejects_it(db, drafts):
    lane, rt, mtg, page = setup(db, status="Rejected")
    handle(rt, CFG, lane, event(page_id=page), TODAY)
    assert status_of(db, mtg) == "Rejected"


def test_binning_the_page_is_a_rejection_not_a_completion(db, drafts):
    """Somebody deleting a draft meant 'no'. Recording it as done would feed the graph a success
    that never happened."""
    lane, rt, mtg, page = setup(db, status="To do", trashed=True)
    handle(rt, CFG, lane, event(page_id=page), TODAY)
    assert status_of(db, mtg) == "Rejected"


def test_editing_a_draft_without_deciding_it_changes_nothing(db, drafts):
    """The common case by far: a webhook fires on every property change anybody makes."""
    lane, rt, mtg, page = setup(db, status="Draft")
    assert handle(rt, CFG, lane, event(page_id=page), TODAY) == "still a draft"
    assert status_of(db, mtg) == "Proposed"


def test_a_page_that_is_not_a_proposal_is_left_alone(db, drafts):
    """Most pages in a workspace are not ours. Touching them would be worse than ignoring them."""
    lane, rt, mtg, page = setup(db, status="To do")
    out = handle(rt, CFG, lane, event(page_id="some-other-page"), TODAY)
    assert "not a proposal" in out
    assert status_of(db, mtg) == "Proposed"


def test_a_second_delivery_decides_nothing_twice(db, drafts):
    """Notion retries a delivery it believes failed. The retry finds nothing to do, because only
    undecided proposals are ever looked up -- so the first decision, and its decided_by, stand."""
    lane, rt, mtg, page = setup(db, status="To do")
    assert handle(rt, CFG, lane, event(page_id=page), TODAY) == "t1 approved"
    assert "not a proposal" in handle(rt, CFG, lane, event(page_id=page), TODAY)
    assert status_of(db, mtg) == "Approved"


def test_a_workspace_without_drafts_does_nothing_at_all(db):
    """The whole flow is opt-in. A workspace that never added the status must not have its
    proposals decided by a webhook it did not ask for."""
    m.load_properties()
    lane, rt, mtg, page = setup(db, status="To do")
    assert "not configured" in handle(rt, CFG, lane, event(page_id=page), TODAY)
    assert status_of(db, mtg) == "Proposed"

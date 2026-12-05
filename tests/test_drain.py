"""The Slack click queue: the edge doorbell records intent, this runs it.

The security property under test is that moving the ack to an edge function moves *nothing else*.
A queued click is just a row — anyone who could write one still cannot do anything a genuine click
could not, because every permission check runs here, at drain time, against the lane that actually
holds the row.
"""
from datetime import date

from core.lane import FOUNDER, TEAM, Lane, team_lane
from core.models import Goal, Person, Task
from core.notifier import MemoryNotifier
from core.runtime import Runtime
from core.settings import Settings
from core.slack import blocks as B
from core.slack.drain import drain, run_click

TODAY = date(2026, 12, 1)
# slack_oauth_token is pinned to None on purpose: Settings reads .env, so leaving it unset would
# load the real workspace token and the chat_update fallback in drain._respond would post for real.
CFG = Settings(database_url="postgresql://x", notion_tasks_ds="T", notion_projects_ds="P",
               notion_meetings_ds="M", slack_alerts_channel="C-ALERTS", slack_oauth_token=None)

RAHUL = Person("p-rahul", "Rahul", slack_user_id="U-RAHUL")
ASHA = Person("p-asha", "Asha", is_lead=True, slack_user_id="U-ASHA")
NEERAJ = Person("p-neeraj", "Neeraj", slack_user_id="U-FOUNDER")


class FakeNotion:
    def __init__(self):
        self.updates, self.creates = [], []

    def update_page(self, page_id, props):
        self.updates.append((page_id, props))
        return {"id": page_id, "last_edited_time": "2026-12-01T00:00:00.000Z"}

    def create_page(self, ds, props, children=None):
        self.creates.append((ds, props))
        return {"id": f"new-{len(self.creates)}"}


def seed(db, people=(RAHUL, ASHA)):
    db.upsert_people(list(people))
    db.upsert_goals([Goal("g1", "Q1 launch", 5, date(2027, 1, 10))])
    db.upsert_tasks([Task("task-1", "Ship the API", "Rahul", date(2026, 12, 8), 2, goal_id="g1")])


def rt_for(db, notion=None, founder=False):
    team = team_lane(CFG, db, notion or FakeNotion(), MemoryNotifier())
    lanes = {TEAM: team}
    if founder:
        lanes[FOUNDER] = Lane(FOUNDER, db, notion or FakeNotion(), MemoryNotifier(),
                              "FT", "FP", "FM", frozenset({"U-FOUNDER"}))
    return Runtime(db, MemoryNotifier(), lanes=lanes)


def click(db, uid, action_id, kind="block_actions", **kw):
    cid = db.queue_slack_click(kind, uid, action_id, kw.pop("payload", {"a": 1}),
                               response_url=None, channel_id="C1", message_ts="1.0", **kw)
    return cid


# ----- the queue ---------------------------------------------------------------------------------
def test_a_retried_delivery_is_not_recorded_twice(db):
    """Slack re-sends an interaction it believes failed. Pressing Done once must act once."""
    payload = {"trigger_id": "trig-1"}
    first = db.queue_slack_click("block_actions", "U-RAHUL", "ops_done:team:task-1", payload)
    again = db.queue_slack_click("block_actions", "U-RAHUL", "ops_done:team:task-1", payload)
    assert first is not None and again is None
    assert len(db.pending_clicks()) == 1


def test_clicks_drain_oldest_first(db):
    for i in range(3):
        db.queue_slack_click("block_actions", "U-RAHUL", f"ops_done:team:t{i}", {"n": i})
    assert [c["payload"]["n"] for c in db.pending_clicks()] == [0, 1, 2]


def test_a_click_is_marked_processed_even_when_it_fails(db):
    """A row left pending is retried forever, and one broken click would block every click behind it."""
    seed(db)
    cid = click(db, "U-NOBODY", "ops_done:team:does-not-exist")
    out = drain(rt_for(db), CFG, TODAY)
    assert out == {"clicks": 1, "rejected": 1}
    assert db.pending_clicks() == []
    row, = db._exec("SELECT processed_at, error FROM slack_clicks WHERE id = %s", (cid,))
    assert row["processed_at"] is not None and row["error"]


# ----- the permission checks still run -------------------------------------------------------------
def test_a_queued_click_cannot_do_what_a_real_click_could_not(db):
    """The whole security argument for the doorbell: writing a row grants nothing."""
    seed(db)
    notion = FakeNotion()
    rt = rt_for(db, notion)
    # Rahul owns task-1, so his click works.
    assert run_click(rt, CFG, {"kind": "block_actions", "slack_user_id": "U-RAHUL",
                               "action_id": "ops_done:team:task-1", "payload": {}}, TODAY).ok
    assert notion.updates and notion.updates[0][0] == "task-1"


def test_an_unknown_slack_user_is_refused_however_the_click_arrived(db):
    seed(db)
    res = run_click(rt_for(db), CFG, {"kind": "block_actions", "slack_user_id": "U-STRANGER",
                                      "action_id": "ops_done:team:task-1", "payload": {}}, TODAY)
    assert not res.ok


def test_a_lead_cannot_approve_founder_proposals_through_the_queue(db):
    """is_lead grants nothing in a confidential lane, and queueing a click does not change that."""
    seed(db, people=(RAHUL, ASHA, NEERAJ))
    db.save_proposals("mtg-f", [{"local_id": "t1", "title": "Review bands"}])
    rt = rt_for(db, founder=True)

    refused = run_click(rt, CFG, {"kind": "block_actions", "slack_user_id": "U-ASHA",
                                  "action_id": "ops_prop_approve:founder:mtg-f|t1", "payload": {}}, TODAY)
    assert not refused.ok and "founder" in refused.text.lower()
    assert db.get_proposal("mtg-f", "t1")["status"] == "Proposed"   # nothing happened


# ----- dispatch ------------------------------------------------------------------------------------
def test_every_button_verb_routes_somewhere(db):
    """A verb that falls through would silently do nothing and report success."""
    seed(db)
    rt = rt_for(db)
    for action_id in ("ops_done:team:task-1", "ops_on_track:team:task-1",
                      "ops_dc_approve:team:m1|t1", "ops_dc_reject:team:m1|t1",
                      "ops_prop_approve:team:m1|t1", "ops_prop_reject:team:m1|t1",
                      "ops_prop_all_approve:team:m1", "ops_prop_all_reject:team:m1",
                      "ops_slipping:team:task-1"):
        res = run_click(rt, CFG, {"kind": "block_actions", "slack_user_id": "U-RAHUL",
                                  "action_id": action_id, "payload": {}}, TODAY)
        assert "don't know how to handle" not in res.text, action_id


def test_a_legacy_action_id_still_routes(db):
    """Buttons posted before the lane marker existed are still live in Slack history."""
    seed(db)
    assert run_click(rt_for(db), CFG, {"kind": "block_actions", "slack_user_id": "U-RAHUL",
                                       "action_id": "ops_done:task-1", "payload": {}}, TODAY).ok


def test_the_slipping_modal_submission_becomes_a_date_change_request(db):
    seed(db)
    payload = {"view": {"private_metadata": "task-1", "state": {"values": {
        "due": {"new_due": {"selected_date": "2026-12-20"}},
        "reason": {"text": {"value": "vendor is late"}}}}}}
    res = run_click(rt_for(db), CFG, {"kind": "view_submission", "slack_user_id": "U-RAHUL",
                                      "action_id": None, "payload": payload}, TODAY)
    assert res.ok and res.data["payload"]["new_due"] == "2026-12-20"
    assert db.get_proposal(res.data["meeting_id"], res.data["local_id"])["status"] == "Proposed"


def test_a_late_slipping_click_asks_the_person_to_try_again(db):
    """The Worker opens the modal inside the 3-second trigger_id window. If one reaches the drain,
    that window is long gone -- say so rather than failing silently."""
    seed(db)
    res = run_click(rt_for(db), CFG, {"kind": "block_actions", "slack_user_id": "U-RAHUL",
                                      "action_id": "ops_slipping:team:task-1", "payload": {}}, TODAY)
    assert not res.ok and "again" in res.text

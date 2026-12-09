"""Deciding one proposal must not take the others off the screen.

Every reply to a click replaces the original message. So a card listing fourteen proposals, with
one pressed, used to be replaced by a single line of result text -- and the other thirteen, still
Proposed and still needing a human, vanished from Slack with no way back: the card was already
marked sent, so no sweep would post it again.

This happened to a real person with real proposals. The rows survived; the only route to them was
a hand-written UPDATE.
"""
from datetime import date

from core.lane import TEAM, team_lane
from core.models import Goal, Person, Task
from core.notifier import MemoryNotifier
from core.runtime import Runtime
from core.settings import Settings
from core.slack import blocks as B
from core.slack.drain import drain

TODAY = date(2026, 12, 1)
CFG = Settings(database_url="postgresql://x", notion_tasks_ds="T", notion_projects_ds="P",
               notion_meetings_ds="M", slack_alerts_channel="C-ALERTS", slack_oauth_token=None)
LEAD = Person("p-asha", "Asha", is_lead=True, slack_user_id="U-ASHA")
MTG = "mtg-card"


class FakeNotion:
    def __init__(self):
        self.creates = []

    def create_page(self, ds, props, children=None):
        self.creates.append((ds, props))
        return {"id": f"page-{len(self.creates)}"}

    def update_page(self, page_id, props):
        return {"id": page_id, "last_edited_time": "2026-12-01T00:00:00.000Z"}


def setup(db, n=4):
    db.upsert_people([LEAD])
    db.upsert_goals([Goal("g1", "Q1 launch", 5, date(2027, 1, 10))])
    db.upsert_tasks([Task("task-1", "Ship the API", "Asha", date(2026, 12, 8), 2, goal_id="g1")])
    db.save_proposals(MTG, [{"local_id": f"t{i}", "title": f"Task {i}", "meeting_title": "Weekly"}
                            for i in range(1, n + 1)])
    lane = team_lane(CFG, db, FakeNotion(), MemoryNotifier())
    return lane, Runtime(db, MemoryNotifier(), lanes={TEAM: lane})


def decide(db, local_id, approve=True):
    verb = "prop_approve" if approve else "prop_reject"
    db.queue_slack_click("block_actions", "U-ASHA", f"ops_{verb}:team:{MTG}|{local_id}",
                         {"a": 1}, response_url=None, channel_id="C1", message_ts="1.0")


def test_the_others_are_still_on_the_card_after_one_is_decided(db):
    from core.slack.drain import _card_after
    lane, _rt = setup(db, n=4)
    db.decide_proposal(MTG, "t1", "Approved", "Asha")

    card = _card_after(lane, MTG)
    assert card is not None, "three proposals are still pending; the card must survive"
    text = str(card)
    for still_open in ("Task 2", "Task 3", "Task 4"):
        assert still_open in text, f"{still_open} fell off the card"
    assert "Task 1" in text, "the decided one should still be listed, showing its result"


def test_the_card_goes_away_only_when_nothing_is_left(db):
    from core.slack.drain import _card_after
    lane, _rt = setup(db, n=2)
    for lid in ("t1", "t2"):
        db.decide_proposal(MTG, lid, "Approved", "Asha")
    assert _card_after(lane, MTG) is None, "with nothing undecided the result line is the whole story"


def test_a_real_drain_redraws_rather_than_replaces(db, monkeypatch):
    """End to end through drain(), which is where the bug actually lived."""
    lane, rt = setup(db, n=3)
    sent = []
    monkeypatch.setattr("core.slack.drain._respond",
                        lambda click, text, blocks, token: sent.append((text, blocks)))

    decide(db, "t1")
    drain(rt, CFG, TODAY)

    assert len(sent) == 1
    text, blocks = sent[0]
    assert blocks is not None, "the reply carried no card, so the other two disappeared"
    assert text in str(blocks[0]), "the result of this click should head the redrawn card"
    assert "Task 2" in str(blocks) and "Task 3" in str(blocks)


def test_deciding_the_last_one_sends_plain_text(db, monkeypatch):
    lane, rt = setup(db, n=1)
    sent = []
    monkeypatch.setattr("core.slack.drain._respond",
                        lambda click, text, blocks, token: sent.append((text, blocks)))
    decide(db, "t1")
    drain(rt, CFG, TODAY)
    assert sent and sent[0][1] is None


def test_a_non_proposal_click_is_left_alone(db, monkeypatch):
    """Done / On track / Slipping have no card to redraw; they must not pay for a lookup."""
    lane, rt = setup(db, n=2)
    sent = []
    monkeypatch.setattr("core.slack.drain._respond",
                        lambda click, text, blocks, token: sent.append((text, blocks)))
    db.queue_slack_click("block_actions", "U-ASHA", "ops_done:team:task-1", {"a": 1},
                         response_url=None, channel_id="C1", message_ts="1.0")
    drain(rt, CFG, TODAY)
    assert sent and sent[0][1] is None

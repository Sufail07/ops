"""Agent extraction: the reading step runs in a Claude routine instead of through the gateway.

What matters here is that moving the *reading* out of process changes nothing about the *checking*.
core/extractor/extract.py:to_proposals is the deterministic half -- owner resolved through the alias
map, dates sanity-checked, unknown goals and unresolvable dependencies dropped, cycles broken -- and
both paths go through it. The first test is the one that would catch the two drifting apart.
"""
import json
from datetime import date
from types import SimpleNamespace

import pytest

from core.extractor.extract import RawExtraction
from core.gateway import Gateway, Routing
from core.lane import team_lane
from core.models import Goal, Person
from core.notifier import MemoryNotifier
from core.notion.sync import extract_new_meetings, pending_meeting_notes, save_extraction
from core.settings import Settings

TODAY = date(2026, 12, 1)
CFG = Settings(database_url="postgresql://x", notion_tasks_ds="T", notion_projects_ds="P",
               notion_meetings_ds="M")

NOTE = ("Rahul will write the API spec by 5 December for the Q1 launch goal. "
        "Meera picks up the backend once the spec lands, by 17 December.")

TASKS = [{"id": "t1", "title": "Write the API spec", "owner_name": "Rahul", "due_date": "2026-12-05",
          "goal_id": "g1", "confidence": 0.9, "evidence_quote": "Rahul will write the API spec"},
         {"id": "t2", "title": "Backend build", "owner_name": "Meera", "due_date": "2026-12-17",
          "goal_id": "g1", "depends_on": ["t1"], "confidence": 0.85, "evidence_quote": "once the spec lands"}]


class FakeNotion:
    def __init__(self, pages, texts):
        self.ds = {"P": [], "T": [], "M": pages}
        self.texts = texts
        self.updates = []

    def query_all(self, ds, filter=None):
        return self.ds[ds]

    def page_text(self, pid):
        return self.texts[pid]

    def list_users(self):
        return []

    def update_page(self, page_id, props):
        self.updates.append((page_id, props))
        return {"last_edited_time": "2026-12-01T00:00:00.000Z"}


def meeting(mid="mtg1", when="2026-11-30", title="Weekly sync"):
    return {"id": mid, "created_time": "2026-11-30T00:00:00Z", "properties": {
        "Meeting name": {"title": [{"plain_text": title}]}, "Date": {"date": {"start": when}}}}


def lane(db, notifier=None, pages=None, texts=None):
    notion = FakeNotion(pages if pages is not None else [meeting()], texts or {"mtg1": NOTE})
    return team_lane(CFG, db, notion, notifier or MemoryNotifier())


def gateway(tasks):
    reply = json.dumps({"tasks": tasks})
    return Gateway(Routing("t", {"T2": ["p/a"]}, {"extract_tasks": {"tiers": ["T2"]}}),
                   lambda model, **kw: SimpleNamespace(
                       choices=[SimpleNamespace(message=SimpleNamespace(content=reply))],
                       usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1)))


def seed(db):
    db.upsert_goals([Goal("g1", "Q1 launch", 5, date(2027, 1, 10))])
    db.upsert_people([Person("p-rahul", "Rahul", ("राहुल",)), Person("p-meera", "Meera")])


def proposals(db, meeting_id=None):
    sql = "SELECT local_id, payload FROM proposals"
    args = None
    if meeting_id:
        sql, args = sql + " WHERE meeting_id = %s", (meeting_id,)
    return [(r["local_id"], r["payload"]) for r in db._exec(sql + " ORDER BY local_id", args)]


# ----- the regression that matters ---------------------------------------------------------------
def test_the_agent_path_and_the_gateway_path_produce_identical_proposals(db):
    """Same input, two readers, one validator. If these ever differ, the deterministic half has
    stopped being the thing that decides.

    Two meetings rather than one run twice: `events` is append-only, so an extraction cannot be
    undone, and resetting between the halves would mean subverting a production guarantee inside a
    test. Identical text, identical extraction, different ids.
    """
    seed(db)
    pages = [meeting("mtg-gw"), meeting("mtg-agent")]
    texts = {"mtg-gw": NOTE, "mtg-agent": NOTE}

    gw_lane = lane(db, pages=[pages[0]], texts=texts)
    extract_new_meetings(gw_lane, gateway(TASKS), TODAY, send_cards=False)

    ag_lane = lane(db, pages=[pages[1]], texts=texts)
    note, = pending_meeting_notes(ag_lane, TODAY)
    save_extraction(ag_lane, note, RawExtraction.model_validate({"tasks": TASKS}), send_card=False)

    via_gateway, via_agent = proposals(db, "mtg-gw"), proposals(db, "mtg-agent")
    assert via_agent == via_gateway
    assert [lid for lid, _ in via_agent] == ["t1", "t2"]
    assert via_agent[0][1]["owner"] == "Rahul" and via_agent[1][1]["depends_on"] == ["t1"]


def test_the_deterministic_checks_still_run_on_agent_output(db):
    """An agent is not trusted more than a model was: the same output gets the same scrutiny."""
    seed(db)
    note, = pending_meeting_notes(lane(db), TODAY)
    save_extraction(lane(db), note, RawExtraction.model_validate({"tasks": [
        {"id": "t1", "title": "Ship it", "owner_name": "Nobody At All", "due_date": "2026-11-01",
         "goal_id": "not-a-goal", "depends_on": ["t9"], "confidence": 0.4},
    ]}), send_card=False)
    (_, p), = proposals(db)
    flags = " ".join(p["needs_attention"])
    assert p["owner"] is None and "not recognised" in flags       # unknown person not invented
    assert p["due"] is None and "before the meeting" in flags     # date in the past refused
    assert p["goal_id"] is None and "unknown goal id" in flags    # invented goal id dropped
    assert p["depends_on"] == [] and "not found" in flags         # dangling dependency dropped
    assert "low confidence" in flags


# ----- pending notes ------------------------------------------------------------------------------
def test_pending_notes_carry_what_the_agent_needs_and_nothing_it_should_invent(db):
    seed(db)
    note, = pending_meeting_notes(lane(db), TODAY)
    assert note["lane"] == "team" and note["meeting_id"] == "mtg1" and note["title"] == "Weekly sync"
    assert note["meeting_date"] == date(2026, 11, 30) and NOTE in note["text"]
    assert note["goals"] == [{"id": "g1", "name": "Q1 launch"}]   # the only ids it may use


def test_pending_notes_applies_every_skip_rule(db):
    seed(db)
    pages = [meeting("live"), {**meeting("gone"), "in_trash": True}, meeting("tiny")]
    texts = {"live": NOTE, "gone": NOTE, "tiny": "too short"}
    assert {n["meeting_id"] for n in pending_meeting_notes(lane(db, pages=pages, texts=texts), TODAY)} == {"live"}

    note, = pending_meeting_notes(lane(db, pages=pages, texts=texts), TODAY)
    save_extraction(lane(db, pages=pages, texts=texts), note, RawExtraction(tasks=[]), send_card=False)
    assert pending_meeting_notes(lane(db, pages=pages, texts=texts), TODAY) == []   # already extracted


def test_a_note_with_no_tasks_is_still_recorded_as_read(db):
    """Otherwise an empty meeting is offered to the agent again every day, forever."""
    seed(db)
    note, = pending_meeting_notes(lane(db), TODAY)
    assert save_extraction(lane(db), note, RawExtraction(tasks=[]), send_card=False) == 0
    assert pending_meeting_notes(lane(db), TODAY) == []


def test_the_approval_card_is_sent_once_the_extraction_is_stored(db):
    seed(db)
    n = MemoryNotifier()
    note, = pending_meeting_notes(lane(db, n), TODAY)
    save_extraction(lane(db, n), note, RawExtraction.model_validate({"tasks": TASKS}))
    (mid, title, rows), = n.proposal_cards
    assert (mid, title) == ("mtg1", "Weekly sync") and len(rows) == 2
    assert db._exec("SELECT count(*) n FROM tasks")[0]["n"] == 0   # nothing created in Notion yet


def test_send_card_false_leaves_the_card_for_the_sweeper_rather_than_marking_it_sent(db):
    """Why --no-card exists.

    A reading step that holds no Slack token gets a ConsoleNotifier, and ConsoleNotifier's
    send_proposals succeeds by printing. So the ordinary path would mark the card sent, and
    db.unposted_cards (card_sent_at IS NULL) could never offer it to the sweeper again: the
    proposals would sit in Postgres with nobody ever asked to approve them, while
    proposal_followups chased a card that was never posted.

    Not sending it at all is the honest state, and the next ordinary run posts it.
    """
    from core.notifier import ConsoleNotifier
    from core.services import sweep

    seed(db)
    console = lane(db, ConsoleNotifier())
    note, = pending_meeting_notes(console, TODAY)
    save_extraction(console, note, RawExtraction.model_validate({"tasks": TASKS}), send_card=False)

    waiting = db.unposted_cards(grace_seconds=0)
    assert [r["local_id"] for r in waiting] == ["t1", "t2"]       # still owed to a person

    posted = MemoryNotifier()
    assert sweep(db, posted, grace_seconds=0)["cards"] == 1
    (mid, _, rows), = posted.proposal_cards
    assert mid == "mtg1" and len(rows) == 2
    assert db.unposted_cards(grace_seconds=0) == []               # and not posted twice


# ----- the repair loop ----------------------------------------------------------------------------
def test_invalid_agent_output_is_rejected_rather_than_stored(db):
    seed(db)
    note, = pending_meeting_notes(lane(db), TODAY)
    with pytest.raises(Exception):
        RawExtraction.model_validate({"tasks": [{"title": "no id field"}]})
    assert proposals(db) == []
    assert pending_meeting_notes(lane(db), TODAY)   # still pending, so a retry picks it up

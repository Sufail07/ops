"""The founder lane: isolation that does not depend on remembering a filter.

Founder meetings cover pay, hiring, performance and fundraising. The whole design (core/lane.py)
is that the team path *cannot* reach them, so these tests assert the boundaries rather than the
happy path: who may approve, where a page is created, and what happens to a message that has
nowhere private to go.

The two lanes normally hold separate Postgres databases. Tests use one database and separate
Lane objects, because what is under test is the routing -- which client, which data source, which
permission rule -- not Postgres's ability to keep two databases apart.
"""
from datetime import date
from unittest.mock import MagicMock

import pytest

from core.alerts.format import Alert
from core.lane import FOUNDER, TEAM, Lane, team_lane
from core.models import Person
from core.notifier import MemoryNotifier
from core.runtime import Runtime, _founder_lane
from core.settings import Settings
from core.slack import actions as A
from core.slack.notifier import SlackNotifier

TODAY = date(2026, 12, 1)
CFG = Settings(database_url="postgresql://x", notion_tasks_ds="T", notion_projects_ds="P",
               notion_meetings_ds="M", slack_alerts_channel="C-ALERTS")

ASHA = Person("p-asha", "Asha", is_lead=True, slack_user_id="U-ASHA")        # team lead, not a founder
RAHUL = Person("p-rahul", "Rahul", slack_user_id="U-RAHUL")
NEERAJ = Person("p-neeraj", "Neeraj", slack_user_id="U-FOUNDER")             # founder


class FakeNotion:
    def __init__(self):
        self.creates, self.updates = [], []

    def create_page(self, ds, props, children=None):
        self.creates.append((ds, props))
        return {"id": f"new-{len(self.creates)}"}

    def update_page(self, page_id, props):
        self.updates.append((page_id, props))
        return {"id": page_id, "last_edited_time": "2026-12-01T00:00:00.000Z"}


def founder_lane(db, notion=None, notifier=None, approvers=("U-FOUNDER",)):
    return Lane(FOUNDER, db, notion or FakeNotion(), notifier or MemoryNotifier(),
                "FT", "FP", "FM", frozenset(approvers))


def slack_client():
    c = MagicMock()
    c.chat_postMessage.return_value = {"ok": True, "channel": "X"}
    return c


# ----- the lane is built only when it is complete ----------------------------------------------
def test_a_partly_configured_founder_lane_is_not_built():
    """Half a confidential lane is worse than none: it would read founder pages and have nowhere
    safe to put the result."""
    base = dict(database_url="postgresql://x", notion_founder_pat="ntn_x",
                founder_database_url="postgresql://f", notion_founder_tasks_ds="FT",
                notion_founder_projects_ds="FP", notion_founder_meetings_ds="FM",
                founder_slack_ids=("U-FOUNDER",))
    assert Settings(**base).founder_configured
    for missing in ("notion_founder_pat", "founder_database_url", "notion_founder_tasks_ds",
                    "notion_founder_projects_ds", "notion_founder_meetings_ds", "founder_slack_ids"):
        s = Settings(**{**base, missing: None if missing != "founder_slack_ids" else ()})
        assert not s.founder_configured, missing
        assert _founder_lane(s, None, "xoxb") is None, missing


def test_no_approvers_means_no_lane_rather_than_a_lane_anyone_can_approve():
    """is_approver falls open when nobody is a lead. A founder lane whose people table has no leads
    would therefore hand approval to every linked user, so it must never be built at all."""
    s = Settings(database_url="postgresql://x", notion_founder_pat="ntn_x",
                 founder_database_url="postgresql://f", notion_founder_tasks_ds="FT",
                 notion_founder_projects_ds="FP", notion_founder_meetings_ds="FM",
                 founder_slack_ids=())
    assert _founder_lane(s, None, "xoxb") is None


# ----- who may approve --------------------------------------------------------------------------
def test_a_team_lead_cannot_approve_founder_work():
    lane = founder_lane(None)
    people = [ASHA, RAHUL, NEERAJ]
    assert A.is_approver(ASHA, people, lane) is False          # a lead, but not a founder
    assert A.is_approver(RAHUL, people, lane) is False
    assert A.is_approver(NEERAJ, people, lane) is True
    assert A.is_approver(ASHA, people) is True                 # unchanged in the team lane


def test_the_fail_open_bootstrap_rule_does_not_apply_to_a_founder_lane():
    """This is the line the whole feature turns on. With no leads present the team rule lets anyone
    approve, which is the normal state of a freshly created founder people table."""
    nobodys_a_lead = [RAHUL, NEERAJ]
    assert A.is_approver(RAHUL, nobodys_a_lead) is True                      # team: falls open
    assert A.is_approver(RAHUL, nobodys_a_lead, founder_lane(None)) is False  # founder: stays shut


def test_a_lead_cannot_press_done_on_a_founder_task():
    from core.models import Task
    t = Task("f1", "Review compensation bands", "Neeraj", TODAY)
    lane = founder_lane(None)
    assert A.can_act_on(ASHA, t, lane) is False       # is_lead grants nothing here
    assert A.can_act_on(NEERAJ, t, lane) is True      # an approver may
    assert A.can_act_on(ASHA, t) is True              # unchanged in the team lane


# ----- where a page is created ------------------------------------------------------------------
def test_an_approved_founder_proposal_is_created_in_the_founder_database():
    notion = FakeNotion()
    lane = founder_lane(None, notion)
    A.cfg_create(lane, CFG, {"Name": "x"})
    assert [ds for ds, _ in notion.creates] == ["FT"]
    assert CFG.notion_tasks_ds not in [ds for ds, _ in notion.creates]


def test_the_team_lane_still_creates_in_the_shared_database():
    notion = FakeNotion()
    A.cfg_create(team_lane(CFG, None, notion, MemoryNotifier()), CFG, {"Name": "x"})
    assert [ds for ds, _ in notion.creates] == ["T"]


# ----- Slack: nothing is ever broadcast ----------------------------------------------------------
def test_an_undeliverable_founder_alert_is_dropped_not_posted_anywhere(db):
    """The one outcome this lane exists to prevent. Raising instead would have the outbox retry it
    forever; posting it anywhere shared is the breach."""
    db.upsert_people([NEERAJ])
    c = slack_client()
    n = SlackNotifier(db, "xoxb", None, c, people_ttl=0, never_broadcast=True,
                      approver_dms=("U-FOUNDER",))
    n.send(Alert("Nobody Linked", "off_track", "Compensation review is late\nbody", (), "slip"))
    assert c.chat_postMessage.call_count == 0

    n.send(Alert("Neeraj", "info", "h\nb", (), "digest"))      # a linked founder still gets theirs
    assert c.chat_postMessage.call_args.kwargs["channel"] == "U-FOUNDER"


def test_a_founder_proposal_card_goes_to_founders_not_a_channel(db):
    c = slack_client()
    n = SlackNotifier(db, "xoxb", None, c, people_ttl=0, never_broadcast=True,
                      approver_dms=("U-FOUNDER", "U-OTHER-FOUNDER"))
    n.send_proposals("m1", "Founder sync", [{"local_id": "t1", "status": "Proposed",
                                             "payload": {"title": "Review bands"}}], {})
    assert [k.kwargs["channel"] for k in c.chat_postMessage.call_args_list] == ["U-FOUNDER", "U-OTHER-FOUNDER"]


def test_a_confidential_lane_with_no_approvers_refuses_to_post_a_card(db):
    n = SlackNotifier(db, "xoxb", None, slack_client(), people_ttl=0, never_broadcast=True)
    with pytest.raises(RuntimeError):
        n.send_proposals("m1", "Founder sync", [{"local_id": "t1", "status": "Proposed",
                                                 "payload": {"title": "x"}}], {})


# ----- the digest never forwards founder work ----------------------------------------------------
def test_an_unlinked_founder_owner_gets_no_digest_rather_than_a_forwarded_one():
    """Forwarding is right for team work and wrong here: the fallback reader is chosen by is_lead,
    which in a founder people table is whoever happens to carry the flag."""
    from core.digest import build_digests
    from core.graph.engine import TaskGraph
    from core.models import Goal, Task
    from core.priority.engine import prioritise

    goal = Goal("g1", "Fundraise", 5, date(2027, 1, 10))
    tasks = [Task("f1", "Review compensation bands", "Neeraj", date(2026, 12, 4), 2, goal_id="g1")]
    people = [Person("p-neeraj", "Neeraj", slack_user_id=None),                  # not linked
              Person("p-asha", "Asha", is_lead=True, slack_user_id="U-ASHA")]    # would receive it
    g = TaskGraph(tasks, [goal])
    analysis = g.analyze(TODAY)
    items = prioritise(g, analysis, TODAY)

    forwarded = build_digests(g, analysis, items, people)
    assert "Asha" in {a.owner for a in forwarded}                 # team behaviour, unchanged

    confidential = build_digests(g, analysis, items, people, escalate=False)
    assert all("Review compensation bands" not in a.text for a in confidential)
    assert "Neeraj" not in {a.owner for a in confidential}


def test_only_founders_receive_a_founder_digest_even_if_someone_else_is_a_lead():
    """The roll-up goes to everyone flagged is_lead. In the founder database that flag belongs to
    whoever happens to carry it, which is not the same question as who is a founder."""
    from core.digest import build_digests
    from core.graph.engine import TaskGraph
    from core.models import Goal, Task
    from core.priority.engine import prioritise

    goal = Goal("g1", "Fundraise", 5, date(2027, 1, 10))
    tasks = [Task("f1", "Review compensation bands", "Neeraj", date(2026, 11, 20), 2, goal_id="g1"),
             Task("f2", "Draft the term sheet", "Asha", date(2026, 11, 25), 3, goal_id="g1")]
    people = [NEERAJ, ASHA]          # Asha is a lead here, but not a founder
    g = TaskGraph(tasks, [goal])
    analysis = g.analyze(TODAY)
    items = prioritise(g, analysis, TODAY)

    unrestricted = build_digests(g, analysis, items, people)
    assert "Asha" in {a.owner for a in unrestricted}            # today's team behaviour

    restricted = build_digests(g, analysis, items, people, escalate=False, only={"U-FOUNDER"})
    assert {a.owner for a in restricted} == {"Neeraj"}
    # and nothing about Asha's own task leaks into the one digest that is sent
    assert all("term sheet" not in a.text for a in restricted)


# ----- lane resolution ---------------------------------------------------------------------------
def test_a_task_is_resolved_to_the_lane_whose_database_holds_it(db):
    """A button carries only a page id. The lane has to be recovered by looking, because it decides
    both the permission rule and which Notion key writes."""
    from core.models import Goal, Task
    db.upsert_goals([Goal("g1", "Q1 launch", 5)])
    db.upsert_tasks([Task("team-1", "Ship the API", "Rahul", TODAY, 1, goal_id="g1")])
    team = team_lane(CFG, db, FakeNotion(), MemoryNotifier())
    rt = Runtime(db, MemoryNotifier(), lanes={TEAM: team})

    lane, task = A.lane_of_task(rt, "team-1")
    assert lane is team and task.title == "Ship the API"
    assert A.lane_of_task(rt, "not-a-task") == (None, None)


def test_acting_on_an_unknown_task_reports_it_missing_rather_than_guessing_a_lane(db):
    rt = Runtime(db, MemoryNotifier(), lanes={TEAM: team_lane(CFG, db, FakeNotion(), MemoryNotifier())})
    assert A.mark_done(rt, "U-RAHUL", "ghost").ok is False
    assert A.confirm_on_track(rt, "U-RAHUL", "ghost").ok is False
    assert A.slip_precheck(rt, "U-RAHUL", "ghost").ok is False


# ----- a whole poll, both lanes ------------------------------------------------------------------
class QueryableNotion(FakeNotion):
    """FakeNotion with per-data-source contents, so each lane sees only its own pages."""

    def __init__(self, ds: dict, texts: dict | None = None):
        super().__init__()
        self.ds, self.texts = ds, texts or {}

    def query_all(self, ds, filter=None):
        if ds not in self.ds:
            raise AssertionError(f"this lane's key reached data source {ds!r}, which is not its own")
        return self.ds[ds]

    def list_users(self):
        return []

    def page_text(self, pid):
        return self.texts[pid]


def test_a_full_poll_keeps_a_founder_meeting_inside_the_founder_lane(db, monkeypatch):
    """The wiring test behind the design: run the real poll over two lanes and check that nothing
    from the founder meeting appears in the team lane's Slack output.

    Note what this does and does not prove. In production the two lanes hold *different Postgres
    databases*, so cross-contamination there is impossible by construction and there is nothing for
    a test to assert. What code can still get wrong is the routing -- which Notion data source is
    read, which notifier is handed the card, whether a channel is used as a fallback -- and that is
    what is exercised here.
    """
    import json
    from types import SimpleNamespace

    from core.gateway import Gateway, Routing
    from core.poll import run_poll

    def gateway(owner):
        reply = json.dumps({"tasks": [{"id": "t1", "title": f"{owner}'s action", "owner_name": owner,
                                       "due_date": "2026-12-20", "confidence": 0.9}]})
        return Gateway(Routing("t", {"T2": ["p/a"]}, {"extract_tasks": {"tiers": ["T2"]}}),
                       lambda model, **kw: SimpleNamespace(
                           choices=[SimpleNamespace(message=SimpleNamespace(content=reply))],
                           usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1)))

    meeting = [{"id": "mtg-founder-1", "created_time": "2026-11-30T00:00:00Z", "properties": {
        "Meeting name": {"title": [{"plain_text": "Founder sync"}]},
        "Date": {"date": {"start": "2026-11-30"}}}}]
    secret = "Neeraj will finalise the compensation bands by 20 December."

    # Both lanes share one Database here; production gives them two. One consequence to be aware of
    # before trusting this test further than it goes: services.sweep is per lane but reads whatever
    # outbox its Database holds, so with a shared one the team sweep could pick up a founder card if
    # the lanes ran in the other order. That cannot happen with two databases, and it is why the
    # separation is a connection string rather than a filter.
    team_n, founder_n = MemoryNotifier(), MemoryNotifier()
    team = Lane(TEAM, db, QueryableNotion({"P": [], "T": [], "M": []}), team_n, "T", "P", "M")
    founder = Lane(FOUNDER, db, QueryableNotion({"FP": [], "FT": [], "FM": meeting},
                                                {"mtg-founder-1": secret}),
                   founder_n, "FT", "FP", "FM", frozenset({"U-FOUNDER"}))
    rt = Runtime(db, team_n, lanes={TEAM: team, FOUNDER: founder})
    rt.gateway = gateway("Neeraj")

    out = run_poll(rt, CFG)
    assert "error" not in out["lanes"][TEAM] and "error" not in out["lanes"][FOUNDER]

    # The founder meeting produced a proposal, and its approval card went to the founder lane only.
    assert out["lanes"][FOUNDER]["proposals"] == 1 and out["lanes"][TEAM]["proposals"] == 0
    assert [mid for mid, _, _ in founder_n.proposal_cards] == ["mtg-founder-1"]
    assert team_n.proposal_cards == []

    # Nothing the founder said reaches anything the team lane would send.
    team_text = " ".join(a.text for a in team_n.sent) + json.dumps(team_n.proposal_cards, default=str)
    assert "compensation" not in team_text.lower() and "Neeraj" not in team_text

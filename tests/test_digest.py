"""The morning digest: one DM per person, built from the daily ranking.

Most of this is pure (no database), because core/digest.py is pure. The last two tests exercise the
job end to end on real Postgres and guard the one thing that would break silently: a digest must not
mark risk events as notified.
"""
from datetime import date, datetime, timezone

from core.alerts.format import alert_from_row, alert_to_row
from core.digest import MAX_TASKS, build_digests
from core.followups.hours import WorkingHours
from core.graph.engine import Risk, TaskGraph
from core.models import Goal, Person, Task
from core.notifier import MemoryNotifier
from core.priority.engine import prioritise
from core.services import apply_snapshot, run_daily_digest
from core.slack import blocks as B

TODAY = date(2026, 12, 1)
GOAL = Goal("g1", "Q1 launch", 5, date(2027, 1, 10))
HOURS = WorkingHours()   # the dataclass defaults are the Settings defaults: Mon-Sat 09:30-18:30 IST


def person(name, **kw):
    kw.setdefault("slack_user_id", f"U-{name.upper()}")
    return Person(f"p-{name.lower()}", name, **kw)


def chain(a_due=date(2026, 12, 8)):
    return [Task("A", "API spec", "Rahul", a_due, 3, goal_id="g1", last_update=TODAY),
            Task("B", "Backend build", "Meera", date(2026, 12, 17), 5, goal_id="g1", depends_on=("A",),
                 last_update=TODAY),
            Task("C", "QA pass", "Priya", date(2026, 12, 24), 4, goal_id="g1", depends_on=("B",),
                 last_update=TODAY)]


def build(tasks, people, goals=(GOAL,), unconfirmed=(), today=TODAY):
    g = TaskGraph(tasks, goals)
    analysis = g.analyze(today)
    return g, analysis, build_digests(g, analysis, prioritise(g, analysis, today), people, unconfirmed)


# ----- who gets one ---------------------------------------------------------------------------
def test_one_digest_per_task_owner():
    people = [person("Rahul"), person("Meera"), person("Priya")]
    _, _, alerts = build(chain(), people)
    assert sorted(a.owner for a in alerts) == ["Meera", "Priya", "Rahul"]
    assert {a.kind for a in alerts} == {"digest"}


def test_somebody_with_no_tasks_is_not_messaged():
    people = [person("Rahul"), person("Meera"), person("Priya"), person("Idle")]
    _, _, alerts = build(chain(), people)
    assert "Idle" not in {a.owner for a in alerts}


def test_a_lead_with_nothing_of_their_own_still_gets_the_team_roll_up():
    tasks = [Task("A", "API spec", "Rahul", date(2026, 12, 2), 3, goal_id="g1", last_update=TODAY),
             Task("B", "Backend build", "Meera", date(2026, 12, 3), 2, goal_id="g1", depends_on=("A",),
                  last_update=TODAY)]
    people = [person("Rahul"), person("Meera"), person("Asha", is_lead=True)]
    g, analysis, alerts = build(tasks, people)
    assert analysis["A"].risk is Risk.OFF_TRACK, "precondition: A must be off track for a roll-up to exist"

    asha = next(a for a in alerts if a.owner == "Asha")
    team = next(i for i in asha.items if i.task_id == "_team")
    assert "Off track across the team" in team.text and "API spec" in team.text
    assert "nothing is assigned to you" in asha.text


def test_unowned_tasks_surface_on_the_lead_digest_only():
    tasks = [Task("A", "API spec", "Rahul", date(2026, 12, 8), 3, goal_id="g1", last_update=TODAY),
             Task("Z", "Nobody's job", None, date(2026, 12, 9), 1, goal_id="g1", last_update=TODAY)]
    _, _, alerts = build(tasks, [person("Rahul"), person("Asha", is_lead=True)])
    assert {a.owner for a in alerts} == {"Rahul", "Asha"}
    lead_text = next(a for a in alerts if a.owner == "Asha").text
    assert "Nobody owns these" in lead_text and "Nobody's job" in lead_text
    assert "Nobody owns these" not in next(a for a in alerts if a.owner == "Rahul").text


# ----- what is in it --------------------------------------------------------------------------
def test_task_items_carry_buttons_and_section_items_do_not():
    _, _, alerts = build(chain(), [person("Rahul"), person("Meera"), person("Priya")])
    rahul = next(a for a in alerts if a.owner == "Rahul")
    task_items = [i for i in rahul.items if not i.task_id.startswith("_")]
    assert task_items and all(i.actions == ("Done", "On track", "Slipping") for i in task_items)
    assert all(i.actions == () for i in rahul.items if i.task_id.startswith("_"))


def test_you_are_holding_up_names_the_people_waiting():
    tasks = [Task("A", "API spec", "Rahul", date(2026, 12, 2), 3, goal_id="g1", last_update=TODAY),
             Task("B", "Backend build", "Meera", date(2026, 12, 3), 2, goal_id="g1", depends_on=("A",),
                  last_update=TODAY)]
    _, analysis, alerts = build(tasks, [person("Rahul"), person("Meera")])
    assert analysis["A"].risk in (Risk.AT_RISK, Risk.OFF_TRACK)

    rahul = next(a for a in alerts if a.owner == "Rahul")
    holding = next(i for i in rahul.items if i.task_id == "_holding")
    assert "Meera" in holding.text and "Backend build" in holding.text
    # Meera is waiting, not holding anyone up herself
    assert not [i for i in next(a for a in alerts if a.owner == "Meera").items if i.task_id == "_holding"]


def test_a_healthy_task_does_not_claim_to_be_holding_anyone_up():
    _, analysis, alerts = build(chain(), [person("Rahul"), person("Meera"), person("Priya")])
    assert analysis["A"].risk not in (Risk.AT_RISK, Risk.OFF_TRACK)
    assert not [i for i in next(a for a in alerts if a.owner == "Rahul").items if i.task_id == "_holding"]


def test_pending_approvals_reach_the_lead():
    unconfirmed = [{"meeting_id": "m1", "created_at": datetime(2026, 11, 30, 9, tzinfo=timezone.utc)},
                   {"meeting_id": "m1", "created_at": datetime(2026, 11, 30, 9, tzinfo=timezone.utc)}]
    _, _, alerts = build(chain(), [person("Rahul"), person("Meera"), person("Priya"),
                                   person("Asha", is_lead=True)], unconfirmed=unconfirmed)
    assert "2 task(s) from a meeting" in next(a for a in alerts if a.owner == "Asha").text
    assert "Waiting on your yes" not in next(a for a in alerts if a.owner == "Rahul").text


# ----- limits and safety ----------------------------------------------------------------------
def test_task_ids_are_empty_so_the_digest_cannot_mute_slip_alerts():
    _, _, alerts = build(chain(), [person("Rahul"), person("Meera"), person("Priya")])
    assert alerts and all(a.task_ids == () for a in alerts)
    assert all(i.task_id for a in alerts for i in a.items if not i.task_id.startswith("_"))


def test_a_long_list_is_capped_and_says_how_many_are_left():
    tasks = [Task(f"T{n}", f"Task {n}", "Rahul", date(2026, 12, 5 + n), 1, goal_id="g1", last_update=TODAY)
             for n in range(12)]
    _, _, alerts = build(tasks, [person("Rahul")])
    rahul = alerts[0]
    assert len(rahul.items) <= B.MAX_ITEMS
    shown = [i for i in rahul.items if not i.task_id.startswith("_")]
    assert len(shown) == MAX_TASKS
    assert f"…and {12 - MAX_TASKS} more" in next(i for i in rahul.items if i.task_id == "_more").text


def test_the_roll_up_is_never_the_part_the_renderer_drops():
    tasks = [Task(f"T{n}", f"Task {n}", "Asha", date(2026, 12, 5 + n), 1, goal_id="g1", last_update=TODAY)
             for n in range(12)]
    tasks += [Task("A", "API spec", "Rahul", date(2026, 12, 2), 3, goal_id="g1", last_update=TODAY),
              Task("B", "Backend build", "Meera", date(2026, 12, 3), 2, goal_id="g1", depends_on=("A",),
                   last_update=TODAY)]
    _, _, alerts = build(tasks, [person("Asha", is_lead=True), person("Rahul"), person("Meera")])
    asha = next(a for a in alerts if a.owner == "Asha")
    assert len(asha.items) <= B.MAX_ITEMS
    assert [i.task_id for i in asha.items[-1:]] == ["_team"]     # survives the cap
    assert B.alert_blocks(asha) and len(B.alert_blocks(asha)) <= 50


def test_an_unlinked_owner_goes_to_their_backup_not_the_shared_channel():
    people = [person("Asha", is_lead=True),
              person("Meera"),
              Person("p-rahul", "Rahul", backup_id="p-meera", slack_user_id=None)]
    _, _, alerts = build(chain(), people)
    assert "Rahul" not in {a.owner for a in alerts}
    forwarded = [a for a in alerts if "Rahul has no Slack account linked" in a.text]
    assert len(forwarded) == 1 and forwarded[0].owner == "Meera"


def test_an_owner_known_only_by_an_alias_is_not_treated_as_unlinked():
    """The reroute must use the same name-then-alias rule the notifier delivers by. If it did not,
    'Rahul' in Notion against 'Rahul Nair' in Slack would send his whole list to Meera every day."""
    people = [person("Asha", is_lead=True), person("Meera"), person("Priya"),
              Person("p-rahul", "Rahul Nair", ("Rahul",), backup_id="p-meera", slack_user_id="U-RAHUL")]
    _, _, alerts = build(chain(), people)
    assert "Rahul" in {a.owner for a in alerts}
    assert not any("no Slack account linked" in a.text for a in alerts)


def test_an_unlinked_owner_with_no_backup_falls_back_to_the_lead():
    people = [person("Asha", is_lead=True), person("Meera"), person("Priya"),
              Person("p-rahul", "Rahul", slack_user_id=None)]
    _, _, alerts = build(chain(), people)
    forwarded = next(a for a in alerts if "Rahul has no Slack account linked" in a.text)
    assert forwarded.owner == "Asha"


def test_a_digest_renders_without_the_slip_footer():
    _, _, alerts = build(chain(), [person("Rahul"), person("Meera"), person("Priya")])
    rendered = B.alert_blocks(alerts[0])
    assert not any(b.get("type") == "context" and "Slipping" in str(b) for b in rendered)
    assert any(b.get("type") == "actions" for b in rendered)


def test_a_digest_survives_the_outbox_round_trip():
    _, _, alerts = build(chain(), [person("Rahul"), person("Meera"), person("Priya")])
    owner, severity, kind, text, task_ids, items = alert_to_row(alerts[0])
    back = alert_from_row({"owner": owner, "severity": severity, "kind": kind, "text": text,
                           "task_ids": task_ids, "items": items})
    assert back == alerts[0]


# ----- the job, on a real database ------------------------------------------------------------
class DownNotifier:
    """Slack is down: every send fails, so risk events stay un-notified and stay in the outbox."""
    def send(self, alert):
        raise ConnectionError("slack is down")

    def send_proposals(self, *a, **k):
        raise ConnectionError("slack is down")


def test_the_job_dms_each_owner_without_muting_slip_alerts(db):
    db.upsert_people([person("Rahul"), person("Meera"), person("Priya")])
    apply_snapshot(db, MemoryNotifier(), chain(), [GOAL], TODAY, quiet=True)   # baseline, no alerts
    # A real slip, but Slack is down: the risk events are recorded and left un-notified.
    apply_snapshot(db, DownNotifier(), [chain(a_due=date(2026, 12, 30))[0]], [], TODAY)
    pending = db._exec("SELECT task_id, notified_at FROM risk_events")
    assert pending and all(r["notified_at"] is None for r in pending), "precondition: slips awaiting notice"

    n = MemoryNotifier()
    out = run_daily_digest(db, n, TODAY, HOURS)
    assert out["recipients"] == 3 and out["sent"] == 3 and out["failed"] == 0
    assert sorted(a.owner for a in n.sent) == ["Meera", "Priya", "Rahul"]
    assert all(a.kind == "digest" and a.task_ids == () for a in n.sent)
    # The real regression: a digest carrying task ids would stamp these and silence slips for an hour.
    assert all(r["notified_at"] is None for r in db._exec("SELECT notified_at FROM risk_events"))


def test_running_the_job_twice_in_a_day_sends_once(db):
    db.upsert_people([person("Rahul"), person("Meera"), person("Priya")])
    apply_snapshot(db, MemoryNotifier(), chain(), [GOAL], TODAY, quiet=True)

    n = MemoryNotifier()
    run_daily_digest(db, n, TODAY, HOURS)
    again = run_daily_digest(db, n, TODAY, HOURS)
    assert again["queued"] == 0 and again["already_sent"] == 3
    assert len(n.sent) == 3


def test_the_cron_skips_days_the_team_does_not_work():
    sunday = date(2026, 12, 6)
    assert sunday.weekday() == 6
    assert not HOURS.is_working_day(sunday)
    assert HOURS.is_working_day(date(2026, 12, 5))      # Saturday is a working day here

"""Procrastinate jobs. Thin wrappers: real logic lives in core/services.py. Every job is idempotent."""
from __future__ import annotations

from datetime import date

from procrastinate import RetryStrategy

from core.models import Goal, Status, Task
from core.queue import app
from core.runtime import get_runtime
from core import services

RETRY = RetryStrategy(max_attempts=5, exponential_wait=2)


def _task(d: dict) -> Task:
    return Task(d["id"], d["title"], d.get("owner"), date.fromisoformat(d["due"]) if d.get("due") else None,
                d.get("estimate_days", 1), Status(d.get("status", "todo")), d.get("goal_id"),
                tuple(d.get("depends_on", ())),
                date.fromisoformat(d["last_update"]) if d.get("last_update") else None)


def _goal(d: dict) -> Goal:
    return Goal(d["id"], d["name"], d.get("weight", 3),
                date.fromisoformat(d["target_date"]) if d.get("target_date") else None)


@app.task(name="apply_snapshot", retry=RETRY, queueing_lock=None)
def apply_snapshot(tasks: list[dict], goals: list[dict], today: str) -> int:
    rt = get_runtime()
    alerts = services.apply_snapshot(rt.db, rt.notifier, [_task(t) for t in tasks], [_goal(g) for g in goals],
                                     date.fromisoformat(today))
    return len(alerts)


@app.task(name="daily_plan", retry=RETRY)
def daily_plan(today: str) -> int:
    return len(services.run_daily_plan(get_runtime().db, date.fromisoformat(today)))


# ----- scheduled and event jobs ------------------------------------------------------------
from datetime import datetime, timezone  # noqa: E402

from core.followups.hours import WorkingHours  # noqa: E402
from core.settings import get_settings  # noqa: E402


@app.periodic(cron="*/15 * * * *")
@app.task(name="followup_tick", queueing_lock="followup_tick", retry=RETRY)
def followup_tick(timestamp: int) -> dict:
    rt = get_runtime()
    now, hours = datetime.now(timezone.utc), WorkingHours.from_settings(get_settings())
    return {n: services.followup_tick(ln.db, ln.notifier, now, hours) for n, ln in rt.active_lanes().items()}


@app.periodic(cron="30 3 * * *")  # 09:00 IST
@app.task(name="daily_plan_cron", queueing_lock="daily_plan_cron", retry=RETRY)
def daily_plan_cron(timestamp: int) -> dict:
    """Rank the day's work and DM each person their own list. Weekends and holidays are skipped.

    Run per lane: founders get a digest of founder work, drawn from the founder database and sent
    only to founders. The two never appear in the same message because they never share a Database.
    """
    rt = get_runtime()
    hours = WorkingHours.from_settings(get_settings())
    today = hours.local_today(datetime.now(timezone.utc))
    if not hours.is_working_day(today):
        return {"skipped": "not a working day", "day": today.isoformat()}
    return {n: services.run_daily_digest(ln.db, ln.notifier, today, hours,
                                         escalate=not ln.confidential,
                                         only=ln.approvers if ln.confidential else None)
            for n, ln in rt.active_lanes().items()}


@app.task(name="process_inbox_event", retry=RETRY)
def process_inbox_event(event_id: str, source: str, payload: dict) -> None:
    """Webhook events land here. The Notion page sync is the next build step; for now the event is
    recorded in the append-only log so nothing is lost, and the inbox row is marked processed."""
    db = get_runtime().db
    db.append_event(f"{source}.event_received", payload.get("entity", {}).get("id"), {"type": payload.get("type")},
                    "webhook")
    db.mark_inbox_processed(event_id)


@app.periodic(cron="*/5 * * * *")
@app.task(name="reconcile_poll", queueing_lock="reconcile_poll", retry=RETRY)
def reconcile_poll(timestamp: int) -> dict:
    """Every 5 minutes: sync Notion, alert on slips, extract meeting notes, send due follow-ups."""
    from core.poll import run_poll
    return run_poll(get_runtime(), get_settings())


@app.periodic(cron="*/5 * * * *")
@app.task(name="meeting_tick", queueing_lock="meeting_tick", retry=RETRY)
def meeting_tick(timestamp: int) -> dict:
    """Every 5 minutes: turn finished meetings into Notion pages.

    Separate from reconcile_poll on purpose. This one talks to Recall and Soniox, and a vendor
    being slow or down must not hold up the Notion sync, the slip alerts or the follow-ups -- the
    things that work even when nobody recorded anything.
    """
    from datetime import datetime, timezone

    from core.followups.hours import WorkingHours
    from core.meetings.drain import drain_meetings
    from core.settings import get_settings

    cfg = get_settings()
    today = WorkingHours.from_settings(cfg).local_today(datetime.now(timezone.utc))
    return drain_meetings(get_runtime(), cfg, today)


@app.periodic(cron="* * * * *")
@app.task(name="sweep_outbox", queueing_lock="sweep_outbox", retry=RETRY)
def sweep_outbox(timestamp: int) -> dict:
    """Every minute: resend any alert or approval card that was saved but never delivered.

    Every lane, not just the team one: each has its own alert_outbox, and an unswept outbox queues
    forever with nothing draining it.
    """
    rt = get_runtime()
    return {n: services.sweep(ln.db, ln.notifier) for n, ln in rt.active_lanes().items()}

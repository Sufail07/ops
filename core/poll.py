"""One poll cycle: run queued Slack clicks, then per lane pull Notion, alert on slips, write outputs
back, extract new meeting notes, and send any follow-ups that are due. Used by the 5-minute scheduled job and the admin 'poll now' endpoint.

Each lane (core/lane.py) has its own Notion key, its own Postgres database and its own Slack audience,
so this is the same work run twice over two populations that never meet. A failure in one lane must
not stop the other, which is why each is wrapped on its own.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from core import services
from core.followups.hours import WorkingHours
from core.lane import TEAM, Lane
from core.notion import sync
from core.runtime import Runtime
from core.settings import Settings

log = logging.getLogger("ops.poll")


def poll_lane(lane: Lane, gateway, hours: WorkingHours, now: datetime) -> dict:
    today = hours.local_today(now)
    # Per-lane lock: the two lanes touch different databases, so they must not block each other.
    with lane.db.try_lock(f"notion_sync:{lane.name}") as got:
        if not got:
            return {"skipped": "another sync is running"}
        res = sync.sync_notion(lane, today)
        extracted = sync.extract_new_meetings(lane, gateway, today) if gateway else 0
    # Follow-ups right after the sync (not on a separate 15-minute clock): the unique dedupe key makes this safe.
    tick = services.followup_tick(lane.db, lane.notifier, now, hours)
    swept = services.sweep(lane.db, lane.notifier)
    return {"resent": swept["sent"] + swept["cards"], "tasks": res.tasks_seen, "changed": res.tasks_changed,
            "alerts": res.alerts, "writebacks": res.writebacks, "warnings": len(res.warnings),
            "decided_in_notion": res.decided_in_notion,
            "proposals": extracted, "followups_sent": tick["sent"]}


def run_poll(rt: Runtime, cfg: Settings, now: datetime | None = None) -> dict:
    if not rt.lanes:
        return {"skipped": "Notion not configured"}
    now = now or datetime.now(timezone.utc)
    hours = WorkingHours.from_settings(cfg)
    out: dict = {}

    # Queued Slack clicks run FIRST, for two reasons. The doorbell can only record intent -- it
    # holds a credential that cannot read a task, let alone create one -- so this is the only place
    # a button is actually carried out. And doing it before the sync means a task approved by a
    # click is already in Notion when the sync below reads it, instead of waiting a whole cycle.
    #
    # This is the backstop, not the fast path: the Worker wakes the routine on a click, which
    # drains within seconds. That wake can be lost (fires are rate limited), and an approval that
    # silently never happens is far worse than a slow one -- so the poll drains unconditionally.
    from core.slack.drain import drain      # local: core.slack pulls in the Slack client
    try:
        clicks = drain(rt, cfg, hours.local_today(now))
    except Exception as e:  # noqa: BLE001  a bad click queue must not stop the sync
        log.exception("draining queued clicks failed")
        clicks = {"error": f"{type(e).__name__}: {e}"}

    for name, lane in rt.lanes.items():
        try:
            out[name] = poll_lane(lane, rt.gateway, hours, now)
        except Exception as e:  # noqa: BLE001  one lane failing must not strand the other
            log.exception("poll failed for the %s lane", name)
            out[name] = {"error": f"{type(e).__name__}: {e}"}
    # The team lane's counters stay at the top level so existing callers and the admin endpoint read
    # exactly as they did before the founder lane existed.
    return ({**out.get(TEAM, {}), "clicks": clicks, "lanes": out} if TEAM in out
            else {"clicks": clicks, "lanes": out})

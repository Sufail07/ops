"""What the Slack buttons do. Plain functions (no Slack objects) so each rule is unit-testable.

Rules (the "AI proposes, a person confirms" principle, enforced in code):
  * A person must be linked to a Slack account to act at all.
  * Done / On track / Slipping: only the task's owner, a lead, or anyone if the task has no owner.
  * A date change is only a REQUEST until a lead approves it; only then is Notion written.
  * Meeting proposals create nothing until someone approves; approval is atomic (claimed exactly once).
  * Bootstrap: if no lead is configured yet, any linked person counts as an approver.
  * None of that bootstrap leniency applies in a confidential lane (core/lane.py): there, the
    explicit approver list is the whole rule and is_lead grants nothing.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from core import services
from core.lane import TEAM, Lane
from core.models import Person, Task
from core.notion import mapping as m
from core.runtime import Runtime
from core.settings import Settings

UUID = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$", re.I)


@dataclass
class ActionResult:
    ok: bool
    text: str
    data: dict[str, Any] = field(default_factory=dict)


def _who(lane: Lane, slack_uid: str) -> tuple[Person | None, list[Person]]:
    """Identify the clicker *within this lane*. Being linked in the team lane says nothing about
    the founder lane: each has its own people table, and that is the point."""
    people = lane.db.load_people()
    return next((p for p in people if p.slack_user_id == slack_uid), None), people


def _ordered(rt: Runtime, prefer: str | None):
    """Lanes to search, the hinted one first.

    Buttons carry their lane in the action_id (core/slack/blocks.py:action_id) and Slack HMAC-signs
    the payload, so the hint is trustworthy. Honouring it means one database is queried instead of
    every one -- and it disambiguates if two lanes ever did hold the same id. The scan remains as
    the fallback for buttons posted before the marker existed.
    """
    lanes = rt.active_lanes()
    if prefer and prefer in lanes:
        return [lanes[prefer], *(v for k, v in lanes.items() if k != prefer)]
    return list(lanes.values())


def lane_of_task(rt: Runtime, task_id: str, prefer: str | None = None) -> tuple[Lane | None, Task | None]:
    """Which lane holds this task? Answered by looking, not by a flag on the row.

    A button carries only a page id, so the lane has to be recovered before anything is checked or
    written -- it decides both the permission rule and which Notion key performs the write. Lanes
    hold disjoint sets of Notion page ids, so at most one can match.
    """
    for lane in _ordered(rt, prefer):
        tasks, _ = lane.db.load_graph_inputs()
        if (t := next((t for t in tasks if t.id == task_id), None)):
            return lane, t
    return None, None


def lane_of_meeting(rt: Runtime, meeting_id: str, prefer: str | None = None) -> Lane | None:
    """Which lane holds this meeting's proposals? Same reasoning as lane_of_task."""
    for lane in _ordered(rt, prefer):
        if lane.db.get_proposals(meeting_id):
            return lane
    return None


def is_approver(person: Person | None, people: list[Person], lane: Lane | None = None) -> bool:
    """May this person approve proposals in this lane?

    The team rule below falls open on purpose: a workspace with nobody marked is_lead lets anyone
    approve, so a fresh install is usable. That is exactly wrong for a confidential lane, whose
    people table normally has no leads at all -- it would hand founder approval to every linked
    user. So a confidential lane is governed only by its explicit approver list, and core/runtime.py
    refuses to build one with an empty list rather than let it reach this function.
    """
    if lane is not None and lane.confidential:
        return bool(person) and person.slack_user_id in lane.approvers
    return bool(person) and (person.is_lead or not any(p.is_lead for p in people))


def can_act_on(person: Person | None, task: Task, lane: Lane | None = None) -> bool:
    """May this person press Done / On track / Slipping on this task?

    In a confidential lane is_lead grants nothing: being a team lead must never carry over into
    founder work. Approvers may act on anything in their own lane; everyone else only on their own.
    """
    if lane is not None and lane.confidential:
        return bool(person) and (person.slack_user_id in lane.approvers or task.owner == person.name)
    return bool(person) and (person.is_lead or task.owner is None or task.owner == person.name)


UNLINKED = ActionResult(False, "I don't know which team member you are yet, so I can't change anything. "
                               "Ask an admin to link your Slack account.")


NO_TASK = ActionResult(False, "That task no longer exists in Notion.")


def mark_done(rt: Runtime, slack_uid: str, task_id: str, prefer: str | None = None) -> ActionResult:
    lane, task = lane_of_task(rt, task_id, prefer)
    if lane is None or task is None:
        return NO_TASK
    person, _ = _who(lane, slack_uid)
    if not person:
        return UNLINKED
    if not can_act_on(person, task, lane):
        return ActionResult(False, f"“{task.title}” belongs to {task.owner}. Only they or a lead can mark it done.")
    lane.notion.update_page(task_id, {m.T_STATUS: {"status": {"name": m.STATUS_DONE}}})
    lane.db.append_event("task.marked_done", task_id, {"via": "slack"}, person.name)
    lane.db.set_followup_outcome(task_id, "done")
    return ActionResult(True, f"✅ “{task.title}” marked done by {person.name}.",
                        {"title": task.title, "lane": lane.name})


def confirm_on_track(rt: Runtime, slack_uid: str, task_id: str, prefer: str | None = None) -> ActionResult:
    lane, task = lane_of_task(rt, task_id, prefer)
    if lane is None or task is None:
        return NO_TASK
    person, _ = _who(lane, slack_uid)
    if not person:
        return UNLINKED
    if not can_act_on(person, task, lane):
        return ActionResult(False, f"“{task.title}” belongs to {task.owner}.")
    lane.db.append_event("task.confirmed_on_track", task_id, {"via": "slack"}, person.name)
    lane.db.set_followup_outcome(task_id, "on_track")
    return ActionResult(True, f"👍 {person.name} confirmed “{task.title}” is on track.", {"lane": lane.name})


def slip_precheck(rt: Runtime, slack_uid: str, task_id: str, prefer: str | None = None) -> ActionResult:
    """Can this person propose a new date for this task? (checked before the modal opens)"""
    lane, task = lane_of_task(rt, task_id, prefer)
    if lane is None or task is None:
        return NO_TASK
    person, _ = _who(lane, slack_uid)
    if not person:
        return UNLINKED
    if not can_act_on(person, task, lane):
        return ActionResult(False, f"“{task.title}” belongs to {task.owner}.")
    return ActionResult(True, "", {"title": task.title, "lane": lane.name})


def request_date_change(rt: Runtime, slack_uid: str, task_id: str, new_due: date, reason: str | None,
                        today: date, prefer: str | None = None) -> ActionResult:
    """Creates a REQUEST only. Notion is untouched until a lead approves."""
    lane, task = lane_of_task(rt, task_id, prefer)
    if lane is None or task is None:
        return NO_TASK
    person, people = _who(lane, slack_uid)
    tasks, goals = lane.db.load_graph_inputs()
    if not person:
        return UNLINKED
    if not can_act_on(person, task, lane):
        return ActionResult(False, f"“{task.title}” belongs to {task.owner}.")
    if new_due == task.due:
        return ActionResult(False, "That is already the due date.")
    if new_due < today:
        return ActionResult(False, "The new date is in the past.")
    local_id = str(int(time.time() * 1000))
    meeting_id = f"slip:{task_id}"
    payload = {"kind": "date_change", "local_id": local_id, "task_id": task_id, "title": task.title,
               "old_due": str(task.due) if task.due else None, "new_due": str(new_due), "reason": reason,
               "requested_by": person.name}
    lane.db.save_proposals(meeting_id, [payload])
    lane.db.append_event("date_change.requested", task_id, {"new_due": str(new_due)}, person.name)
    preview = services.preview_date_change(tasks, goals, task_id, new_due, today)
    return ActionResult(True, f"Request sent for approval: “{task.title}” → {new_due}.",
                        {"meeting_id": meeting_id, "local_id": local_id, "payload": payload,
                         "preview": preview, "lane": lane.name})


def decide_date_change(rt: Runtime, slack_uid: str, meeting_id: str, local_id: str, approve: bool,
                       prefer: str | None = None) -> ActionResult:
    lane = lane_of_meeting(rt, meeting_id, prefer)
    if lane is None:
        return ActionResult(False, "I can't find that request.")
    person, people = _who(lane, slack_uid)
    if not person:
        return UNLINKED
    if not is_approver(person, people, lane):
        return ActionResult(False, "Only a lead can approve or reject date changes." if not lane.confidential
                            else "Only a founder can approve changes to founder work.")
    row = lane.db.get_proposal(meeting_id, local_id)
    if row is None or row["payload"].get("kind") != "date_change":
        return ActionResult(False, "I can't find that request.")
    payload = row["payload"]
    if not lane.db.decide_proposal(meeting_id, local_id, "Approved" if approve else "Rejected", person.name):
        return ActionResult(False, f"Already {row['status'].lower()}.", {"status": row["status"]})
    if approve:
        try:
            lane.notion.update_page(payload["task_id"], {m.T_DUE: {"date": {"start": payload["new_due"]}}})
        except Exception:
            lane.db._exec("UPDATE proposals SET status='Proposed', decided_at=NULL, decided_by=NULL "
                          "WHERE meeting_id=%s AND local_id=%s", (meeting_id, local_id))  # let them retry
            raise
        lane.db.append_event("task.due_changed", payload["task_id"],
                             {"old": payload.get("old_due"), "new": payload["new_due"], "requested_by": payload["requested_by"]},
                             person.name)
    return ActionResult(True, ("✅ Approved" if approve else "✖ Rejected") + f" by {person.name}.",
                        {"status": "Approved" if approve else "Rejected", "decided_by": person.name,
                         "task_id": payload["task_id"], "lane": lane.name})


def decide_meeting_proposals(rt: Runtime, cfg: Settings, slack_uid: str, meeting_id: str,
                             local_ids: list[str] | None, approve: bool,
                             prefer: str | None = None) -> ActionResult:
    """Approve (create Notion tasks) or reject proposals from a meeting. local_ids=None means all still pending.

    The lane decides three things at once: which database holds the proposals, who is allowed to
    decide them, and which Notion key creates the pages. A founder proposal can therefore only ever
    become a page in the founder Tasks database, approved by a founder.
    """
    lane = lane_of_meeting(rt, meeting_id, prefer)
    if lane is None:
        return ActionResult(False, "Nothing left to decide there.")
    person, people = _who(lane, slack_uid)
    if not person:
        return UNLINKED
    # NOTE: the team lane deliberately keeps its existing behaviour, where any linked person may
    # approve meeting proposals. That looks like an oversight -- the module docstring and
    # core/digest.py both say approval is a lead's job, and is_approver exists -- but tightening it
    # would take approval away from people who have it today, which is a product decision, not a
    # refactor. Confidential lanes have no such history, so they are gated from the start.
    if lane.confidential and not is_approver(person, people, lane):
        return ActionResult(False, "Only a founder can approve founder work.")
    rows = [r for r in lane.db.get_proposals(meeting_id) if r["status"] == "Proposed"
            and (local_ids is None or r["local_id"] in local_ids)]
    if not rows:
        return ActionResult(False, "Nothing left to decide there.")
    if not approve:
        n = sum(lane.db.decide_proposal(meeting_id, r["local_id"], "Rejected", person.name) for r in rows)
        return ActionResult(True, f"✖ Rejected {n} proposal(s).", {"decided": n, "lane": lane.name})

    claimed = [r for r in rows if lane.db.decide_proposal(meeting_id, r["local_id"], "Approved", person.name)]
    created: dict[str, str] = {}
    try:
        for r in claimed:
            p = r["payload"]
            props: dict[str, Any] = {
                m.T_TITLE: {"title": [{"text": {"content": p["title"][:200]}}]},
                m.T_STATUS: {"status": {"name": m.STATUS_TODO}},
                m.T_DESCRIPTION: {"rich_text": [{"text": {"content": (
                    f"Proposed by Ops Brain from a meeting, approved by {person.name}.\n"
                    f"Owner discussed: {p.get('owner') or p.get('owner_spoken') or 'unassigned'}\n"
                    f"Evidence: “{p.get('evidence_quote', '')}”")[:1900]}}]},
            }
            if p.get("due"):
                props[m.T_DUE] = {"date": {"start": p["due"]}}
            if p.get("goal_id"):
                props[m.T_GOAL] = {"relation": [{"id": p["goal_id"]}]}
            owner_person = next((x for x in people if x.name == p.get("owner")), None)
            if owner_person and UUID.match(owner_person.id):  # only real Notion user ids can be assigned
                props[m.T_ASSIGNEE] = {"people": [{"id": owner_person.id}]}
            elif p.get("owner") or p.get("owner_spoken"):      # otherwise keep the name, so the task still has an owner
                props[m.T_OWNER_TEXT] = {"rich_text": [{"text": {"content": (p.get("owner") or p["owner_spoken"])[:200]}}]}
            created[p["local_id"]] = cfg_create(lane, cfg, m.writable(props))["id"]
        for r in claimed:  # dependencies need the new page ids, so they are linked in a second pass
            deps = [created[d] for d in r["payload"].get("depends_on", []) if d in created]
            if deps and m.T_DEPENDS:
                lane.notion.update_page(created[r["local_id"]], {m.T_DEPENDS: {"relation": [{"id": d} for d in deps]}})
    except Exception:
        for r in claimed:  # nothing is half-approved: reopen the ones we did not manage to create
            if r["local_id"] not in created:
                lane.db._exec("UPDATE proposals SET status='Proposed', decided_at=NULL, decided_by=NULL "
                              "WHERE meeting_id=%s AND local_id=%s", (meeting_id, r["local_id"]))
        raise
    lane.db.append_events([("task.created_from_proposal", pid, {"meeting": meeting_id}, person.name)
                           for pid in created.values()])
    return ActionResult(True, f"✅ Created {len(created)} task(s) in Notion.",
                        {"created": created, "lane": lane.name})


def cfg_create(lane: Lane, cfg: Settings, props: dict) -> dict:
    """The single place a proposal becomes a Notion page. The data source is the lane's, so a
    founder proposal cannot land in the shared Tasks database even by mistake."""
    return lane.notion.create_page(lane.tasks_ds or cfg.notion_tasks_ds, props)


# ----- read-only commands -------------------------------------------------------------------
# /ops reads the team lane only. Founder work reaches founders through their own digest, which is
# built from the founder database; widening /ops would mean deciding per-invoker what to include,
# and a read-only convenience is not worth that risk surface.
def my_plan(rt: Runtime, slack_uid: str, today: date, limit: int = 7) -> str:
    from core.graph.engine import TaskGraph
    from core.priority.engine import prioritise
    lane = rt.active_lanes()[TEAM]
    person, _ = _who(lane, slack_uid)
    tasks, goals, previous = lane.db.load_daily_state(today)
    g = TaskGraph(tasks, goals)
    items = prioritise(g, g.analyze(today), today, previous=previous)
    mine = [i for i in items if person and i.owner == person.name] or items
    scope = f"for {person.name}" if person and any(i.owner == person.name for i in items) else "for the team (no tasks assigned to you)"
    if not mine:
        return "No open tasks. 🎉"
    lines = [f"*Top priorities {scope}*"]
    for i in mine[:limit]:
        t = g.tasks[i.task_id]
        lines.append(f"{i.rank}. *{i.band}* {t.title} — {i.why.split(': ', 1)[1]}")
    return "\n".join(lines)


def why_task(rt: Runtime, query: str, today: date) -> str:
    from core.graph.engine import TaskGraph
    from core.priority.engine import prioritise
    tasks, goals, previous = rt.active_lanes()[TEAM].db.load_daily_state(today)
    g = TaskGraph(tasks, goals)
    hits = [t for t in tasks if query.casefold() in t.title.casefold()]
    if not hits:
        return f"No task matches “{query}”."
    if len(hits) > 1:
        return "Several tasks match, be more specific:\n" + "\n".join(f"• {t.title}" for t in hits[:8])
    t, a = hits[0], g.analyze(today)[hits[0].id]
    item = next((i for i in prioritise(g, g.analyze(today), today, previous=previous) if i.task_id == t.id), None)
    out = [f"*{t.title}*", item.why if item else "Done."]
    out.append(f"Risk: {a.risk.value.replace('_', ' ')}" + (f" · slack {a.slack_days} day(s)" if a.slack_days is not None else "")
               + (f" · projected finish {a.projected_finish}" if a.projected_finish else ""))
    if a.reasons:
        out.append("Because: " + "; ".join(a.reasons))
    return "\n".join(out)

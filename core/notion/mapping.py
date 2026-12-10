"""Notion page JSON <-> domain objects. Pure functions; every oddity becomes a warning, never a crash."""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any

import yaml

from core.graph.engine import GoalHealth, Risk, TaskState
from core.models import Goal, Status, Task
from core.priority.engine import PriorityItem
from core.settings import ROOT

# Property names. Notion is the source of truth for what a column is called, so these are loaded
# rather than hardcoded -- "Task name", "Due date", "Goal" is one workspace's vocabulary, and a
# workspace using any other got a 400 on every write and silently empty dicts on every read.
#
# DEFAULT_PROPERTIES is the reference schema: the names this project was written against, and what
# the demo and the test fixtures build. config/notion_properties.yaml overrides it per workspace,
# key by key, so a partial file only has to name what differs.
#
# A value of None means the column does not exist in that workspace. _prop() already returns {}
# for it and writable() drops it before a write, so an absent column costs that one field and
# nothing else.
DEFAULT_PROPERTIES: dict[str, Any] = {
    "tasks": {
        "title": "Task name", "status": "Status", "status_todo": "Not started", "status_done": "Done",
        "status_map": {"Not started": "todo", "In progress": "doing", "Blocked": "blocked", "Done": "done"},
        # Statuses that mean "this is not part of the plan". A task in one of these is skipped
        # entirely rather than mapped: it never becomes a Task, so it is never ranked, chased,
        # alerted on, counted toward a goal, or written back to.
        #
        # Deliberately NOT entries in status_map. That maps onto the four-value Status enum, which
        # core/graph/engine.py and core/priority/engine.py branch on throughout; a fifth state
        # would touch every one of them. Skipping at read time touches map_task alone.
        "ignored_statuses": [],
        "due": "Due date", "assignee": "Assignee", "owner_text": "Owner (name)",
        # A task is created in status_draft and waits there for a person. Leaving it approves it;
        # moving it to status_rejected discards it. Both are listed in ignored_statuses.
        "status_draft": None, "status_rejected": None,
        "meeting": None,            # relation back to the meeting a task came out of
        "goal": "Goal", "depends_on": "Depends on", "estimate_days": "Estimate (days)",
        "description": "Description",
        # The frozen agreed plan. None by default: a workspace without it simply has no baseline,
        # and "later than we agreed" is then a question nobody can answer rather than one answered
        # wrongly from a due date somebody has since moved.
        "baseline": None,
        "out_priority": "Ops priority", "out_reason": "Rank reason",
        "out_risk": "Risk", "out_finish": "Projected finish",
    },
    "projects": {
        "title": "Name", "weight": "Weight", "target_date": "Target date",
        "out_health": "Health", "out_reason": "Health reason",
    },
    "meetings": {"title": "Meeting name", "date": "Date",
                 # Optional context on the meeting row. All None by default: a workspace without
                 # them loses that one field and nothing else.
                 "type": None, "owner": None, "attendees": None},
}


def writable(props: dict) -> dict:
    """Drop anything keyed by a property this workspace does not have.

    Writing to a name Notion does not know is a 400 that fails the whole page, so one missing
    optional column would cost the entire task rather than just that field.
    """
    return {k: v for k, v in props.items() if k}


def load_properties(props: dict[str, Any] | None = None) -> None:
    """Rebind the property names, merging `props` over DEFAULT_PROPERTIES.

    Every caller reads these as attributes (`m.T_TITLE`) rather than importing the values, so
    rebinding here reaches all of them. That is what lets the test suite pin a known schema
    instead of inheriting whichever workspace this checkout happens to point at -- those tests are
    about mapping logic, not about what one Notion database calls its columns.
    """
    global T_TITLE, T_DUE, T_STATUS, T_ASSIGNEE, T_GOAL, T_DEPENDS, T_ESTIMATE  # noqa: PLW0603
    global T_OWNER_TEXT, T_DESCRIPTION, T_BASELINE, T_OUT_PRIORITY, T_OUT_REASON  # noqa: PLW0603
    global T_OUT_RISK, T_OUT_FINISH, STATUS_TODO, STATUS_DONE, STATUS_MAP  # noqa: PLW0603
    global T_MEETING, STATUS_DRAFT, STATUS_REJECTED, IGNORED_STATUSES  # noqa: PLW0603
    global P_TITLE, P_WEIGHT, P_TARGET, P_OUT_HEALTH, P_OUT_REASON, M_TITLE, M_DATE  # noqa: PLW0603
    global M_TYPE, M_OWNER, M_ATTENDEES  # noqa: PLW0603

    merged = {k: {**v, **((props or {}).get(k) or {})} for k, v in DEFAULT_PROPERTIES.items()}
    t, pr, mt = merged["tasks"], merged["projects"], merged["meetings"]

    T_TITLE, T_DUE, T_STATUS, T_ASSIGNEE = t["title"], t["due"], t["status"], t["assignee"]
    T_GOAL, T_DEPENDS, T_ESTIMATE = t["goal"], t["depends_on"], t["estimate_days"]
    T_OWNER_TEXT, T_DESCRIPTION = t["owner_text"], t["description"]
    T_BASELINE = t["baseline"]
    T_OUT_PRIORITY, T_OUT_REASON = t["out_priority"], t["out_reason"]
    T_OUT_RISK, T_OUT_FINISH = t["out_risk"], t["out_finish"]
    STATUS_TODO, STATUS_DONE = t["status_todo"], t["status_done"]
    # Keys lowercased so the lookup survives capitalisation drift in the Notion UI.
    STATUS_MAP = {k.strip().lower(): Status(v) for k, v in (t.get("status_map") or {}).items()}
    T_MEETING = t.get("meeting")
    STATUS_DRAFT, STATUS_REJECTED = t.get("status_draft"), t.get("status_rejected")
    IGNORED_STATUSES = {str(x).strip().lower() for x in (t.get("ignored_statuses") or [])}
    P_TITLE, P_WEIGHT, P_TARGET = pr["title"], pr["weight"], pr["target_date"]
    P_OUT_HEALTH, P_OUT_REASON = pr["out_health"], pr["out_reason"]
    # M_DATE is load-bearing in a way the others are not: sync.pending_meeting_notes filters on
    # `Date on_or_after`, so a meeting page written without it is invisible to the pipeline for
    # good -- the transcript lands and nothing ever reads it.
    M_TITLE, M_DATE = mt["title"], mt["date"]
    M_TYPE, M_OWNER, M_ATTENDEES = mt.get("type"), mt.get("owner"), mt.get("attendees")


def _configured() -> dict[str, Any]:
    path = ROOT / "config" / "notion_properties.yaml"
    return yaml.safe_load(path.read_text()) if path.exists() else {}


load_properties(_configured())
RISK_LABEL = {Risk.OK: "On track", Risk.AT_RISK: "At risk", Risk.OFF_TRACK: "Off track", Risk.UNKNOWN: "Unknown"}
HEALTH_LABEL = {"on_track": "On track", "at_risk": "At risk", "off_track": "Off track"}
# Notion rounds last_edited_time to the minute, so allow a margin when recognising our own write-backs.
OWN_WRITE_MARGIN = timedelta(seconds=90)


def _plain(rich: list[dict] | None) -> str:
    return "".join(x.get("plain_text", "") for x in rich or [])


def _prop(page: dict, name: str) -> dict:
    return (page.get("properties") or {}).get(name) or {}


def _date(page: dict, name: str) -> date | None:
    d = _prop(page, name).get("date")
    return date.fromisoformat(d["start"][:10]) if d and d.get("start") else None


def _relation_ids(page: dict, name: str) -> list[str]:
    return [r["id"] for r in _prop(page, name).get("relation", [])]


def parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def map_goal(page: dict, warnings: list[str]) -> Goal | None:
    if page.get("in_trash") or page.get("archived"):
        return None
    name = _plain(_prop(page, P_TITLE).get("title")) or "(untitled project)"
    w = _prop(page, P_WEIGHT).get("number")
    if w is None:
        weight = 3
    elif float(w).is_integer() and 1 <= w <= 5:
        weight = int(w)
    else:
        warnings.append(f"Project '{name}': Weight must be a whole number 1 to 5 (got {w}); using 3")
        weight = 3
    return Goal(page["id"], name, weight, _date(page, P_TARGET))


def is_ignored(page: dict) -> bool:
    """Is this task page in a status that means 'not part of the plan'? (draft, rejected)

    Shared with sync_notion, which needs the same answer when deciding which ids a dependency may
    point at -- if the two disagreed, an approved task could keep an edge to a draft.
    """
    name = ((_prop(page, T_STATUS).get("status") or {}).get("name") or "").strip().lower()
    return name in IGNORED_STATUSES


def map_task(page: dict, goal_ids: set[str], task_ids: set[str], warnings: list[str], *,
             prev_last_update: date | None = None, our_write_at: datetime | None = None) -> Task | None:
    if page.get("in_trash") or page.get("archived"):
        return None
    title = _plain(_prop(page, T_TITLE).get("title")) or "(untitled task)"
    status_name = ((_prop(page, T_STATUS).get("status") or {}).get("name") or "").strip()
    # A draft or a rejected task is not part of the plan. Dropping it here, beside in_trash and
    # archived, is what keeps it out of the graph, the ranking, the digest and the write-back --
    # one skip instead of a special case in each of them. Silent on purpose: a board full of
    # drafts is the normal state, not a data problem worth warning about every poll.
    if status_name.lower() in IGNORED_STATUSES:
        return None            # see is_ignored(); sync_notion applies the same test to live ids
    status = STATUS_MAP.get(status_name.lower())
    if status is None:
        warnings.append(f"Task '{title}': unknown status '{status_name}'; treated as Not started")
        status = Status.TODO
    people = _prop(page, T_ASSIGNEE).get("people", [])
    if len(people) > 1:
        warnings.append(f"Task '{title}': {len(people)} assignees; using the first")
    if people:
        owner = people[0].get("name") or people[0]["id"]
    else:
        owner = _plain(_prop(page, T_OWNER_TEXT).get("rich_text")).strip() or None

    est = _prop(page, T_ESTIMATE).get("number")
    if est is None:
        estimate = 1
    elif est < 0:
        warnings.append(f"Task '{title}': negative estimate ignored")
        estimate = 1
    else:
        estimate = math.ceil(est)

    goals = _relation_ids(page, T_GOAL)
    if len(goals) > 1:
        warnings.append(f"Task '{title}': linked to {len(goals)} goals; using the first")
    goal_id = goals[0] if goals and goals[0] in goal_ids else None
    if goals and goal_id is None:
        warnings.append(f"Task '{title}': its goal is not an active project; goal link ignored")
    deps = tuple(sorted(d for d in _relation_ids(page, T_DEPENDS) if d in task_ids and d != page["id"]))

    edited = parse_ts(page["last_edited_time"])
    if our_write_at is not None and edited <= our_write_at + OWN_WRITE_MARGIN and prev_last_update is not None:
        last_update = prev_last_update      # that edit was our own write-back, not a person's update
    else:
        last_update = edited.date()
    return Task(page["id"], title, owner, _date(page, T_DUE), estimate, status, goal_id, deps, last_update)


# ----- write-back payloads ------------------------------------------------------------------
def _rich(s: str) -> dict:
    return {"rich_text": [{"text": {"content": s[:1900]}}]} if s else {"rich_text": []}


def task_outputs(item: PriorityItem | None, state: TaskState) -> dict[str, Any]:
    if state.risk == Risk.DONE or item is None:
        return writable({T_OUT_PRIORITY: {"select": None}, T_OUT_REASON: _rich(""),
                         T_OUT_RISK: {"select": None}, T_OUT_FINISH: {"date": None}})
    reason = item.why + (f" | {'; '.join(state.reasons)}" if state.reasons else "")
    return writable({T_OUT_PRIORITY: {"select": {"name": item.band}}, T_OUT_REASON: _rich(reason),
                     T_OUT_RISK: {"select": {"name": RISK_LABEL[state.risk]}},
                     T_OUT_FINISH: {"date": {"start": state.projected_finish.isoformat()} if state.projected_finish else None}})


def goal_outputs(h: GoalHealth) -> dict[str, Any]:
    label = HEALTH_LABEL.get(h.status)  # no_tasks: leave Health empty rather than claim it is healthy
    return writable({P_OUT_HEALTH: {"select": {"name": label}} if label else {"select": None},
                     P_OUT_REASON: _rich(h.reason)})


def payload_hash(props: dict[str, Any]) -> str:
    return hashlib.sha1(json.dumps(props, sort_keys=True, default=str).encode()).hexdigest()[:16]


def utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

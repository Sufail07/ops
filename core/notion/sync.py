"""Notion <-> Ops Brain sync. Pull Projects (goals) and Tasks, detect what changed, alert on slips,
write computed outputs (priority, risk, projected finish, goal health) back to Notion.

Never edits anything a person owns (dates, owner, status, their own Priority). Only the Ops output columns.
"""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

from core import services
from core.db import Database
from core.extractor.extract import RawExtraction, build_messages, to_proposals
from core.graph.engine import CycleError, TaskGraph
from core.lane import Lane
from core.models import Goal, Task
from core.notion import mapping as m
from core.notion import tasks as T
from core.meetings import ingest
from core.notion.client import NotionClient
from core.priority.engine import prioritise


@dataclass
class SyncResult:
    tasks_seen: int = 0
    goals_seen: int = 0
    tasks_changed: int = 0
    tasks_removed: int = 0
    baseline: bool = False
    alerts: int = 0
    writebacks: int = 0
    decided_in_notion: int = 0    # proposals a person approved or rejected on the board
    warnings: list[str] = field(default_factory=list)


log = logging.getLogger("ops.sync")


def sync_notion(lane: Lane, today: date, *, writeback: bool = True) -> SyncResult:
    """Pull one lane's Notion databases into that lane's cache. Lanes never see each other's rows:
    the data sources and the Database both come from the lane (core/lane.py)."""
    db, notifier, notion = lane.db, lane.notifier, lane.notion
    res = SyncResult()
    goal_pages = notion.query_all(lane.projects_ds)
    task_pages = notion.query_all(lane.tasks_ds)

    goals = [g for p in goal_pages if (g := m.map_goal(p, res.warnings))]
    goal_ids = {g.id for g in goals}
    # The set map_task checks dependencies against. Drafts and rejected tasks are excluded for the
    # same reason trashed ones are: they are not in the plan. Approve a task whose blocker is still
    # a draft and, without this, the graph gets an edge to a node that was never built.
    live_task_ids = {p["id"] for p in task_pages
                     if not (p.get("in_trash") or p.get("archived")) and not m.is_ignored(p)}

    # One round trip for everything we need to know about the cache.
    cached_tasks, cached_goals, writes, previous, people, recent = db.load_sync_state(today)
    prev = {t.id: t for t in cached_tasks}
    tasks: list[Task] = []
    for p in task_pages:
        prior, w = prev.get(p["id"]), writes.get(p["id"])
        t = m.map_task(p, goal_ids, live_task_ids, res.warnings,
                       prev_last_update=prior.last_update if prior else None,
                       our_write_at=m.utc(w[1]) if w else None)
        if t:
            tasks.append(t)
    res.tasks_seen, res.goals_seen = len(tasks), len(goals)

    seen = {t.id for t in tasks}
    removed_tasks = [i for i in prev if i not in seen]
    removed_goals = [g.id for g in cached_goals if g.id not in goal_ids]
    db.delete_tasks(removed_tasks)
    db.delete_goals(removed_goals)
    res.tasks_removed = len(removed_tasks)

    cached_goal_map = {g.id: g for g in cached_goals}
    changed_goals = [g for g in goals if cached_goal_map.get(g.id) != g]
    changed_tasks = [t for t in tasks if prev.get(t.id) != t]
    res.tasks_changed = len(changed_tasks)

    res.baseline = not cached_tasks and not cached_goals
    if changed_tasks or changed_goals:
        keep_t = [t for t in cached_tasks if t.id in seen]
        keep_g = [g for g in cached_goals if g.id in goal_ids]
        res.alerts = len(services.apply_snapshot(db, notifier, changed_tasks, changed_goals, today,
                                                 quiet=res.baseline, state=(keep_t, keep_g, recent)))
    _reconcile_proposals(db, task_pages, res)
    _sync_people(db, notion, tasks, people, res)
    for w_ in res.warnings:
        log.warning(w_)  # warnings describe Notion data to fix; logged, not stored as events (they repeat every poll)

    if writeback:
        res.writebacks = _write_back(db, notion, tasks, goals, writes, previous, today, res, task_pages)
    return res


def _reconcile_proposals(db: Database, task_pages: list[dict], res: SyncResult) -> None:
    """Record decisions a person made in Notion rather than in Slack.

    The Notion page is the truth: somebody moved a task out of Draft, and that IS the approval.
    This only writes it down, so the proposal row stops saying Proposed and the audit trail
    matches what happened. Nothing here changes a task.

    `decided_by` is the honest limit of the new flow. A Slack click identified who pressed it; a
    status change is just an edit, and Notion does not tell us whose it was without another call
    per page. Recording "notion" is truthful about what we know.
    """
    if not m.STATUS_DRAFT:
        return
    ids = [p["id"] for p in task_pages if not m.is_ignored(p)]
    rejected_ids = [p["id"] for p in task_pages
                    if m.STATUS_REJECTED
                    and ((m._prop(p, m.T_STATUS).get("status") or {}).get("name") or "").strip().lower()
                    == m.STATUS_REJECTED.strip().lower()]
    waiting = db.proposals_by_page(ids + rejected_ids)
    if not waiting:
        return
    rejected = set(rejected_ids)
    done = 0
    for page_id, row in waiting.items():
        status = "Rejected" if page_id in rejected else "Approved"
        if db.decide_proposal(row["meeting_id"], row["local_id"], status, "notion"):
            done += 1
    res.decided_in_notion = done     # not a warning: this is the flow working, not a data problem


def reconcile_page(lane: Lane, page_id: str) -> str:
    """One Notion page changed. Record a decision if that is what the change was.

    This is the webhook's whole reason to exist. The half-hourly sweep already notices somebody
    moving a task out of Draft -- this only makes it seconds instead, by looking at the one page
    that changed rather than the whole board.

    Deliberately narrow. It decides proposals and nothing else: it does not sync, re-rank, or
    alert, because a webhook fires on every property change anybody makes and most of them mean
    nothing to us. The sweep remains what keeps the cache true.
    """
    if not m.STATUS_DRAFT:
        return "drafts are not configured; nothing to reconcile"
    waiting = lane.db.proposals_by_page([page_id])
    if not waiting:
        return "not a proposal awaiting a decision"

    page = lane.notion._request("GET", f"/pages/{page_id}")
    if page.get("in_trash") or page.get("archived"):
        status = "Rejected"          # binned counts as discarded, not as finished
    elif m.is_ignored(page):
        name = ((m._prop(page, m.T_STATUS).get("status") or {}).get("name") or "").strip()
        if m.STATUS_REJECTED and name.casefold() == m.STATUS_REJECTED.casefold():
            status = "Rejected"
        else:
            return "still a draft"   # the common case: somebody edited a draft without deciding it
    else:
        status = "Approved"

    row = waiting[page_id]
    # No guard against a repeat delivery is needed: proposals_by_page returns only the undecided,
    # so a retry finds nothing above and never reaches here. decide_proposal is itself a
    # once-only move, which is the second line of defence.
    lane.db.decide_proposal(row["meeting_id"], row["local_id"], status, "notion")
    return f"{row['local_id']} {status.lower()}"


def _sync_people(db: Database, notion: NotionClient, tasks: list[Task], known: list, res: SyncResult) -> None:
    try:
        users = [u for u in notion.list_users() if u.get("type") == "person"]
        found = [{"id": u["id"], "name": u.get("name") or u["id"], "email": (u.get("person") or {}).get("email")}
                 for u in users]
    except Exception as e:  # noqa: BLE001  (users API may be unavailable to the token)
        res.warnings.append(f"Could not list Notion users ({type(e).__name__}); people derived from assignees only")
        found = [{"id": n, "name": n, "email": None} for n in sorted({t.owner for t in tasks if t.owner})]
    have = {(p.id, p.name, p.email) for p in known}
    new = [f for f in found if (f["id"], f["name"], f["email"]) not in have
           and not any(k.name == f["name"] for k in known if k.id != f["id"])]
    if new:
        db.ensure_people(new)


def _baseline_writes(task_pages: list[dict]) -> dict[str, dict[str, Any]]:
    """Freeze the agreed plan: each task's due date as first seen, written once and never again.

    Without it, "three days later than planned" can only be measured against the due date -- which
    is the very thing that moved, so every slip measures zero. The baseline is what makes a
    timeline able to show two bars: what was agreed, and where it lands now.

    Re-baselining is deliberately a person's act: clear the column in Notion and the next sync
    freezes the current date. Nothing here ever overwrites a baseline that exists, because a plan
    that silently re-agrees itself is not a plan.
    """
    if not m.T_BASELINE:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for page in task_pages:
        if page.get("in_trash") or page.get("archived") or m._prop(page, m.T_BASELINE).get("date"):
            continue
        due = m._date(page, m.T_DUE)
        if due:
            out[page["id"]] = {m.T_BASELINE: {"date": {"start": due.isoformat()}}}
    return out


def _write_back(db: Database, notion: NotionClient, tasks: list[Task], goals: list, writes: dict,
                previous: dict, today: date, res: SyncResult,
                task_pages: list[dict] | None = None) -> int:
    try:
        graph = TaskGraph(tasks, goals)
    except CycleError as e:
        res.warnings.append(f"Dependency cycle: {e}; outputs not written")
        return 0
    analysis = graph.analyze(today)
    items = {i.task_id: i for i in prioritise(graph, analysis, today, previous=previous)}
    desired: dict[str, dict[str, Any]] = {t.id: m.task_outputs(items.get(t.id), analysis[t.id]) for t in tasks}
    desired |= {g.id: m.goal_outputs(graph.goal_health(g.id, analysis)) for g in goals}
    for page_id, props in _baseline_writes(task_pages or []).items():
        desired[page_id] = {**desired.get(page_id, {}), **props}

    done: list[tuple[str, str, datetime]] = []
    for page_id, props in desired.items():
        h = m.payload_hash(props)
        if page_id in writes and writes[page_id][0] == h:
            continue  # unchanged since our last write
        try:
            out = notion.update_page(page_id, props)
        except Exception as e:  # noqa: BLE001
            res.warnings.append(f"Write-back failed for {page_id}: {e}")
            continue
        edited = out.get("last_edited_time")
        done.append((page_id, h, m.parse_ts(edited) if edited else datetime.now(timezone.utc)))
    db.record_notion_writes(done)  # one round trip for all pages
    return len(done)


def pending_meeting_notes(lane: Lane, today: date, lookback_days: int = 14) -> list[dict[str, Any]]:
    """Recent meeting notes that have not been extracted yet, with everything needed to read them.

    Split out of extract_new_meetings so the reading step can happen in another process: a Claude
    routine runs this, reads each note itself, and hands the result back to save_extraction. The
    LiteLLM path below calls the same two halves, so the two cannot drift.

    Confidential lanes read their own Meeting Notes database with their own key.
    """
    db, notion = lane.db, lane.notion
    since = (today - timedelta(days=lookback_days)).isoformat()
    pages = notion.query_all(lane.meetings_ds, {"property": m.M_DATE, "date": {"on_or_after": since}})
    goals, people_rows, extracted = db.load_extraction_state()
    people = {p.name: list(p.aliases) for p in people_rows}
    out: list[dict[str, Any]] = []
    for page in pages:
        pid = page["id"]
        if page.get("in_trash") or page.get("archived") or pid in extracted:
            continue
        text = notion.page_text(pid)
        if len(text.strip()) < 40:
            continue  # empty or still being written; try again on the next poll
        out.append({"lane": lane.name, "meeting_id": pid,
                    "title": m._plain(m._prop(page, m.M_TITLE).get("title")) or "meeting",
                    "meeting_date": (m._date(page, m.M_DATE) or m.parse_ts(page["created_time"]).date()),
                    "text": text, "goals": [{"id": g.id, "name": g.name} for g in goals], "people": people})
    return out


def save_extraction(lane: Lane, note: dict[str, Any], raw: RawExtraction, *, send_card: bool = True) -> int:
    """Validate an extraction against the deterministic rules and store it as PROPOSALS.

    `raw` may come from the gateway or from a routine's agent -- it is a pydantic model either way,
    and to_proposals applies the same checks to both: owner resolved through the alias map, dates
    sanity-checked against the meeting date, unknown goals and unresolvable dependencies dropped,
    cycles broken, low confidence flagged. Nothing here creates a Notion task.
    """
    db = lane.db
    goals = [Goal(g["id"], g["name"]) for g in note["goals"]]
    props = to_proposals(raw, note["meeting_date"], goals, note["people"])
    pid, title = note["meeting_id"], note["title"]
    db.record_extraction(pid, [{**asdict(p), "due": str(p.due) if p.due else None, "meeting_title": title}
                               for p in props])

    # Two shapes, chosen by whether this workspace has a Draft status.
    #
    #   With one: the tasks are written to Notion now, as drafts related back to the meeting, so
    #   they appear under its Action items tab and a person approves by moving the status there.
    #   Slack gets a notification, not a decision.
    #
    #   Without one: the old behaviour, where nothing reaches Notion until somebody presses a
    #   button. Kept because it is the stronger guarantee, and a workspace that has not added the
    #   status should not silently get the weaker one.
    # The summary belongs on the meeting page, not only in Slack: that page is where people look.
    # It can only be written now, because it did not exist when the page was created from the
    # transcript -- the extractor is what produces it.
    if getattr(raw, "summary", "") or getattr(raw, "decisions", None):
        try:
            ingest.add_summary(lane, pid, raw.summary, list(raw.decisions))
        except Exception as e:  # noqa: BLE001  a page without a summary is lesser, not broken
            log.warning("could not add the summary to %s (%s)", pid, e)

    if props and m.STATUS_DRAFT:
        try:
            pages = T.create_tasks(lane, lane.tasks_ds, db.get_proposals(pid),
                                   db.load_people(), status=m.STATUS_DRAFT,
                                   by="awaiting review", meeting_page_id=pid)
            db.set_proposal_pages(pid, pages)
        except Exception as e:  # noqa: BLE001  the proposals are saved; a person can still decide them
            log.exception("could not create draft tasks for %s (%s); proposals kept", pid, e)
        if send_card:
            try:
                lane.notifier.send_meeting_ready(pid, title, len(props))
                if getattr(lane.notifier, "delivers", True):
                    db.mark_card_sent(pid)      # else leave it for a run that can actually post
            except Exception as e:  # noqa: BLE001  the sweeper retries
                log.warning("meeting notice for %s not posted yet (%s)", pid, e)
    elif send_card and props:  # ask a person to approve; nothing is created until they do
        try:
            lane.notifier.send_proposals(pid, title, db.get_proposals(pid), {g["id"]: g["name"] for g in note["goals"]})
            db.mark_card_sent(pid)
        except Exception as e:  # noqa: BLE001  the proposals are saved; the sweeper posts the card later
            log.warning("approval card for %s not posted yet (%s); the sweeper will retry", pid, e)
    return len(props)


def extract_new_meetings(lane: Lane, gateway: Any, today: date, lookback_days: int = 14,
                         *, send_cards: bool = True) -> int:
    """The two halves above, joined by the model gateway. Used when no routine agent is reading --
    local runs, CI, and as the fallback if the routine is unavailable."""
    created = 0
    for note in pending_meeting_notes(lane, today, lookback_days):
        goals = [Goal(g["id"], g["name"]) for g in note["goals"]]
        raw = gateway.call_json("extract_tasks",
                                build_messages(note["text"], note["meeting_date"], goals, note["people"]),
                                RawExtraction, trigger="meeting")
        created += save_extraction(lane, note, raw, send_card=send_cards)
    return created

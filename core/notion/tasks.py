"""Proposals -> Notion task pages. The one place a proposal becomes a row on the board.

There used to be exactly one caller: approving in Slack. Now there are two -- extraction creates
the pages up front as drafts, and the CLI approval path promotes them -- and a second copy of this
logic would be free to drift from the first. The first time anybody noticed would be a founder
task in the shared database, or a dependency wired one way here and the other way there.

Two passes, and the order is not optional: a Blocked-by relation needs the page ids of tasks that
do not exist until the first pass has run.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Iterable

from core.lane import Lane
from core.models import Person
from core.notion import mapping as m

log = logging.getLogger("ops.notion.tasks")

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def task_props(payload: dict[str, Any], people: Iterable[Person], *, status: str,
               note: str, meeting_page_id: str | None = None) -> dict[str, Any]:
    """One proposal -> the properties of its Notion page. Pure; no network.

    writable() drops anything keyed by a column this workspace does not have, so a missing
    optional property costs that one field instead of 400ing the whole page.
    """
    props: dict[str, Any] = {
        m.T_TITLE: {"title": [{"text": {"content": payload["title"][:200]}}]},
        m.T_STATUS: {"status": {"name": status}},
        m.T_DESCRIPTION: {"rich_text": [{"text": {"content": note[:1900]}}]},
    }
    if payload.get("due"):
        props[m.T_DUE] = {"date": {"start": payload["due"]}}
    if payload.get("goal_id"):
        props[m.T_GOAL] = {"relation": [{"id": payload["goal_id"]}]}
    if meeting_page_id:
        # The relation that makes this task appear in that meeting page's Action items tab.
        props[m.T_MEETING] = {"relation": [{"id": meeting_page_id}]}

    owner = payload.get("owner")
    person = next((x for x in people if x.name == owner), None)
    if person and UUID.match(person.id):
        props[m.T_ASSIGNEE] = {"people": [{"id": person.id}]}
    elif owner or payload.get("owner_spoken"):
        # Not a Notion user. Keep the spoken name rather than losing who was meant to do it --
        # most of this team has no Notion account, so this is the common case, not the edge one.
        props[m.T_OWNER_TEXT] = {"rich_text": [{"text": {"content": (owner or payload["owner_spoken"])[:200]}}]}
    return m.writable(props)


def provenance(payload: dict[str, Any], *, by: str) -> str:
    return (f"Proposed by Ops Brain from a meeting, {by}.\n"
            f"Owner discussed: {payload.get('owner') or payload.get('owner_spoken') or 'unassigned'}\n"
            f"Evidence: “{payload.get('evidence_quote', '')}”")


def create_tasks(lane: Lane, tasks_ds: str, rows: list[dict[str, Any]], people: Iterable[Person], *,
                 status: str, by: str, meeting_page_id: str | None = None) -> dict[str, str]:
    """Create one page per row and wire the dependencies. Returns {local_id: page_id}.

    Raises after rolling nothing back: the caller owns the proposal rows and is the only one that
    knows what "undo" means for them. What it DOES guarantee is that the returned map is accurate
    -- every id in it is a page that exists -- so a caller can reopen exactly the ones missing
    from it.
    """
    created: dict[str, str] = {}
    people = list(people)
    for r in rows:
        p = r["payload"]
        props = task_props(p, people, status=status, note=provenance(p, by=by),
                           meeting_page_id=meeting_page_id)
        created[p["local_id"]] = lane.notion.create_page(tasks_ds, props)["id"]

    if m.T_DEPENDS:
        for r in rows:
            p = r["payload"]
            deps = [created[d] for d in (p.get("depends_on") or []) if d in created]
            if deps:
                lane.notion.update_page(created[p["local_id"]],
                                        {m.T_DEPENDS: {"relation": [{"id": d} for d in deps]}})
    log.info("created %d task page(s) in the %s lane as %r", len(created), lane.name, status)
    return created

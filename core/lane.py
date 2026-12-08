"""A lane: one Notion workspace, one Postgres database, one Slack audience.

Ops Brain runs the same engine over two populations. The `team` lane is the shared one. The
`founder` lane carries pay, hiring, performance and fundraising, and must not be able to reach the
shared one even if every filter in the codebase were deleted.

The separation is structural, not conditional. A lane is a different `Database` and a different
`NotionClient` — not a column, not a flag, not a WHERE clause:

    Notion     a second integration, shared only with the founder databases. A Notion key cannot
               read a page it was never given, and Notion has no row-level permissions, so separate
               databases are the only real boundary.
    Postgres   a second database with its own URL. Nothing in the team lane holds a connection to it.
    Slack      a notifier with no alerts channel, so an undeliverable founder message is dropped
               rather than broadcast, and approval authority comes from `approvers` rather than
               from is_lead.

Because the boundary lives in the wiring, core/db.py, core/graph, core/priority, core/digest.py and
core/alerts need no knowledge of lanes at all.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.db import Database
from core.notifier import Notifier
from core.notion.client import NotionClient

TEAM = "team"
FOUNDER = "founder"


@dataclass(frozen=True)
class Lane:
    name: str
    db: Database
    notion: NotionClient
    notifier: Notifier
    tasks_ds: str
    projects_ds: str
    meetings_ds: str
    # Slack ids allowed to approve and to act on this lane's tasks. Empty means "use the ordinary
    # is_lead rule" and is only ever correct for the team lane; core/runtime.py refuses to build a
    # confidential lane without approvers rather than build one that falls back to is_lead.
    approvers: frozenset[str] = field(default_factory=frozenset)

    @property
    def confidential(self) -> bool:
        """True when this lane's contents must never reach a shared channel or a non-approver."""
        return self.name != TEAM

    def __str__(self) -> str:        # keeps log lines and lock names readable
        return self.name


def team_lane(cfg: Any, db: Database, notion: NotionClient, notifier: Notifier) -> Lane:
    """The ordinary lane, built from Settings. One builder for production and tests."""
    return Lane(TEAM, db, notion, notifier, cfg.notion_tasks_ds, cfg.notion_projects_ds,
                cfg.notion_meetings_ds)

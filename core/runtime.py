"""Process-wide wiring (DB, notifier, Notion, model gateway). Tests replace it with set_runtime()."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any

from core.db import Database, PgRunLog
from core.lane import FOUNDER, TEAM, Lane
from core.notifier import ConsoleNotifier, Notifier
from core.settings import ROOT, Settings, get_settings

log = logging.getLogger("ops.runtime")


@dataclass
class Runtime:
    db: Database
    notifier: Notifier
    notion: Any | None = None       # NotionClient (None = Notion sync disabled)
    gateway: Any | None = None      # core.gateway.Gateway (None = meeting extraction disabled)
    slack: Any | None = None        # core.slack.notifier.SlackNotifier (None = Slack disabled)
    lanes: dict[str, Lane] = field(default_factory=dict)

    @property
    def team(self) -> Lane | None:
        return self.lanes.get(TEAM)

    @property
    def founder(self) -> Lane | None:
        return self.lanes.get(FOUNDER)

    def lane_for(self, name: str | None) -> Lane | None:
        return self.lanes.get(name or TEAM)

    def active_lanes(self) -> dict[str, Lane]:
        """Configured lanes, or a bare team lane wrapping the legacy db/notion/notifier fields.

        Tests and scripts build Runtime(db, notifier) directly and never populate `lanes`; this keeps
        every lane-aware code path working for them without a second branch at each call site. The
        synthetic lane has empty data-source ids, so callers that need one fall back to Settings.
        """
        if self.lanes:
            return self.lanes
        return {TEAM: Lane(TEAM, self.db, self.notion, self.notifier, "", "", "")}


_rt: Runtime | None = None


def _founder_lane(s: Settings, db: Database, bot_token: str | None) -> Lane | None:
    """The founder lane, or None. Built only when every piece is present.

    A half-configured confidential lane is worse than no lane: it would read founder pages and then
    have nowhere safe to put the result. Settings.founder_configured deliberately counts an empty
    founder_slack_ids as unconfigured, because a lane with no approvers would fall back to the
    is_lead rule, and that rule grants approval to every linked user when no lead exists.
    """
    if not s.founder_configured:
        if any((s.notion_founder_pat, s.founder_database_url, s.founder_slack_ids)):
            log.warning("founder lane is partly configured and was NOT built; founder meetings will "
                        "not be processed. Needs FOUNDER_DATABASE_URL, NOTION_FOUNDER_PAT, the three "
                        "NOTION_FOUNDER_*_DS ids and FOUNDER_SLACK_IDS.")
        return None

    from core.notion.client import NotionClient
    fdb = Database(s.founder_database_url)
    assert fdb is not db, "founder lane must not share the team database"
    notifier: Notifier = ConsoleNotifier()
    if bot_token:
        from core.slack.notifier import SlackNotifier
        # No alerts channel, ever: an undeliverable founder message is dropped, not broadcast.
        notifier = SlackNotifier(fdb, bot_token, None, never_broadcast=True,
                                 approver_dms=s.founder_slack_ids, lane=FOUNDER)
    return Lane(FOUNDER, fdb, NotionClient(s.notion_founder_pat), notifier,
                s.notion_founder_tasks_ds, s.notion_founder_projects_ds, s.notion_founder_meetings_ds,
                frozenset(s.founder_slack_ids))


def get_runtime() -> Runtime:
    global _rt
    if _rt is None:
        s = get_settings()
        db = Database(s.database_url)
        notion = gateway = None
        if s.notion_pat:
            from core.notion.client import NotionClient
            notion = NotionClient(s.notion_pat)
        if s.groq_api_key:
            os.environ.setdefault("GROQ_API_KEY", s.groq_api_key)  # LiteLLM reads provider keys from the environment
            from core.gateway import Gateway, Routing
            gateway = Gateway(Routing.load(ROOT / "config" / "routing.yaml"), run_log=PgRunLog(db))
        notifier: Notifier = ConsoleNotifier()
        slack = None
        if s.slack_oauth_token:
            from core.slack.notifier import SlackNotifier
            slack = notifier = SlackNotifier(db, s.slack_oauth_token, s.slack_alerts_channel)
        _rt = Runtime(db, notifier, notion, gateway, slack)
        if notion:
            _rt.lanes[TEAM] = Lane(TEAM, db, notion, notifier, s.notion_tasks_ds, s.notion_projects_ds,
                                   s.notion_meetings_ds)
            if (f := _founder_lane(s, db, s.slack_oauth_token)):
                _rt.lanes[FOUNDER] = f
                log.info("founder lane enabled (%d approver(s))", len(f.approvers))
    return _rt


def set_runtime(rt: Runtime | None) -> None:
    global _rt
    _rt = rt

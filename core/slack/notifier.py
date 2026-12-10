"""Deliver alerts over Slack: DM the person, or fall back to the alerts channel."""
from __future__ import annotations

import logging
import time
from typing import Any, Sequence

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from slack_sdk.http_retry.builtin_handlers import RateLimitErrorRetryHandler

from core.alerts.format import Alert
from core.db import Database
from core.lane import TEAM
from core.models import match_person
from core.slack import blocks as B

log = logging.getLogger("ops.slack")


class SlackNotifier:
    delivers = True

    def __init__(self, db: Database, bot_token: str, alerts_channel: str | None, client: Any | None = None,
                 people_ttl: float = 60.0, *, never_broadcast: bool = False,
                 approver_dms: Sequence[str] = (), lane: str = TEAM):
        self.db = db
        # The morning digest posts a DM per person in one loop, which is the first thing here to hit a
        # 429. The handler honours Retry-After; the outbox back-off is the backstop behind it.
        self.client = client or WebClient(token=bot_token,
                                          retry_handlers=[RateLimitErrorRetryHandler(max_retry_count=2)])
        self.channel = alerts_channel
        # Confidential lanes (core/lane.py) set these. never_broadcast makes an undeliverable message
        # a dropped message rather than one posted somewhere shared; approver_dms is where proposal
        # cards go instead of to a channel.
        self.never_broadcast = never_broadcast
        self.approver_dms = tuple(approver_dms)
        # Carried into every action_id so the edge doorbell knows which database a click belongs to.
        self.lane = lane
        self._ttl = people_ttl
        self._people: list = []
        self._people_at = 0.0

    def _people_list(self) -> list:
        if time.monotonic() - self._people_at > self._ttl:
            self._people, self._people_at = self.db.load_people(), time.monotonic()
        return self._people

    def _target(self, owner: str | None) -> str | None:
        """Slack user id (DM) for a named owner, else None (use the channel)."""
        p = match_person(owner, self._people_list())
        return p.slack_user_id if p else None

    def post(self, channel: str, text: str, blocks: list[dict]) -> dict:
        return self.client.chat_postMessage(channel=channel, text=text[:3000], blocks=blocks)

    def send(self, alert: Alert) -> None:
        dm = self._target(alert.owner)
        blocks = B.alert_blocks(alert, self.lane)
        text = alert.text
        if dm:
            try:
                self.post(dm, text, blocks)
                return
            except SlackApiError as e:
                if self.never_broadcast:
                    raise
                log.warning("DM to %s failed (%s); falling back to the alerts channel", alert.owner, e.response.get("error"))
        if self.never_broadcast:
            # Deliberately not an error: a confidential alert with nowhere private to go is dropped.
            # Posting it to a shared channel is the one outcome this lane exists to prevent, and
            # raising would only have the outbox retry it forever. It surfaces in the founders'
            # own digest instead.
            log.error("confidential alert for %s has no linked Slack account; dropped, not broadcast",
                      alert.owner)
            return
        if not self.channel:
            raise RuntimeError("Slack alerts channel not configured (SLACK_ALERTS_CHANNEL) and no DM possible")
        prefix = f"*For {B.esc(alert.owner)}* (no Slack account linked)\n" if alert.owner else ""
        self.post(self.channel, text, ([B.section(prefix)] if prefix else []) + blocks)

    def send_meeting_ready(self, meeting_id: str, title: str, n: int) -> None:
        """One line saying a meeting is ready to review, with a link to it.

        The decision itself has moved to Notion: the tasks are already on the board as drafts,
        related to this meeting, and a person approves by changing a status there. So Slack's job
        here is to tell people the page exists -- not to carry the decision.
        """
        url = f"https://www.notion.so/{meeting_id.replace('-', '')}"
        text = f"“{title}” — summary ready to review ({n} draft task(s))"
        card = [B.section(f"📝 *<{url}|{B.esc(title)}>* — summary ready to review\n"
                          f"_{n} draft task(s) are on the meeting page. Approve by moving a task "
                          f"out of *Draft*._")]
        if self.never_broadcast:
            if not self.approver_dms:
                raise RuntimeError("confidential lane has no approvers to notify about a meeting")
            for uid in self.approver_dms:
                self.post(uid, text, card)
            return
        if not self.channel:
            raise RuntimeError("Slack alerts channel not configured (SLACK_ALERTS_CHANNEL)")
        self.post(self.channel, text, card)

    def send_proposals(self, meeting_id: str, title: str, rows: list[dict], goal_names: dict[str, str]) -> None:
        """Approval card for tasks extracted from a meeting.

        Team lane: the alerts channel, because the whole team was in the meeting. Confidential lane:
        one DM per approver, because they were not.
        """
        text = f"{len(rows)} task(s) proposed from “{title}”"
        card = B.proposals_card(meeting_id, title, rows, goal_names, self.lane)
        if self.never_broadcast:
            if not self.approver_dms:
                raise RuntimeError("confidential lane has no approvers to send the proposal card to")
            for uid in self.approver_dms:
                self.post(uid, text, card)
            return
        if not self.channel:
            raise RuntimeError("Slack alerts channel not configured (SLACK_ALERTS_CHANNEL)")
        self.post(self.channel, text, card)

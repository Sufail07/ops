"""Run the Slack interactions the edge doorbell queued, then tell Slack what happened.

Slack gives a Request URL three seconds. A Cloudflare Worker (edge/slack-doorbell) meets that by
verifying the signature, writing the click to `slack_clicks`, and acking with "recording…". The real
work happens here, on the next run.

**The Worker records intent; it never grants it.** Every permission check runs in this file's call
into core/slack/actions.py -- can_act_on, is_approver, the confidential-lane rules -- against the
lane that actually holds the row. A forged, replayed or hand-written click can do nothing a genuine
one could not.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Any

import httpx

from core.runtime import Runtime
from core.settings import Settings
from core.slack import actions as A
from core.slack import blocks as B

log = logging.getLogger("ops.drain")


def _respond(click: dict[str, Any], text: str, blocks: list[dict] | None, bot_token: str | None) -> None:
    """Replace the "recording…" placeholder with the result.

    response_url is the simple path but expires after 30 minutes and 5 uses, so a drain delayed past
    that falls back to chat_update with the coordinates stored at queue time.
    """
    if click.get("response_url"):
        try:
            r = httpx.post(click["response_url"], json={"replace_original": True, "text": text,
                                                        **({"blocks": blocks} if blocks else {})}, timeout=15)
            if r.status_code < 400:
                return
            log.warning("response_url rejected (%s); falling back to chat_update", r.status_code)
        except httpx.HTTPError as e:
            log.warning("response_url failed (%s); falling back to chat_update", e)
    if not (bot_token and click.get("channel_id") and click.get("message_ts")):
        log.error("click %s has no way to report its result", click["id"])
        return
    from slack_sdk import WebClient
    WebClient(token=bot_token).chat_update(channel=click["channel_id"], ts=click["message_ts"],
                                           text=text, blocks=blocks or [B.section(text)])


PROPOSAL_VERBS = ("prop_approve", "prop_reject", "prop_all_approve", "prop_all_reject")


def _card_after(lane, meeting_id: str) -> list[dict] | None:
    """The approval card rebuilt around what is still undecided, or None if nothing is left.

    Every reply replaces the original message. Without this, deciding ONE proposal replaced the
    whole card with a single line of text and took every other proposal in that meeting off the
    screen with it. They stayed Proposed in the database, and because the card was already marked
    sent, no sweep would ever post them again -- so the only way to reach them was SQL.

    proposals_card already renders a decided row as its result instead of buttons, so handing it
    every row shows what just happened and leaves the rest actionable.
    """
    rows = lane.db.get_proposals(meeting_id)
    if not rows or not any(r["status"] == "Proposed" for r in rows):
        return None                      # all decided: the one-line result is the whole story
    goals = {g.id: g.name for g in lane.db.load_graph_inputs()[1]}
    title = rows[0]["payload"].get("meeting_title") or "meeting"
    return B.proposals_card(meeting_id, title, rows, goals, lane.name)


def run_click(rt: Runtime, cfg: Settings, click: dict[str, Any], today: date) -> A.ActionResult:
    """One queued interaction -> one ActionResult. No Slack calls here: pure dispatch, so the
    routing is testable without a workspace."""
    uid, payload = click["slack_user_id"], click["payload"]
    verb, lane, target = B.parse_action_id(click["action_id"] or "")

    if click["kind"] == "command":
        # A slash command has no action_id to parse -- the Worker stores the command name there, so
        # `/ops` fell through to the verb dispatch below and answered "I don't know how to handle
        # '/ops'". Every slash command typed in the deployed path did that, silently, because
        # nothing in this file knew commands existed.
        #
        # `payload` is the Worker's Object.fromEntries(form): command, text, user_id, channel_id.
        return A.run_command(rt, cfg, payload)

    if click["kind"] == "view_submission":
        # The Slipping modal. The Worker opened it with a static view; the values arrive here.
        values = payload["view"]["state"]["values"]
        due = values["due"]["new_due"]["selected_date"]
        reason = (values["reason"]["text"].get("value") or "").strip() or None
        return A.request_date_change(rt, uid, payload["view"]["private_metadata"],
                                     date.fromisoformat(due), reason, today,
                                     payload.get("view", {}).get("callback_lane"))

    if verb == "done":
        return A.mark_done(rt, uid, target, lane)
    if verb == "on_track":
        return A.confirm_on_track(rt, uid, target, lane)
    if verb in ("dc_approve", "dc_reject"):
        meeting_id, _, local_id = target.partition("|")
        return A.decide_date_change(rt, uid, meeting_id, local_id, verb == "dc_approve", lane)
    if verb in ("prop_approve", "prop_reject"):
        meeting_id, _, local_id = target.partition("|")
        return A.decide_meeting_proposals(rt, cfg, uid, meeting_id, [local_id], verb == "prop_approve", lane)
    if verb in ("prop_all_approve", "prop_all_reject"):
        return A.decide_meeting_proposals(rt, cfg, uid, target, None, verb == "prop_all_approve", lane)
    if verb == "slipping":
        # The Worker opens the modal itself (trigger_id lives 3 seconds, far less than a drain), so
        # reaching here means it could not. Re-check and tell the person to try again.
        pre = A.slip_precheck(rt, uid, target, lane)
        return pre if not pre.ok else A.ActionResult(False, "Tap *Slipping* again — the form timed out.")
    return A.ActionResult(False, f"I don't know how to handle '{verb}'.")


def drain(rt: Runtime, cfg: Settings, today: date, limit: int = 100) -> dict[str, int]:
    """Process every queued click in every lane.

    Each click is marked processed whichever way it goes. A row left pending would be retried
    forever, and one permanently broken click would block every click queued behind it.
    """
    done = failed = 0
    for lane in rt.active_lanes().values():
        for click in lane.db.pending_clicks(limit):
            try:
                res = run_click(rt, cfg, click, today)
                err = None if res.ok else res.text
            except Exception as e:  # noqa: BLE001  one bad click must not stop the queue
                log.exception("click %s failed", click["id"])
                res, err = A.ActionResult(False, "Something went wrong on my side. Nothing was changed."), \
                    f"{type(e).__name__}: {e}"
            blocks = None
            try:
                verb, _lane, tgt = B.parse_action_id(click["action_id"] or "")
                if verb in PROPOSAL_VERBS:
                    card = _card_after(lane, tgt.partition("|")[0])
                    blocks = [B.section(res.text), *card] if card else None
            except Exception:  # noqa: BLE001  the decision stands; a card we cannot redraw is cosmetic
                log.exception("could not rebuild the card for click %s", click["id"])
            try:
                _respond(click, res.text, blocks, cfg.slack_oauth_token)
            except Exception:  # noqa: BLE001  the action already happened; losing the echo is not a failure
                log.exception("could not report the result of click %s", click["id"])
            lane.db.mark_click_processed(click["id"], err)
            done, failed = done + 1, failed + (0 if res.ok else 1)
    return {"clicks": done, "rejected": failed}

"""Send the notetaker into a call that is happening now, addressed by url.

This is the ad-hoc path. The ordinary one is a calendar: somebody invites notes@ or founders@, Recall
syncs the event, and core/meetings/schedule.py books a bot -- and the address that was invited is
what decides the lane, before a word is spoken. Here a person decides instead, which is the whole
reason `requested_by` exists in migration 0009.

Everything downstream is identical. The same bot, the same recording config, the same
`meeting_bots` row; recording.done and transcript.done cannot tell the two apart, and neither can
the Notion page that comes out the other end.

Used by `/notetaker` in Slack (core/slack/actions.py) and by scripts/record_meeting.py. Both go through
`send_notetaker` so the two can never drift -- the CLI having its own copy of the Recall call is
how the audio-only fix in 843891b would have had to land twice.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse

from core.lane import Lane
from core.meetings.recall import RecallClient, RecallError
from core.meetings.schedule import bot_config
from core.settings import Settings

log = logging.getLogger("ops.meetings.invite")

# What Recall can actually join. Anything else is a 400 after a wasted round trip, and the error it
# returns says nothing a person could act on, so the check happens here where the message can.
MEETING_HOSTS = ("meet.google.com", "zoom.us", "teams.microsoft.com", "teams.live.com", "webex.com")

SUPPORTED = "Google Meet, Zoom, Teams or Webex"


@dataclass
class Invite:
    ok: bool
    text: str
    bot_id: str | None = None


# Quotes a person types round a url, including the curly ones a phone keyboard substitutes, and
# the backticks somebody uses to stop Slack linkifying it.
QUOTES = "\"'`\u201c\u201d\u2018\u2019"


def unwrap_slack_url(token: str) -> str:
    """Slack's own mangling, and the user's, undone.

    Two separate things wrap the url before it gets here, and either can be outermost:

      * Slack auto-links anything url-shaped even with `should_escape: false`, so what arrives is
        `<https://meet.google.com/abc-defg-hij>`, and when it shortened the display text,
        `<https://meet.google.com/abc-defg-hij|meet.google.com/abc-defg-hij>`.
      * People quote links. `/notetaker "https://..."` is the obvious way to write a command that takes
        an argument, and a phone keyboard turns the straight quote into a curly one.

    Both produce a string that is *not* a url, so Recall is never reached and the person is told
    their perfectly correct link is not a meeting link. Peel in a loop rather than in a fixed
    order, because `"<url>"` and `<"url">` both happen.
    """
    token = token.strip()
    for _ in range(4):          # bounded: each pass must remove a layer or we stop
        before = token
        if len(token) > 1 and token[0] in QUOTES and token[-1] in QUOTES:
            token = token[1:-1].strip()
        if len(token) > 1 and token.startswith("<") and token.endswith(">"):
            token = token[1:-1].strip()
        if token == before:
            break
    # `|` separates the href from Slack's display text; the href is always first.
    return token.partition("|")[0].strip().strip(QUOTES).rstrip(".,;").strip(QUOTES)


def is_meeting_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    # userinfo before an @ is attacker-controlled and is not the host; take what the browser would.
    host = parsed.netloc.rsplit("@", 1)[-1].partition(":")[0].casefold()
    return any(host == known or host.endswith("." + known) for known in MEETING_HOSTS)


def parse_meeting_url(text: str) -> tuple[str | None, str | None]:
    """`<https://meet.google.com/abc|…> Monday standup` -> ('https://meet.google.com/abc', 'Monday standup').

    The url is the first token and whatever follows is the title, so a person can name the meeting
    without a flag. A url we do not recognise comes back as None *with* the title preserved, so the
    caller can say what was wrong rather than repeating the whole command back.
    """
    parts = (text or "").strip().split(None, 1)
    if not parts:
        return None, None
    title = parts[1].strip() or None if len(parts) > 1 else None
    url = unwrap_slack_url(parts[0])
    return (url if is_meeting_url(url) else None), title


def default_title(now: datetime) -> str:
    return f"Meeting {now.astimezone().strftime('%d %b %H:%M')}"


def lane_note(lane: Lane) -> str:
    """Where these notes are about to land, in words, on every reply.

    `/notetaker` is the one path where a *person* picks the lane, and they pick it by being in a
    channel rather than by saying so. Naming the destination is what makes a wrong channel
    recoverable: a founder who runs this where the mapping does not reach sees "the shared Notion
    workspace" immediately and can stop the bot, instead of finding out when the page appears.
    """
    if lane.confidential:
        return f"Lane: *{lane.name}* — notes stay in the {lane.name} workspace."
    return f"Lane: *{lane.name}* — notes land in the shared Notion workspace."


def send_notetaker(cfg: Settings, lane: Lane, url: str, *, requested_by: str | None = None,
                   title: str | None = None, now: datetime | None = None,
                   client: RecallClient | None = None) -> Invite:
    """Create the bot and record the row that makes it ours. One Recall call, one INSERT.

    The order matters and cannot be swapped: the bot has to exist before there is an id to record,
    which leaves a window where Recall knows about a meeting and we do not. See below.
    """
    now = now or datetime.now(timezone.utc)
    title = title or default_title(now)
    body = bot_config(cfg, lane.name, "")      # no calendar: the lane was decided by the caller
    client = client or RecallClient(cfg.recall_api_key or "", cfg.recall_region)

    try:
        bot = client.create_bot(url, body["bot_name"], body["metadata"], body["recording_config"])
    except RecallError:
        log.exception("Recall refused a bot for the %s lane", lane.name)
        return Invite(False, "Recall would not send a notetaker to that link. It may have expired, "
                             "or the meeting may not have started yet.")

    bot_id = bot.get("id")
    if not bot_id:
        log.error("Recall accepted the request but named no bot: %s", bot)
        return Invite(False, "Recall took the request but did not name a bot, so I cannot track "
                             "this meeting. Nothing will be recorded; please try again.")

    try:
        lane.db.record_meeting_bot(bot_id, lane.name, source="adhoc", title=title, starts_at=now,
                                   meeting_url=url, requested_by=requested_by)
    except Exception as e:  # noqa: BLE001  the bot is already on its way; this has to reach a human
        # Without this row the webhooks cannot be resolved to a lane and the meeting is refused, so
        # the transcript is thrown away. The id is the only way back, which is why it goes in the
        # message a person reads rather than only into a log nobody is watching.
        log.exception("bot %s is joining the %s lane but was not recorded", bot_id, lane.name)
        return Invite(False, f"⚠️ The notetaker is joining, but I could not record it "
                             f"({type(e).__name__}). Its notes will be thrown away unless someone "
                             f"adds it by hand — bot id `{bot_id}`, lane `{lane.name}`.", bot_id)

    log.info("bot %s joining the %s lane, requested by %s", bot_id, lane.name, requested_by)
    return Invite(True, f"🤖 *{body['bot_name']}* is joining — admit it from the waiting room.\n"
                        f"{lane_note(lane)} Notes appear in Notion once the call ends.", bot_id)

"""Calendar events -> scheduled bots. This is where a meeting is assigned its lane.

The assignment is made from the calendar the invite landed on and nothing else -- not the title,
not the attendees, not a word of what gets said. `notes@` is the team lane and `founders@` is the
founder lane, and a calendar that is neither is skipped rather than defaulted, because a calendar
nobody mapped is far more likely to be a mistake than a team meeting.

The decision is then written into that lane's own database before the meeting happens, so by the
time any audio exists the question "whose is this?" has already been answered and recorded.

Deduplication is deliberately off. Recall can share one bot across calendars that were invited to
the same event, which would merge a team invite and a founder invite into a single bot with a
single lane -- and whichever was scheduled last would win. Keying on the calendar event id instead
means an invite naming both addresses gets two bots, two transcripts and two databases. That is
visibly noisy and structurally incapable of putting founder talk in the shared workspace.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from core.meetings.recall import RecallClient, transcript_config
from core.runtime import Runtime
from core.settings import Settings

log = logging.getLogger("ops.meetings.schedule")


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def bot_config(cfg: Settings, lane: str, calendar_id: str) -> dict[str, Any]:
    """The full bot configuration. Complete every time, on purpose.

    Schedule Bot For Calendar Event does not merge: it replaces. A config that omits
    recording_config does not inherit the previous one, it records a meeting with no transcript --
    which looks like success until somebody goes looking for the notes.

    The `metadata` stamp is a convenience for routing at the edge, not the authority. The
    authority is the row written in `meeting_bots`, in one lane's database.
    """
    return {
        "bot_name": cfg.meeting_bot_name,
        "metadata": {"lane": lane, "calendar_id": calendar_id},
        # Deliberately no `transcript` here. recording_config.transcript.provider accepts only
        # *streaming* providers -- putting soniox_async or recallai_async in it is a 400, because
        # configuring transcription at bot-create time is what asks for real-time transcription.
        # We want post-meeting transcription, which is higher quality (the model gets the whole
        # conversation) and is requested separately once recording.done arrives. See
        # core/meetings/drain.py:_start_transcript, which is where transcript_config is used.
        # A bot with no transcript config still records; that recording is all async needs.
        #
        # Audio only. Nothing downstream has ever used the video: the transcript is what becomes
        # the meeting page, and a mixed MP4 of a 41-minute call is 161 MB kept forever against a
        # transcript of 36 KB. Dropping it costs nothing the pipeline reads.
        #
        # This does NOT cost participant names. Perfect diarization needs the meeting platform to
        # support separate audio streams -- which Google Meet, Zoom and Teams do for async
        # transcription -- not a video artifact. The request for it stays where it belongs, on
        # Create Async Transcript (see transcript_config).
        "recording_config": {"video_mixed_mp4": None, "audio_mixed_mp3": {}},
    }


def deduplication_key(event: dict[str, Any]) -> str:
    """One bot per calendar event, never shared across calendars. See the module docstring."""
    return f"{event.get('start_time')}-{event.get('meeting_url')}-{event.get('id')}"


def _title(event: dict[str, Any]) -> str:
    raw = event.get("raw") or {}
    return (raw.get("summary") or raw.get("subject") or "meeting")[:200]


def should_record(event: dict[str, Any], now: datetime) -> bool:
    """Record anything on a mapped calendar that is still ahead of us and has somewhere to join.

    No filtering on attendees or titles: the calendar already decided. The checks here are only
    the ones whose absence makes Recall reject the request outright -- a cancelled event, one that
    has already ended, or one with no meeting url.
    """
    if event.get("is_deleted"):
        return False
    if not event.get("meeting_url"):
        return False
    end = _parse_ts(event.get("end_time"))
    return not (end and end < now)


def sync_calendar(rt: Runtime, cfg: Settings, calendar_id: str | None, since: str | None) -> int:
    """Handle one calendar.sync_events webhook. Returns how many bots were scheduled or removed."""
    lane_name = cfg.lane_for_calendar(calendar_id)
    if lane_name is None:
        log.warning("ignoring a sync for calendar %s: it is not mapped to a lane", calendar_id)
        return 0
    lane = rt.lane_for(lane_name)
    if lane is None:
        log.warning("calendar %s belongs to the %s lane, which this process did not build",
                    calendar_id, lane_name)
        return 0

    client = RecallClient(cfg.recall_api_key or "", cfg.recall_region)
    now = datetime.now(timezone.utc)
    changed = 0
    for event in client.calendar_events(calendar_id or "", since):
        event_id = event.get("id")
        if not event_id:
            continue
        existing = lane.db.meeting_bot_by("calendar_event_id", event_id)
        try:
            if not should_record(event, now):
                if existing and not existing.get("recording_id"):
                    client.remove_bot(event_id)
                    changed += 1
                continue
            starts = _parse_ts(event.get("start_time"))
            # Nothing changed and a bot is already booked: skip rather than spend a request. The
            # schedule endpoint is rate limited and a busy calendar resyncs often.
            if existing and existing.get("starts_at") == starts:
                continue
            res = client.schedule_bot(event_id, deduplication_key(event), bot_config(cfg, lane_name, calendar_id or ""))
            bot_id = _scheduled_bot_id(res)
            if not bot_id:
                log.warning("scheduled a bot for event %s but the response named no bot", event_id)
                continue
            lane.db.record_meeting_bot(bot_id, lane_name, calendar_id=calendar_id,
                                       calendar_event_id=event_id, title=_title(event), starts_at=starts)
            changed += 1
        except Exception:  # noqa: BLE001  one bad event must not strand the rest of the calendar
            log.exception("could not schedule event %s on calendar %s", event_id, calendar_id)
    return changed


def _scheduled_bot_id(response: dict[str, Any]) -> str | None:
    """The bot id out of an updated calendar event. Newest last, since a perpetual event collects one per occurrence."""
    bots = response.get("bots") or []
    if not bots:
        return None
    last = bots[-1]
    return last.get("bot_id") or last.get("id")

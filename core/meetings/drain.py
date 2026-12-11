"""Run the meeting webhooks the doorbell queued.

Mirrors core/slack/drain.py: the edge verified a signature and wrote a row, and everything that
actually matters happens here, in Python, against the lane that holds the meeting.

Recall's post-meeting flow is two events, not one, and skipping the first is a silent failure:

    recording.done   the call ended and the audio exists -- *we* then ask for a transcript
    transcript.done  the transcript exists -- fetch it and write the Notion page

Subscribing only to transcript.done means no transcript is ever created, and nothing anywhere
reports an error: meetings are recorded, billed, and quietly never read.

Run this unscoped. `--lane founder` builds one lane, and a meeting whose bot lives in the other
lane cannot be resolved from it; the event would be recorded as unresolvable rather than waiting.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Any

from core.alerts.format import Alert
from core.lane import Lane
from core.meetings import ingest
from core.meetings.recall import RecallClient, transcript_config
from core.meetings.transcript import utterances_from_recall
from core.runtime import Runtime
from core.settings import Settings

log = logging.getLogger("ops.meetings.drain")

FAILURE_EVENTS = {"transcript.failed", "recording.failed", "bot.fatal"}


def recall_client(cfg: Settings) -> RecallClient:
    if not cfg.recall_api_key:
        raise RuntimeError("RECALL_API_KEY is not set")
    return RecallClient(cfg.recall_api_key, cfg.recall_region)


def _ids(payload: dict[str, Any]) -> dict[str, str | None]:
    data = payload.get("data") or {}
    return {"bot": ((data.get("bot") or {}).get("id")),
            "recording": ((data.get("recording") or {}).get("id")),
            "transcript": ((data.get("transcript") or {}).get("id"))}


def resolve(rt: Runtime, payload: dict[str, Any]) -> tuple[Lane, dict[str, Any]] | None:
    """Find the lane this webhook belongs to, by asking each lane's own database.

    Tried in order of how directly each id identifies the meeting. The bot id is the one written at
    schedule time, so it is checked first; the others cover a transcript webhook that arrives
    before the bot row has caught up.

    Nothing here looks at the content of the meeting, and nothing trusts the payload to name its
    own lane -- a row in a lane's database is the only thing that assigns one.
    """
    lanes = rt.active_lanes()
    ids = _ids(payload)
    if ids["bot"] and (hit := ingest.lane_for_bot(lanes, ids["bot"])):
        return hit
    for key, column in (("transcript", "transcript_id"), ("recording", "recording_id")):
        if ids[key] and (hit := ingest.lane_for(lanes, column, ids[key])):
            return hit
    return None


def _start_transcript(cfg: Settings, lane: Lane, row: dict[str, Any], recording_id: str) -> str:
    """recording.done -> ask for a transcript. Returns the transcript id."""
    lane.db.update_meeting_bot(row["bot_id"], recording_id=recording_id)
    cfgured = transcript_config(cfg.recall_transcript_provider, cfg.recall_transcript_model,
                                cfg.meeting_language_hints)
    res = recall_client(cfg).create_transcript(recording_id, cfgured["provider"], cfgured["diarization"])
    tid = str(res.get("id") or "")
    if tid:
        lane.db.update_meeting_bot(row["bot_id"], transcript_id=tid)
    return tid


def _finish_transcript(cfg: Settings, lane: Lane, row: dict[str, Any], payload: dict[str, Any],
                       today: date) -> str | None:
    """transcript.done -> fetch it, write the page, file the recording. Returns the Notion page id.

    Idempotent on notion_page_id: a replayed delivery that slipped past the unique index must not
    create a second page, because the extractor would then propose every task twice.
    """
    if row.get("notion_page_id"):
        log.info("transcript for bot %s already ingested; ignoring a repeat", row["bot_id"])
        return row["notion_page_id"]

    client = recall_client(cfg)
    tid = _ids(payload)["transcript"] or row.get("transcript_id")
    if not tid:
        raise RuntimeError("transcript.done carried no transcript id and none was recorded")
    artifact = client.get_transcript(tid)
    url = ((artifact.get("data") or {}).get("download_url"))
    if not url:
        raise RuntimeError(f"transcript {tid} has no download_url")
    utterances = utterances_from_recall(client.download(url))
    if not utterances:
        log.warning("transcript %s came back empty; no page written", tid)
        return None

    when = row["starts_at"].date() if row.get("starts_at") else today
    recording_url = _file_recording(cfg, lane, row)
    page_id = ingest.create_meeting_page(lane, row.get("title") or "meeting", when, utterances,
                                         recording_url)
    lane.db.update_meeting_bot(row["bot_id"], notion_page_id=page_id)
    return page_id


def _file_recording(cfg: Settings, lane: Lane, row: dict[str, Any]) -> str | None:
    """Put the audio somewhere durable, and never let that stop the meeting note.

    Filing is the last thing worth doing and the first thing worth giving up on. If Playbook is
    unreachable, misconfigured, or out of quota, the decisions in this meeting still have to reach
    the people who have to act on them.
    """
    if not (cfg.playbook_api_token and row.get("recording_id")):
        return None
    try:
        from core.meetings.playbook import file_recording  # noqa: PLC0415  optional dependency
        url = file_recording(cfg, lane, row)
        if url:
            lane.db.update_meeting_bot(row["bot_id"], recording_url=url)
        return url
    except Exception:  # noqa: BLE001  a storage failure must not cost us the note
        log.exception("could not file the recording for bot %s; the page is written anyway", row["bot_id"])
        return None


def handle(rt: Runtime, cfg: Settings, queued_in: Lane, event: dict[str, Any], today: date) -> str:
    """One queued webhook. Returns a short outcome for the run summary.

    `queued_in` is the lane whose queue the row came from -- i.e. where the edge decided to put it.
    For a Recall event that is only a hint; the bot row decides. For a Slack upload there is no bot
    yet, so the channel is re-checked here against the same mapping the edge used, and a
    disagreement is refused rather than resolved.
    """
    payload, name = event["payload"], event["event"]

    if name == "file_shared":
        inner = payload.get("event") or payload
        channel, file_id = inner.get("channel_id") or inner.get("channel"), inner.get("file_id")
        want = cfg.lane_for_upload_channel(channel)
        if want is None:
            return f"ignored an upload in an unmapped channel ({channel})"
        if want != queued_in.name:
            # The edge put this in one lane's queue and the channel says another. Something is
            # misconfigured; guessing which is right is exactly how confidential audio moves.
            raise RuntimeError(f"upload in {channel} belongs to {want}, but it was queued in "
                               f"{queued_in.name}; refusing to guess")
        from core.meetings.room import start_transcription  # noqa: PLC0415
        return start_transcription(rt, cfg, queued_in, file_id)

    if name == "calendar.sync_events":
        from core.meetings.schedule import sync_calendar  # noqa: PLC0415  avoids a cycle at import
        cal = (payload.get("data") or {}).get("calendar_id")
        since = (payload.get("data") or {}).get("last_updated_ts")
        return f"scheduled {sync_calendar(rt, cfg, cal, since)} bot(s)"

    if name == "calendar.update":
        # A disconnected calendar is silent by nature -- no events arrive, so nothing looks wrong.
        # The usual cause is a Google OAuth client left in testing, whose refresh tokens expire
        # after seven days. This has to be loud or meetings simply stop being recorded.
        cal = (payload.get("data") or {}).get("calendar_id")
        state = recall_client(cfg).get_calendar(cal) if cal else {}
        if state.get("status") == "disconnected":
            _alert(rt, f"The {cfg.lane_for_calendar(cal) or 'unknown'} notetaker calendar disconnected. "
                       "No meetings will be recorded until it is reconnected.")
            return "calendar disconnected"
        return "calendar updated"

    if event.get("source") == "notion" or name.startswith(("page.", "data_source.", "comment.")):
        # Notion events have no bot and must not reach resolve(), which looks for one and refuses
        # what it cannot place. That refusal is right for a Recall webhook and wrong here: a page
        # changing is not a meeting.
        if name != "page.properties_updated":
            return f"ignored {name}"
        page_id = ((payload.get("entity") or {}).get("id")
                   or (payload.get("data") or {}).get("id") or "")
        if not page_id:
            return "notion event carried no page id"
        from core.notion.sync import reconcile_page  # noqa: PLC0415
        return reconcile_page(queued_in, page_id)

    hit = resolve(rt, payload)
    if hit is None:
        # Not an error we can act on: a bot nobody here scheduled, or a lane this process did not
        # build. Refusing is the right outcome -- the alternative is guessing a lane.
        raise RuntimeError(f"no lane owns this meeting ({name}, ids={_ids(payload)})")
    lane, row = hit

    if name in FAILURE_EVENTS:
        sub = ((payload.get("data") or {}).get("data") or {}).get("sub_code")
        lane.db.update_meeting_bot(row["bot_id"], error=f"{name}: {sub}")
        _alert(rt, f"A meeting could not be captured ({name}{f': {sub}' if sub else ''}). "
                   "Whatever was decided there will not reach Ops Brain.", lane)
        return name

    if name == "recording.done":
        rid = _ids(payload)["recording"]
        if not rid:
            raise RuntimeError("recording.done carried no recording id")
        return f"transcript requested ({_start_transcript(cfg, lane, row, rid)})"

    if name == "transcript.done":
        page = _finish_transcript(cfg, lane, row, payload, today)
        return f"page {page}" if page else "empty transcript"

    return f"ignored {name}"


def _alert(rt: Runtime, text: str, lane: Lane | None = None) -> None:
    target = lane.notifier if lane else rt.notifier
    target.send(Alert(owner=None, severity="info", text=text, task_ids=(), kind="system"))


def drain_meetings(rt: Runtime, cfg: Settings, today: date, limit: int = 100) -> dict[str, int]:
    """Process every queued meeting webhook in every lane.

    Each row is marked processed whichever way it goes, for the same reason the Slack drain does:
    a row left pending is retried forever, and one permanently broken event would block every
    meeting queued behind it.
    """
    done = failed = 0
    for lane in rt.active_lanes().values():
        for event in lane.db.pending_meeting_events(limit):
            err = None
            try:
                log.info("meeting event %s: %s", event["event"], handle(rt, cfg, lane, event, today))
            except Exception as e:  # noqa: BLE001  one bad event must not stop the queue
                log.exception("meeting event %s failed", event["id"])
                err = f"{type(e).__name__}: {e}"
            lane.db.mark_meeting_event_processed(event["id"], err)
            done, failed = done + 1, failed + (1 if err else 0)

    # Independent of the queue: a Soniox job finishes on its own schedule, and the callback that
    # would announce it is not something we are willing to depend on.
    from core.meetings.room import collect_finished  # noqa: PLC0415
    out = {"events": done, "failed": failed}
    if cfg.soniox_api_key:
        out |= collect_finished(rt, cfg, today)
    return out

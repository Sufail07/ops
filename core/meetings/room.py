"""A recording dropped into Slack -> a transcript with names on it.

The meeting happened in a room, so there is one microphone and one mixed stream, and no engine can
tell you who anybody is -- only that the voices are different. What it returns is "Speaker 1",
"Speaker 2", "Speaker 3".

core/meetings/speakers.py turns those back into people, using only what the conversation itself
reveals: somebody is asked and the next voice answers, somebody is named afterwards, a promise is
repeated back, or -- last and least -- exactly one voice and exactly one name are left over. It
fails closed everywhere else. An unresolved voice still produces its task; only the owner is
blank, and `to_proposals` already flags that for the approver.

Which lane a recording belongs to is decided by the channel it was dropped in, before any of this
runs. That is why founder recordings must go to a founders-only channel and nowhere else.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Any

import httpx

from core.alerts.format import Alert
from core.lane import Lane
from core.meetings import ingest
from core.meetings.soniox import AUDIO_TYPES, TERMINAL_BAD, TERMINAL_OK, SonioxClient, mentioned_user_ids
from core.meetings.speakers import label_speakers, resolve_speakers, roster_from_mentions
from core.meetings.transcript import utterances_from_soniox
from core.runtime import Runtime
from core.settings import Settings

log = logging.getLogger("ops.meetings.room")


def soniox_client(cfg: Settings) -> SonioxClient:
    if not cfg.soniox_api_key:
        raise RuntimeError("SONIOX_API_KEY is not set")
    return SonioxClient(cfg.soniox_api_key, cfg.soniox_base_url)


def _slack_get(cfg: Settings, method: str, **params: Any) -> dict[str, Any]:
    r = httpx.get(f"https://slack.com/api/{method}",
                  headers={"Authorization": f"Bearer {cfg.slack_oauth_token}"},
                  params=params, timeout=30)
    body = r.json()
    if not body.get("ok"):
        raise RuntimeError(f"slack {method}: {body.get('error')}")
    return body


def _download(cfg: Settings, url: str) -> bytes:
    r = httpx.get(url, headers={"Authorization": f"Bearer {cfg.slack_oauth_token}"},
                  timeout=300, follow_redirects=True)
    r.raise_for_status()
    return r.content


def start_transcription(rt: Runtime, cfg: Settings, lane: Lane, file_id: str) -> str:
    """Take a Slack upload all the way to a queued Soniox job. Returns a short outcome.

    The job is recorded against `meeting_bots` in this lane's database the moment it is created,
    so the lane is settled before the transcript exists -- the same guarantee the calendar path
    gets from the invited address.
    """
    info = _slack_get(cfg, "files.info", file=file_id)["file"]
    kind = (info.get("filetype") or "").lower()
    if kind not in AUDIO_TYPES:
        return f"ignored a .{kind or '?'} upload"

    comment = ((info.get("initial_comment") or {}).get("comment")) or ""
    roster = mentioned_user_ids(comment)
    if not roster:
        # Not fatal: the transcript is still worth having. But every owner will come back blank,
        # so say so now rather than letting it look like the resolver failed.
        log.warning("no one was @-mentioned with %s; owners will be left unassigned", file_id)

    client = soniox_client(cfg)
    audio = _download(cfg, info["url_private_download"])
    uploaded = client.upload(info.get("name") or f"{file_id}.audio", audio)
    callback = f"{cfg.public_base_url}/soniox" if cfg.public_base_url else None
    tid = client.create_transcription(uploaded, cfg.soniox_model, list(cfg.meeting_language_hints),
                                      callback, cfg.soniox_callback_secret)

    bot_id = f"soniox:{tid}"
    lane.db.record_meeting_bot(bot_id, lane.name, source="soniox",
                               title=(info.get("title") or comment[:80] or "room recording"),
                               roster=roster)
    lane.db.update_meeting_bot(bot_id, transcript_id=tid)
    return f"transcribing {tid}"


def _ingest(cfg: Settings, lane: Lane, row: dict[str, Any], today: date) -> str | None:
    """A finished Soniox job -> a Notion page with names where the conversation revealed them."""
    client = soniox_client(cfg)
    utterances = utterances_from_soniox(client.get_transcript(row["transcript_id"]))
    if not utterances:
        lane.db.update_meeting_bot(row["bot_id"], error="transcript was empty")
        return None

    roster = roster_from_mentions(list(row.get("roster") or []), lane.db.load_people())
    res = resolve_speakers(utterances, roster)
    named = label_speakers(utterances, res)
    note = _provenance(res)

    page_id = ingest.create_meeting_page(lane, row.get("title") or "room recording",
                                         row["starts_at"].date() if row.get("starts_at") else today,
                                         named, note=note)
    lane.db.update_meeting_bot(row["bot_id"], notion_page_id=page_id)
    return page_id


def _provenance(res: Any) -> str:
    """How each voice was identified, written onto the page itself.

    The approver is being asked to trust an attribution made by inference. "by elimination" is a
    weaker claim than "named by someone else", and the person checking the card deserves to see
    which one they are looking at rather than being handed a name with no history.
    """
    lines = [f"{label} = {name} ({res.basis(label)})" for label, name in sorted(res.names.items())]
    if res.unresolved:
        lines.append("Not identified: " + ", ".join(sorted(res.unresolved)))
    if res.note:
        lines.append(res.note)
    return "Voices: " + "; ".join(lines) if lines else "No voices could be matched to a name."


def collect_finished(rt: Runtime, cfg: Settings, today: date) -> dict[str, int]:
    """Poll every Soniox job that was asked for and never landed.

    Polling rather than trusting the callback is deliberate. Soniox does not publish the shape of
    what it POSTs, and a transcript that is finished and paid for must not be stranded because we
    could not parse a payload. The webhook still earns its place -- it makes this run sooner -- but
    nothing here depends on reading it.
    """
    done = failed = 0
    for lane in rt.active_lanes().values():
        for row in lane.db.unfinished_transcriptions("soniox"):
            try:
                status = soniox_client(cfg).get_transcription(row["transcript_id"]).get("status")
                if status == TERMINAL_OK:
                    if _ingest(cfg, lane, row, today):
                        done += 1
                elif status == TERMINAL_BAD:
                    raise RuntimeError("Soniox could not transcribe the recording")
            except Exception as e:  # noqa: BLE001  one bad recording must not stall the others
                log.exception("could not finish transcription %s", row.get("transcript_id"))
                lane.db.update_meeting_bot(row["bot_id"], error=f"{type(e).__name__}: {e}")
                lane.notifier.send(Alert(owner=None, severity="info", kind="system", task_ids=(),
                                         text=f"A recording could not be transcribed ({row.get('title')}). "
                                              "Whatever was decided in it will not reach Ops Brain."))
                failed += 1
    return {"ingested": done, "failed": failed}

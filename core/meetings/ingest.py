"""A finished transcript -> a Notion page in one lane's Meeting Notes.

This is the whole join between the new capture path and everything that already exists. Once the
page is in the lane's Meeting Notes database, sync.pending_meeting_notes finds it on the next poll
and the extractor, the proposals, the approval card and the founder routing all run unchanged --
exactly as they do for a note somebody typed by hand.

Which lane a meeting belongs to is never decided here. It was decided when the bot was scheduled,
from the calendar that was invited or the Slack channel a recording landed in, and written to
`meeting_bots` in that lane's own database before anybody spoke. `lane_for_bot` only reads that
decision back, and reads it per-database, so a webhook that arrives against the wrong lane finds
nothing and is refused.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Any

from core.lane import Lane
from core.meetings.speakers import Utterance
from core.meetings.transcript import split_children, to_blocks
from core.notion import mapping as m

log = logging.getLogger("ops.meetings.ingest")


def lane_for_bot(lanes: dict[str, Lane], bot_id: str) -> tuple[Lane, dict[str, Any]] | None:
    """The lane that scheduled this bot, or None.

    Asked of each lane's own database in turn. A bot scheduled into the founder lane simply does
    not exist in the team database, so this cannot return the wrong lane -- the failure mode is
    None, which drops a meeting rather than filing a confidential one in the shared workspace.
    """
    for lane in lanes.values():
        row = lane.db.meeting_bot(bot_id)
        if row:
            return lane, row
    return None


def lane_for(lanes: dict[str, Lane], column: str, value: str) -> tuple[Lane, dict[str, Any]] | None:
    """Same, for a webhook that identifies the meeting by recording or transcript id instead."""
    for lane in lanes.values():
        row = lane.db.meeting_bot_by(column, value)
        if row:
            return lane, row
    return None


_TITLE_PROPERTY: dict[str, str] = {}


def title_property(lane: Lane) -> str:
    """The name of this Meeting Notes database's title column, whatever it happens to be.

    Notion guarantees a data source has exactly one property of type "title" -- but not what it is
    called. It is "Meeting name" in one workspace and "Meeting" in another, and writing to the
    wrong name is a 400 with the transcript already paid for. So it is read from the schema rather
    than assumed, and cached: a schema does not change in the middle of a run.

    Falls back to the mapping constant if the schema cannot be read, which keeps every test that
    uses a stub Notion client working against the name the rest of the codebase uses.
    """
    ds = lane.meetings_ds
    if ds not in _TITLE_PROPERTY:
        try:
            props = lane.notion.get_data_source(ds).get("properties", {})
            _TITLE_PROPERTY[ds] = next((n for n, pr in props.items() if pr.get("type") == "title"),
                                       m.M_TITLE)
        except Exception:  # noqa: BLE001  a stub client, or Notion being briefly unavailable
            return m.M_TITLE
    return _TITLE_PROPERTY[ds]


def _paragraph(text: str) -> dict[str, Any]:
    return {"object": "block", "type": "paragraph",
            "paragraph": {"rich_text": [{"type": "text", "text": {"content": text}}]}}


def _recording_link(url: str) -> dict[str, Any]:
    return {"object": "block", "type": "paragraph",
            "paragraph": {"rich_text": [{"type": "text", "text": {"content": "Recording", "link": {"url": url}}}]}}


def build_children(utterances: list[Utterance], recording_url: str | None = None,
                   note: str | None = None) -> list[dict[str, Any]]:
    head: list[dict[str, Any]] = []
    if recording_url:
        head.append(_recording_link(recording_url))
    if note:
        head.append(_paragraph(note))
    return head + to_blocks(utterances)


def create_meeting_page(lane: Lane, title: str, when: date, utterances: list[Utterance],
                        recording_url: str | None = None, note: str | None = None) -> str:
    """Write the transcript into the lane's Meeting Notes and return the new page id.

    The Date property is not decoration. sync.pending_meeting_notes queries Meeting Notes with a
    `Date on_or_after` filter, so a page written without it is invisible to the pipeline for good:
    the meeting would be recorded, transcribed, paid for, and then read by nobody.

    Long meetings arrive in two steps because create_page accepts at most 100 children. If the
    append half fails the page still exists with the first hundred blocks, which is a partial note
    rather than a lost one -- and the next poll will still extract from what landed.
    """
    children = build_children(utterances, recording_url, note)
    first, batches = split_children(children)
    page = lane.notion.create_page(
        lane.meetings_ds,
        {title_property(lane): {"title": [{"text": {"content": (title or "meeting")[:2000]}}]},
         m.M_DATE: {"date": {"start": when.isoformat()}}},
        first)
    page_id = page["id"]
    for batch in batches:
        lane.notion.append_blocks(page_id, batch)
    log.info("meeting page created in the %s lane (%d blocks)", lane.name, len(children))
    return page_id

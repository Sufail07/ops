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
import re
from datetime import date
from typing import Any

from core.lane import Lane
from core.meetings.speakers import Utterance
from core.meetings.transcript import (_bullet, _heading, _toggle, prose_blocks,
                                      split_children, to_blocks)
from core.notion import mapping as m

log = logging.getLogger("ops.meetings.ingest")

# Only a real Notion user id can go in a `people` column; a name cannot.
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
SUMMARY_HEADING = "Summary"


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
                   note: str | None = None, summary: str | None = None,
                   decisions: list[str] | None = None) -> list[dict[str, Any]]:
    """The part of the page that is NOT the transcript.

    Order is the point. Somebody opening this page wants what the meeting decided, not forty
    minutes of speech -- so the summary leads, the decisions follow, and the transcript goes into
    a collapsed toggle added separately (it is usually far more than the 100 children create_page
    accepts anyway).
    """
    head: list[dict[str, Any]] = []
    if recording_url:
        head.append(_recording_link(recording_url))
    if note:
        head.append(_paragraph(note))
    # The heading goes in whether or not we have a summary yet. The page is written from the
    # transcript, and the summary only exists once the extractor has read it -- minutes later, in
    # a later step. Notion can insert AFTER a block but never before one, so without this anchor
    # the summary could only ever be appended below the transcript.
    head.append(_heading(SUMMARY_HEADING))
    if summary:
        head += prose_blocks(summary)
    if decisions:
        head += [_heading("Decisions"), *(_bullet(d) for d in decisions)]
    return head


def add_summary(lane: Lane, page_id: str, summary: str, decisions: list[str] | None = None) -> bool:
    """Put the summary on an existing meeting page, under its Summary heading.

    Returns False when there is nothing to add or no anchor to add it to -- a page written before
    this existed, say. A meeting without a summary is a lesser page, never a failed one, so the
    caller treats False as information rather than an error.
    """
    blocks = prose_blocks(summary)
    if decisions:
        blocks += [_heading("Decisions"), *(_bullet(d) for d in decisions)]
    if not blocks:
        return False
    anchor = next((b["id"] for b in lane.notion.child_blocks(page_id)
                   if b["type"] == "heading_2"
                   and "".join(x.get("plain_text", "")
                               for x in b["heading_2"]["rich_text"]).strip() == SUMMARY_HEADING), None)
    if anchor is None:
        log.warning("no %r heading on %s; summary appended at the end instead", SUMMARY_HEADING, page_id)
        lane.notion.append_blocks(page_id, blocks)
        return True
    lane.notion.append_blocks(page_id, blocks, after=anchor)
    return True


def people_props(lane: Lane, names: list[str]) -> dict[str, Any]:
    """Owner and Attendees, from the speakers the transcript actually named.

    Only people with a real Notion user id can go in a `people` column, and most of this team does
    not have one. Those are left out rather than guessed at: a half-filled attendee list is
    honest, an invented one is not.
    """
    if not names or not (m.M_ATTENDEES or m.M_OWNER):
        return {}          # nowhere to put them: do not even read the people table
    by_name = {p.name.strip().casefold(): p for p in lane.db.load_people()}
    ids: list[str] = []
    for n in names:
        p = by_name.get((n or "").strip().casefold())
        if p and UUID.match(p.id) and p.id not in ids:
            ids.append(p.id)
    if not ids:
        return {}
    props: dict[str, Any] = {}
    if m.M_ATTENDEES:
        props[m.M_ATTENDEES] = {"people": [{"id": i} for i in ids]}
    if m.M_OWNER:
        props[m.M_OWNER] = {"people": [{"id": ids[0]}]}      # whoever spoke first
    return props


def create_meeting_page(lane: Lane, title: str, when: date, utterances: list[Utterance],
                        recording_url: str | None = None, note: str | None = None,
                        summary: str | None = None, decisions: list[str] | None = None,
                        meeting_type: str | None = None) -> str:
    """Write the meeting into the lane's Meeting Notes and return the new page id.

    The Date property is not decoration. sync.pending_meeting_notes queries Meeting Notes with a
    `Date on_or_after` filter, so a page written without it is invisible to the pipeline for good:
    the meeting would be recorded, transcribed, paid for, and then read by nobody.

    The transcript is appended INTO a collapsed toggle rather than onto the page, so the page
    opens on what was decided. page_text recurses into children, so the extractor still reads
    every word -- collapsed for a person is not hidden from the pipeline.
    """
    props: dict[str, Any] = {
        title_property(lane): {"title": [{"text": {"content": (title or "meeting")[:2000]}}]},
        m.M_DATE: {"date": {"start": when.isoformat()}},
    }
    if meeting_type and m.M_TYPE:
        props[m.M_TYPE] = {"select": {"name": meeting_type}}
    props |= people_props(lane, [u.speaker for u in utterances])

    head = build_children(utterances, recording_url, note, summary, decisions)
    first, batches = split_children(head)
    page = lane.notion.create_page(lane.meetings_ds, m.writable(props), first)
    page_id = page["id"]
    for batch in batches:
        lane.notion.append_blocks(page_id, batch)

    body = to_blocks(utterances)
    if body:
        try:
            toggle = lane.notion.append_block(page_id, _toggle(f"Transcript ({len(utterances)} turns)"))
            lane.notion.append_blocks(toggle["id"], body)
        except Exception:  # noqa: BLE001
            # A page with a summary and no transcript is a worse page, not a lost meeting -- and
            # the extractor would then read only the summary. Put it on flat instead.
            log.exception("could not nest the transcript under a toggle; appending it flat")
            lane.notion.append_blocks(page_id, body)
    log.info("meeting page created in the %s lane (%d transcript block(s))", lane.name, len(body))
    return page_id

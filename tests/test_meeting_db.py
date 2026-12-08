"""The meeting tables against a real Postgres.

The rest of the meeting tests use fakes, which proves the logic and nothing about the SQL. These
run against the throwaway Neon branch so the migration itself is exercised -- the dedupe index in
particular, which is the only thing standing between a retried webhook and a second Notion page
full of duplicate proposals.
"""
from datetime import datetime, timezone

import pytest

from core.lane import FOUNDER, TEAM

STARTS = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)


# ----- the queue ----------------------------------------------------------------------------------
def test_a_webhook_is_queued_once_however_many_times_it_is_delivered(db):
    """Recall retries anything it thinks failed. The second delivery must be a no-op, not a second
    meeting: the extractor would propose every task in the meeting twice."""
    first = db.record_meeting_event("recall", "recording.done", "msg_1", {"event": "recording.done"})
    again = db.record_meeting_event("recall", "recording.done", "msg_1", {"event": "recording.done"})
    assert first is not None
    assert again is None
    assert len(db.pending_meeting_events()) == 1


def test_two_vendors_can_use_the_same_delivery_id(db):
    """The dedupe key is (source, event_id), not event_id alone -- which is why this does not reuse
    the `inbox` table, whose primary key would have collided here."""
    assert db.record_meeting_event("recall", "recording.done", "abc", {}) is not None
    assert db.record_meeting_event("slack", "file_shared", "abc", {}) is not None
    assert len(db.pending_meeting_events()) == 2


def test_events_come_back_oldest_first(db):
    """recording.done has to be handled before the transcript.done it causes."""
    db.record_meeting_event("recall", "recording.done", "m1", {})
    db.record_meeting_event("recall", "transcript.done", "m2", {})
    assert [e["event"] for e in db.pending_meeting_events()] == ["recording.done", "transcript.done"]


def test_a_processed_event_leaves_the_queue_whichever_way_it_went(db):
    """A row left pending is retried forever, and one permanently broken event would block every
    meeting queued behind it."""
    rid = db.record_meeting_event("recall", "recording.done", "m1", {})
    db.mark_meeting_event_processed(rid, "no lane owns this meeting")
    assert db.pending_meeting_events() == []


def test_the_payload_survives_the_round_trip(db):
    db.record_meeting_event("recall", "recording.done", "m1",
                            {"event": "recording.done", "data": {"bot": {"id": "bot-1"}}})
    stored, = db.pending_meeting_events()
    assert stored["payload"]["data"]["bot"]["id"] == "bot-1"


# ----- the row that assigns a lane ------------------------------------------------------------------
def test_a_bot_is_recorded_against_its_lane_before_the_meeting_happens(db):
    db.record_meeting_bot("bot-1", TEAM, calendar_id="cal-team", calendar_event_id="evt-1",
                          title="Weekly sync", starts_at=STARTS)
    row = db.meeting_bot("bot-1")
    assert row["lane"] == TEAM and row["title"] == "Weekly sync" and row["starts_at"] == STARTS
    assert row["notion_page_id"] is None


def test_rescheduling_an_event_updates_the_booking_rather_than_failing(db):
    """Recall reschedules by re-issuing the bot for the same calendar event. A unique index on the
    event id would turn an ordinary reschedule into a lost meeting, so there isn't one."""
    db.record_meeting_bot("bot-1", TEAM, calendar_event_id="evt-1", starts_at=STARTS)
    moved = STARTS.replace(hour=15)
    db.record_meeting_bot("bot-1", TEAM, calendar_event_id="evt-1", starts_at=moved, title="Moved")
    assert db.meeting_bot("bot-1")["starts_at"] == moved

    db.record_meeting_bot("bot-2", TEAM, calendar_event_id="evt-1", starts_at=moved)
    assert db.meeting_bot_by("calendar_event_id", "evt-1")["bot_id"] == "bot-2"   # newest wins


def test_a_bot_is_found_by_the_ids_a_later_webhook_carries(db):
    db.record_meeting_bot("bot-1", TEAM)
    db.update_meeting_bot("bot-1", recording_id="rec-9", transcript_id="tr-9")
    assert db.meeting_bot_by("recording_id", "rec-9")["bot_id"] == "bot-1"
    assert db.meeting_bot_by("transcript_id", "tr-9")["bot_id"] == "bot-1"
    assert db.meeting_bot_by("recording_id", "rec-nope") is None


def test_the_roster_from_a_slack_upload_round_trips(db):
    db.record_meeting_bot("soniox:t1", TEAM, source="soniox", roster=["U-MEERA", "U-ARJUN"])
    assert db.meeting_bot("soniox:t1")["roster"] == ["U-MEERA", "U-ARJUN"]


def test_a_bot_with_nobody_tagged_has_an_empty_roster_not_null(db):
    db.record_meeting_bot("soniox:t2", TEAM, source="soniox")
    assert db.meeting_bot("soniox:t2")["roster"] == []


# ----- what the poller picks up ---------------------------------------------------------------------
def test_only_transcriptions_still_owed_are_polled(db):
    """Soniox does not publish its callback shape, so finished jobs are found by asking. This is
    the query that decides which ones are still worth asking about."""
    db.record_meeting_bot("soniox:owed", TEAM, source="soniox")
    db.update_meeting_bot("soniox:owed", transcript_id="t-owed")

    db.record_meeting_bot("soniox:done", TEAM, source="soniox")
    db.update_meeting_bot("soniox:done", transcript_id="t-done", notion_page_id="page-1")

    db.record_meeting_bot("soniox:broken", TEAM, source="soniox")
    db.update_meeting_bot("soniox:broken", transcript_id="t-bad", error="Soniox gave up")

    db.record_meeting_bot("soniox:unstarted", TEAM, source="soniox")   # no transcript asked for yet
    db.record_meeting_bot("bot-recall", TEAM)                          # a call, not a recording

    assert [r["bot_id"] for r in db.unfinished_transcriptions("soniox")] == ["soniox:owed"]


# ----- guard rails ------------------------------------------------------------------------------
def test_a_column_name_from_a_webhook_cannot_be_used_as_a_lookup(db):
    """`column` reaches meeting_bot_by from a payload and cannot be a bound parameter, so it is
    checked against a fixed set instead of interpolated as given."""
    with pytest.raises(ValueError, match="not a lookup column"):
        db.meeting_bot_by("lane; DROP TABLE meeting_bots", "x")


def test_only_the_fields_a_webhook_may_change_are_updatable(db):
    """`lane` is deliberately absent: a meeting must not be able to change lane after the fact."""
    db.record_meeting_bot("bot-1", FOUNDER)
    with pytest.raises(ValueError, match="not updatable"):
        db.update_meeting_bot("bot-1", lane=TEAM)
    assert db.meeting_bot("bot-1")["lane"] == FOUNDER

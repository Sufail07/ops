"""Which lane a meeting belongs to, and the two vendor settings that silently ruin a transcript.

Everything here is decided before a word is spoken -- from the calendar that was invited or the
channel a file was dropped in -- so none of these tests need a model, a transcript, or a network.
That is the point: if the lane could only be worked out from the content, there would be no
boundary to test.
"""
from datetime import date, datetime, timezone

import pytest

from core.lane import FOUNDER, TEAM, Lane
from core.meetings import ingest
from core.meetings.recall import transcript_config
from core.meetings.schedule import bot_config, deduplication_key, should_record
from core.meetings.speakers import Utterance
from core.notifier import MemoryNotifier
from core.settings import Settings

CFG = Settings(database_url="postgresql://x", recall_team_calendar_id="cal-team",
               recall_founder_calendar_id="cal-founder",
               meeting_upload_channels=("C-TEAM",), founder_meeting_upload_channels=("C-FOUNDER",))
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)


# ----- the two vendor settings that cost you the transcript ---------------------------------------
def test_the_transcript_asks_for_separate_streams_so_speakers_come_back_as_people():
    """Perfect diarization transcribes each participant's own stream, which is the only reason the
    transcript says "Meera" instead of "Speaker 2"."""
    tc = transcript_config("soniox_async", "stt-async-v6", ("en",))
    assert tc["diarization"]["use_separate_streams_when_available"] is True


def test_the_transcript_never_asks_soniox_to_diarize():
    """The trap. enable_speaker_diarization switches the whole transcript to machine diarization,
    and machine diarization labels speakers A/B/C because the provider does not know who is in the
    meeting. Recall's docs: "To get participant names, remove provider diarization flags."

    It would still produce a transcript, so nothing would fail -- every owner would just stop
    resolving, and every task would arrive unassigned.
    """
    settings, = transcript_config("soniox_async", "stt-async-v6", ("en",))["provider"].values()
    assert "enable_speaker_diarization" not in settings


def test_the_bot_itself_asks_for_no_transcription_at_all():
    """recording_config.transcript.provider accepts only *streaming* providers -- an async one
    there is a 400, and configuring transcription at bot-create time is what selects real-time
    transcription in the first place. Post-meeting transcription is requested separately, once
    recording.done says the audio exists."""
    assert bot_config(CFG, TEAM, "cal-team")["recording_config"] == {}


def test_the_language_hints_cover_all_three_languages_people_actually_mix():
    settings, = transcript_config("soniox_async", "stt-async-v6", ("en", "hi", "gu"))["provider"].values()
    assert settings["language_hints"] == ["en", "hi", "gu"]
    assert settings["enable_language_identification"] is True


def test_recalls_own_engine_takes_a_language_code_not_a_model():
    """Step 0 swaps providers by changing a setting, so the other shape has to be right too --
    recallai_async rejects `model` and wants language_code."""
    settings, = transcript_config("recallai_async", "stt-async-v6", ("en",))["provider"].values()
    assert settings == {"language_code": "auto"}


def test_the_config_carries_the_lane_and_is_complete():
    """Schedule Bot For Calendar Event replaces rather than merges, so a partial config silently
    drops whatever it omits."""
    cfgured = bot_config(CFG, FOUNDER, "cal-founder")
    assert cfgured["metadata"] == {"lane": "founder", "calendar_id": "cal-founder"}
    assert set(cfgured) == {"bot_name", "metadata", "recording_config"}


def test_the_bot_is_named_the_same_in_both_lanes():
    """A bot called "Founder notetaker" would announce the nature of the meeting to the room."""
    assert bot_config(CFG, TEAM, "c")["bot_name"] == bot_config(CFG, FOUNDER, "c")["bot_name"]


# ----- scheduling -------------------------------------------------------------------------------
def test_one_invite_naming_both_addresses_gets_two_bots_not_one_ambiguous_one():
    """Recall would happily share a bot between calendars invited to the same event. That bot
    carries one lane, so the last schedule call would decide where a founder meeting landed.
    Keying on the calendar event id gives each calendar its own bot."""
    team = {"id": "evt-team", "start_time": "2026-12-09T10:00:00Z", "meeting_url": "https://meet/x"}
    founder = {"id": "evt-founder", "start_time": "2026-12-09T10:00:00Z", "meeting_url": "https://meet/x"}
    assert deduplication_key(team) != deduplication_key(founder)


def test_events_recall_would_refuse_are_not_sent_to_it():
    live = {"meeting_url": "https://meet/x", "end_time": "2026-12-08T11:00:00Z"}
    assert should_record(live, NOW)
    assert not should_record({**live, "is_deleted": True}, NOW)
    assert not should_record({**live, "meeting_url": None}, NOW)
    assert not should_record({**live, "end_time": "2026-12-08T09:00:00Z"}, NOW)   # already over


def test_an_event_with_no_end_time_is_still_recorded():
    assert should_record({"meeting_url": "https://meet/x"}, NOW)


# ----- the mapping that assigns a lane ------------------------------------------------------------
def test_each_notetaker_calendar_maps_to_its_own_lane():
    assert CFG.lane_for_calendar("cal-team") == TEAM
    assert CFG.lane_for_calendar("cal-founder") == FOUNDER


def test_an_unmapped_calendar_has_no_lane_rather_than_defaulting_to_team():
    """Guessing "team" for a calendar nobody mapped is exactly the failure this design exists to
    prevent: it is how a founder calendar added later would quietly publish to the shared workspace."""
    assert CFG.lane_for_calendar("cal-someone-elses") is None
    assert CFG.lane_for_calendar(None) is None


def test_an_unconfigured_calendar_id_does_not_match_an_unset_setting():
    """Both calendar settings are None out of the box; None must not match None into a lane."""
    assert Settings(database_url="postgresql://x").lane_for_calendar(None) is None


def test_the_channel_a_recording_is_dropped_in_decides_its_lane():
    assert CFG.lane_for_upload_channel("C-TEAM") == TEAM
    assert CFG.lane_for_upload_channel("C-FOUNDER") == FOUNDER
    assert CFG.lane_for_upload_channel("C-RANDOM") is None


def test_a_channel_listed_in_both_resolves_to_the_quieter_lane():
    cfg = Settings(database_url="postgresql://x", meeting_upload_channels=("C-BOTH",),
                   founder_meeting_upload_channels=("C-BOTH",))
    assert cfg.lane_for_upload_channel("C-BOTH") == FOUNDER


# ----- resolving a webhook back to a lane ---------------------------------------------------------
class FakeDb:
    """Just the two reads lane resolution makes. Each instance is one lane's database."""

    def __init__(self, rows=()):
        self.rows = {r["bot_id"]: r for r in rows}

    def meeting_bot(self, bot_id):
        return self.rows.get(bot_id)

    def meeting_bot_by(self, column, value):
        return next((r for r in self.rows.values() if r.get(column) == value), None)


def lanes(team_rows=(), founder_rows=()):
    def lane(name, rows):
        return Lane(name, FakeDb(rows), None, MemoryNotifier(), "T", "P", "M")
    return {TEAM: lane(TEAM, team_rows), FOUNDER: lane(FOUNDER, founder_rows)}


def test_a_founder_bot_cannot_be_found_from_the_team_database():
    """The guarantee in one line. The team lane holds no row for a founder meeting, so there is
    nothing for a lookup to return -- the isolation is the absence of the row, not a filter."""
    only_team = {TEAM: lanes(team_rows=[{"bot_id": "bot-team"}])[TEAM]}
    assert ingest.lane_for_bot(only_team, "bot-founder") is None


def test_a_webhook_resolves_to_the_lane_that_scheduled_its_bot():
    ls = lanes(team_rows=[{"bot_id": "bot-team"}], founder_rows=[{"bot_id": "bot-founder"}])
    lane, row = ingest.lane_for_bot(ls, "bot-founder")
    assert lane.name == FOUNDER and row["bot_id"] == "bot-founder"
    assert lane.confidential


def test_a_bot_nobody_scheduled_resolves_to_nothing():
    assert ingest.lane_for_bot(lanes(team_rows=[{"bot_id": "a"}]), "bot-unknown") is None


def test_a_transcript_webhook_resolves_by_transcript_id_when_the_bot_is_not_named():
    ls = lanes(founder_rows=[{"bot_id": "bot-f", "transcript_id": "tr-9"}])
    lane, row = ingest.lane_for(ls, "transcript_id", "tr-9")
    assert lane.name == FOUNDER and row["bot_id"] == "bot-f"


# ----- the Notion page ----------------------------------------------------------------------------
class FakeNotion:
    def __init__(self):
        self.created, self.appended = [], []

    def create_page(self, ds, properties, children=None):
        self.created.append((ds, properties, children or []))
        return {"id": "page-1"}

    def append_blocks(self, page_id, children):
        self.appended.append((page_id, children))
        return len(children)


def built_lane(name=TEAM):
    return Lane(name, FakeDb(), FakeNotion(), MemoryNotifier(), "T", "P", "M-" + name)


def test_the_page_always_carries_a_date():
    """pending_meeting_notes queries Meeting Notes with a `Date on_or_after` filter, so a page
    written without one is invisible to the pipeline for good -- recorded, transcribed, paid for,
    and then read by nobody."""
    lane = built_lane()
    ingest.create_meeting_page(lane, "Weekly sync", date(2026, 12, 8), [Utterance("Meera", "Ship Friday.")])
    _, props, _ = lane.notion.created[0]
    assert props["Date"]["date"]["start"] == "2026-12-08"
    assert props["Meeting name"]["title"][0]["text"]["content"] == "Weekly sync"


def test_the_page_is_written_to_the_lanes_own_meeting_notes_database():
    lane = built_lane(FOUNDER)
    ingest.create_meeting_page(lane, "Comp review", date(2026, 12, 8), [Utterance("A", "x")])
    assert lane.notion.created[0][0] == "M-founder"


def test_a_long_meeting_is_created_then_appended_rather_than_rejected():
    """create_page takes at most 100 children; a 101st is a 400, not a truncation."""
    lane = built_lane()
    ingest.create_meeting_page(lane, "Long one", date(2026, 12, 8),
                               [Utterance(f"P{i % 3}", f"point {i}") for i in range(250)])
    _, _, children = lane.notion.created[0]
    assert len(children) == 100
    assert [len(c) for _, c in lane.notion.appended] == [100, 50]


def test_a_short_meeting_needs_no_append_call():
    lane = built_lane()
    ingest.create_meeting_page(lane, "Quick", date(2026, 12, 8), [Utterance("A", "Done.")])
    assert lane.notion.appended == []


def test_a_recording_link_leads_the_page_when_there_is_one():
    lane = built_lane()
    ingest.create_meeting_page(lane, "Sync", date(2026, 12, 8), [Utterance("A", "x")],
                               recording_url="https://store/rec-1")
    first = lane.notion.created[0][2][0]
    assert first["paragraph"]["rich_text"][0]["text"]["link"]["url"] == "https://store/rec-1"


@pytest.mark.parametrize("title", ["", None])
def test_a_meeting_with_no_title_still_gets_a_page(title):
    lane = built_lane()
    ingest.create_meeting_page(lane, title, date(2026, 12, 8), [Utterance("A", "x")])
    assert lane.notion.created[0][1]["Meeting name"]["title"][0]["text"]["content"] == "meeting"

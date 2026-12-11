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
    assert "transcript" not in bot_config(CFG, TEAM, "cal-team")["recording_config"]


def test_the_bot_records_audio_and_not_video():
    """Nothing downstream reads the video. A 41-minute call was a 161 MB mixed MP4 kept forever,
    against a 36 KB transcript -- and the transcript is the only artifact the pipeline uses."""
    rc = bot_config(CFG, TEAM, "cal-team")["recording_config"]
    assert rc["video_mixed_mp4"] is None, "a null here is what switches the video off"
    assert rc["audio_mixed_mp3"] == {}


def test_asking_for_audio_does_not_touch_how_speakers_are_identified():
    """Participant names come from perfect diarization, which needs the meeting PLATFORM to
    support separate audio streams -- not a video artifact, and not anything in the bot config.
    The request for it belongs on Create Async Transcript, and has to stay there."""
    rc = bot_config(CFG, TEAM, "cal-team")["recording_config"]
    assert "diarization" not in rc
    assert transcript_config("soniox_async", "stt-async-v6", ("en",))["diarization"] == {
        "use_separate_streams_when_available": True}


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

    def load_people(self):
        """Empty is the honest default here: these tests are about lane routing and page shape,
        and nobody in them has a Notion account to be assigned to."""
        return []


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

    def append_blocks(self, page_id, children, after=None):
        self.appended.append((page_id, children))
        return len(children)

    def append_block(self, page_id, block):
        """The transcript toggle. Returns an id so the transcript can be nested inside it."""
        self.appended.append((page_id, [block]))
        return {"id": f"block-{len(self.appended)}", **block}

    def child_blocks(self, page_id):
        return []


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


def test_a_long_meeting_is_batched_rather_than_rejected():
    """The limit that made this test necessary has not moved: Notion takes at most 100 children
    per request and a 101st is a 400, not a truncation. What changed is where the transcript
    goes -- into a collapsed toggle rather than onto the page -- so the batching is now checked
    on the toggle."""
    lane = built_lane()
    ingest.create_meeting_page(lane, "Long one", date(2026, 12, 8),
                               [Utterance(f"P{i % 3}", f"point {i}") for i in range(250)])
    _, _, children = lane.notion.created[0]
    assert len(children) <= 100, "create_page cannot take more than 100 children"
    into_toggle = [c for target, c in lane.notion.appended if target.startswith("block-")]
    assert sum(len(c) for c in into_toggle) == 250, "every turn has to land somewhere"
    # The 100-per-request batching itself belongs to NotionClient.append_blocks, which does it
    # inside one call; asserting it here would only be asserting against this stub.


def test_the_transcript_is_collapsed_under_a_toggle():
    """So the page opens on what was decided rather than on forty minutes of speech. page_text
    recurses into children, so the extractor still reads all of it."""
    lane = built_lane()
    ingest.create_meeting_page(lane, "Quick", date(2026, 12, 8), [Utterance("A", "Done.")])
    targets = [t for t, _ in lane.notion.appended]
    kinds = [c[0]["type"] for _, c in lane.notion.appended]
    assert "toggle" in kinds, "the transcript was put on the page flat"
    assert any(t.startswith("block-") for t in targets), "nothing was nested inside the toggle"


def test_the_page_leads_with_a_summary_heading():
    """The anchor the extractor writes under later. Notion can insert after a block but never
    before one, so without this the summary could only ever land below the transcript."""
    lane = built_lane()
    ingest.create_meeting_page(lane, "Quick", date(2026, 12, 8), [Utterance("A", "Done.")])
    _, _, children = lane.notion.created[0]
    assert children[-1]["type"] == "heading_2"
    assert children[-1]["heading_2"]["rich_text"][0]["text"]["content"] == ingest.SUMMARY_HEADING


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

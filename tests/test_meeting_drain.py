"""What the drain refuses, and what it refuses to let fail.

Two different guarantees live here. The first is that a meeting whose lane cannot be established
is dropped rather than guessed at. The second is the opposite instinct: once a transcript exists,
almost nothing is allowed to stop it becoming a note, because the decisions in it are the entire
point of the system.
"""
from datetime import date

import pytest

from core.lane import FOUNDER, TEAM, Lane
from core.meetings import drain, playbook
from core.meetings.soniox import mentioned_user_ids
from core.notifier import MemoryNotifier
from core.runtime import Runtime
from core.settings import Settings

TODAY = date(2026, 12, 8)
# recall_transcript_provider is pinned rather than left out: Settings reads the repo's .env, so a
# local run would otherwise assert against whichever provider this machine happens to be testing.
CFG = Settings(database_url="postgresql://x", recall_api_key="rk", playbook_api_token="pk",
               recall_transcript_provider="soniox_async", recall_transcript_model="stt-async-v6",
               meeting_upload_channels=("C-TEAM",), founder_meeting_upload_channels=("C-FOUNDER",))


class FakeDb:
    def __init__(self, rows=()):
        self.rows = {r["bot_id"]: dict(r) for r in rows}
        self.people = []

    def meeting_bot(self, bot_id):
        return self.rows.get(bot_id)

    def meeting_bot_by(self, column, value):
        return next((r for r in self.rows.values() if r.get(column) == value), None)

    def update_meeting_bot(self, bot_id, **fields):
        self.rows.setdefault(bot_id, {"bot_id": bot_id}).update(fields)

    def load_people(self):
        return self.people


class FakeNotion:
    def __init__(self):
        self.created = []

    def create_page(self, ds, properties, children=None):
        self.created.append((ds, properties, children or []))
        return {"id": "page-new"}

    def append_blocks(self, page_id, children):
        return len(children)


def lane(name=TEAM, rows=()):
    return Lane(name, FakeDb(rows), FakeNotion(), MemoryNotifier(), "T", "P", f"M-{name}")


def runtime(*lanes):
    rt = Runtime(lanes[0].db, lanes[0].notifier, lanes[0].notion)
    rt.lanes.update({ln.name: ln for ln in lanes})
    return rt


def event(name, payload, source="recall"):
    return {"id": 1, "source": source, "event": name, "payload": payload}


# ----- refusing to guess a lane -------------------------------------------------------------------
def test_a_webhook_for_a_bot_nobody_scheduled_is_refused():
    """There is no row saying which lane this belongs to, so there is no lane. Carrying on would
    mean picking one, and picking one is how a founder meeting reaches the shared workspace."""
    rt = runtime(lane(TEAM), lane(FOUNDER))
    payload = {"event": "recording.done", "data": {"recording": {"id": "r1"}, "bot": {"id": "bot-ghost"}}}
    with pytest.raises(RuntimeError, match="no lane owns this meeting"):
        drain.handle(rt, CFG, rt.lanes[TEAM], event("recording.done", payload), TODAY)


def test_a_webhook_resolves_through_the_bot_row_not_through_the_queue_it_landed_in():
    """The edge routes on a metadata stamp, which is a hint. If it misroutes, the bot row still
    decides -- so the transcript is fetched for, and written to, the lane that scheduled it."""
    rt = runtime(lane(TEAM), lane(FOUNDER, [{"bot_id": "bot-f", "recording_id": None}]))
    payload = {"event": "recording.done", "data": {"recording": {"id": "r1"}, "bot": {"id": "bot-f"}}}
    found = drain.resolve(rt, payload)
    assert found is not None and found[0].name == FOUNDER


def test_an_upload_in_a_channel_nobody_mapped_is_ignored_not_transcribed():
    """People share files in every channel. Transcribing one nobody asked about would mean paying
    for it and then guessing which lane it belonged to."""
    rt = runtime(lane(TEAM))
    ev = event("file_shared", {"event": {"file_id": "F1", "channel_id": "C-RANDOM"}}, "slack")
    assert "unmapped channel" in drain.handle(rt, CFG, rt.lanes[TEAM], ev, TODAY)


def test_an_upload_whose_channel_disagrees_with_its_queue_is_refused():
    """The edge and Python read the same channel mapping from two places. If they disagree, one of
    them is misconfigured, and resolving it either way moves audio on a guess."""
    rt = runtime(lane(TEAM))
    ev = event("file_shared", {"event": {"file_id": "F1", "channel_id": "C-FOUNDER"}}, "slack")
    with pytest.raises(RuntimeError, match="refusing to guess"):
        drain.handle(rt, CFG, rt.lanes[TEAM], ev, TODAY)


# ----- refusing to lose a transcript --------------------------------------------------------------
class FakeRecall:
    def __init__(self, transcript=None):
        self.created = []
        self._transcript = transcript if transcript is not None else [
            {"participant": {"name": "Meera"}, "words": [{"text": "Ship Friday."}]}]

    def create_transcript(self, recording_id, provider, diarization=None):
        self.created.append((recording_id, provider, diarization))
        return {"id": "tr-1"}

    def get_transcript(self, tid):
        return {"id": tid, "data": {"download_url": "https://store/t.json"}}

    def download(self, url):
        return self._transcript


def test_recording_done_asks_for_a_transcript_with_the_configured_provider(monkeypatch):
    """The step the previous plan missed. Without it a recording exists and no transcript is ever
    created -- and nothing, anywhere, reports a problem."""
    fake = FakeRecall()
    monkeypatch.setattr(drain, "recall_client", lambda cfg: fake)
    ln = lane(TEAM, [{"bot_id": "bot-1"}])
    rt = runtime(ln)
    payload = {"event": "recording.done", "data": {"recording": {"id": "rec-9"}, "bot": {"id": "bot-1"}}}

    drain.handle(rt, CFG, ln, event("recording.done", payload), TODAY)

    (recording_id, provider, diarization), = fake.created
    assert recording_id == "rec-9"
    assert diarization["use_separate_streams_when_available"] is True
    assert "soniox_async" in provider
    assert ln.db.rows["bot-1"]["transcript_id"] == "tr-1"


def test_a_replayed_transcript_webhook_does_not_create_a_second_page(monkeypatch):
    """A duplicate page would be re-extracted, and every task in the meeting proposed twice."""
    monkeypatch.setattr(drain, "recall_client", lambda cfg: FakeRecall())
    ln = lane(TEAM, [{"bot_id": "bot-1", "transcript_id": "tr-1", "notion_page_id": "page-old"}])
    rt = runtime(ln)
    payload = {"event": "transcript.done", "data": {"transcript": {"id": "tr-1"}, "bot": {"id": "bot-1"}}}

    out = drain.handle(rt, CFG, ln, event("transcript.done", payload), TODAY)

    assert out == "page page-old"
    assert ln.notion.created == []


def test_a_transcript_becomes_a_page_in_its_own_lanes_database(monkeypatch):
    monkeypatch.setattr(drain, "recall_client", lambda cfg: FakeRecall())
    monkeypatch.setattr(drain, "_file_recording", lambda *a: None)
    ln = lane(FOUNDER, [{"bot_id": "bot-f", "transcript_id": "tr-1", "title": "Comp review"}])
    rt = runtime(ln)
    payload = {"event": "transcript.done", "data": {"transcript": {"id": "tr-1"}, "bot": {"id": "bot-f"}}}

    drain.handle(rt, CFG, ln, event("transcript.done", payload), TODAY)

    ds, props, _ = ln.notion.created[0]
    assert ds == "M-founder"
    assert props["Meeting name"]["title"][0]["text"]["content"] == "Comp review"
    assert ln.db.rows["bot-f"]["notion_page_id"] == "page-new"


def test_an_empty_transcript_writes_no_page(monkeypatch):
    monkeypatch.setattr(drain, "recall_client", lambda cfg: FakeRecall(transcript=[]))
    monkeypatch.setattr(drain, "_file_recording", lambda *a: None)
    ln = lane(TEAM, [{"bot_id": "b", "transcript_id": "tr-1"}])
    rt = runtime(ln)
    payload = {"event": "transcript.done", "data": {"transcript": {"id": "tr-1"}, "bot": {"id": "b"}}}
    assert drain.handle(rt, CFG, ln, event("transcript.done", payload), TODAY) == "empty transcript"
    assert ln.notion.created == []


def test_a_playbook_failure_still_leaves_the_meeting_note(monkeypatch):
    """Filing the audio is the last thing worth doing and the first worth giving up on. An
    unverified vendor must not be able to stop decisions reaching the people who have to act."""
    monkeypatch.setattr(drain, "recall_client", lambda cfg: FakeRecall())

    def explode(*_a, **_k):
        raise RuntimeError("playbook is down")

    monkeypatch.setattr("core.meetings.playbook.file_recording", explode)
    ln = lane(TEAM, [{"bot_id": "b", "transcript_id": "tr-1", "recording_id": "rec-1"}])
    rt = runtime(ln)
    payload = {"event": "transcript.done", "data": {"transcript": {"id": "tr-1"}, "bot": {"id": "b"}}}

    assert drain.handle(rt, CFG, ln, event("transcript.done", payload), TODAY) == "page page-new"
    assert ln.notion.created          # the note landed anyway


def test_a_failed_recording_is_announced_rather_than_passing_quietly(monkeypatch):
    ln = lane(TEAM, [{"bot_id": "b"}])
    rt = runtime(ln)
    payload = {"event": "bot.fatal", "data": {"bot": {"id": "b"}, "data": {"sub_code": "meeting_locked"}}}
    drain.handle(rt, CFG, ln, event("bot.fatal", payload), TODAY)
    alert, = ln.notifier.sent
    assert "meeting_locked" in alert.text and "will not reach Ops Brain" in alert.text


# ----- the Playbook boundary ----------------------------------------------------------------------
def test_a_founder_lane_with_no_private_board_files_nothing():
    """The worst available fallback is the shared board, so there is no fallback."""
    cfg = Settings(database_url="postgresql://x", playbook_team_board="111")
    assert playbook.board_for(cfg, lane(FOUNDER)) is None
    assert playbook.board_for(cfg, lane(TEAM)) == "111"


def test_each_lane_files_into_its_own_board():
    cfg = Settings(database_url="postgresql://x", playbook_team_board="111",
                   playbook_founder_board="222")
    assert playbook.board_for(cfg, lane(FOUNDER)) == "222"
    assert playbook.board_for(cfg, lane(TEAM)) == "111"


# ----- the roster that bounds speaker resolution --------------------------------------------------
def test_the_people_named_on_the_upload_are_read_in_order_without_duplicates():
    assert mentioned_user_ids("<@U1> <@U2> and <@U1> again") == ["U1", "U2"]


def test_an_upload_with_nobody_tagged_yields_an_empty_roster():
    """Not an error. speakers.py then matches nobody, every owner stays blank, and the approver is
    asked -- which is the designed outcome, not a failure."""
    assert mentioned_user_ids("here's the recording") == []
    assert mentioned_user_ids(None) == []

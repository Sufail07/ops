"""`/notetaker <meeting link>` -- sending the notetaker from Slack.

The Recall call is faked; everything else is real, including Postgres, because what is under test
is the routing and the guards rather than Recall's ability to accept a url:

  * what survives Slack's url mangling, which breaks every invocation when it is wrong
  * which lane the meeting is filed in, and who is allowed to file it there
  * that a bot which joined but could not be recorded reaches a human with its id

The lane rules here differ in one deliberate way from the rest of the system: an unmapped channel
falls back to `team` rather than stopping. That is the product decision, and the mitigation --
every reply naming the lane it chose -- is asserted rather than assumed.
"""
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from core.lane import FOUNDER, TEAM, Lane, team_lane
from core.meetings import invite as I
from core.meetings.recall import RecallError
from core.models import Person
from core.notifier import MemoryNotifier
from core.runtime import Runtime
from core.settings import Settings
from core.slack import actions as A
from core.slack import drain as D

# Real wall-clock, not a fixed date: `meeting_bots.created_at` is stamped by Postgres with the
# *server's* now(), and the duplicate check compares against it. A synthetic clock here would be
# comparing 2026-12-01 against whatever Neon thinks the time is, which is not a test of anything.
NOW = datetime.now(timezone.utc)
TODAY = date(2026, 12, 1)
MEET = "https://meet.google.com/abc-defg-hij"

CFG = Settings(database_url="postgresql://x", notion_tasks_ds="T", recall_api_key="k",
               meeting_upload_channels="C-STANDUP", founder_meeting_upload_channels="C-PAY")

RAHUL = Person("p-rahul", "Rahul", slack_user_id="U-RAHUL")
NEERAJ = Person("p-neeraj", "Neeraj", slack_user_id="U-FOUNDER")


class FakeRecall:
    """Stands in for RecallClient. Records what was asked for; fails on demand."""

    def __init__(self, bot_id="bot-1", error=None):
        self.bot_id, self.error, self.calls = bot_id, error, []

    def create_bot(self, url, name, metadata, recording_config):
        self.calls.append({"url": url, "name": name, "metadata": metadata,
                           "recording_config": recording_config})
        if self.error:
            raise self.error
        return {"id": self.bot_id} if self.bot_id else {}


@pytest.fixture()
def rt(db):
    db.upsert_people([RAHUL, NEERAJ])
    return Runtime(db, MagicMock(), MagicMock())


def founder_rt(db):
    """Both lanes over one database: what is under test is which lane was chosen, not Postgres's
    ability to keep two databases apart (see tests/test_founder_lane.py)."""
    return Runtime(db, MagicMock(), MagicMock(), lanes={
        TEAM: team_lane(CFG, db, MagicMock(), MemoryNotifier()),
        FOUNDER: Lane(FOUNDER, db, MagicMock(), MemoryNotifier(), "FT", "FP", "FM",
                      frozenset({"U-FOUNDER"})),
    })


def join(rt, uid="U-RAHUL", channel="C-STANDUP", text=MEET, recall=None, now=NOW, cfg=CFG):
    recall = recall or FakeRecall()
    original = I.RecallClient
    I.RecallClient = lambda *a, **k: recall          # noqa: ARG005
    try:
        return A.join_meeting(rt, cfg, uid, channel, text, now=now), recall
    finally:
        I.RecallClient = original


# ---------------------------------------------------------------- url parsing (pure)
@pytest.mark.parametrize("raw", [
    MEET,
    f"<{MEET}>",                                   # Slack auto-links it
    f"<{MEET}|meet.google.com/abc-defg-hij>",      # ...and shortens the display text
    f"  <{MEET}>  ",
    f'"{MEET}"',                                   # a person quoting the argument
    f"'{MEET}'",
    f'"<{MEET}>"',                                 # quoted AND auto-linked
    f'<"{MEET}">',                                 # ...in the other order
    f"\u201c{MEET}\u201d",                         # a phone keyboard's curly quotes
    f"`{MEET}`",                                   # backticks, to stop Slack linkifying it
    f'"<{MEET}|meet.google.com/abc-defg-hij>"',
])
def test_a_wrapped_url_is_unwrapped_before_it_reaches_recall(raw):
    """Two things wrap the url: Slack's auto-linking and the person's own quotes. Either breaks
    every /notetaker, and it breaks it by telling them their correct link is not a meeting link."""
    assert I.parse_meeting_url(raw) == (MEET, None)


def test_the_words_after_the_link_become_the_meeting_title():
    assert I.parse_meeting_url(f"<{MEET}> Monday standup") == (MEET, "Monday standup")


@pytest.mark.parametrize("raw", ["", "   ", "not a url", "<https://evil.example.com/meet>",
                                 "ftp://meet.google.com/x", "https://meet.google.com.evil.test/x"])
def test_a_link_that_is_not_a_meeting_is_refused(raw):
    """A host allowlist, not a substring match: meet.google.com.evil.test is not Google Meet."""
    assert I.parse_meeting_url(raw)[0] is None


def test_userinfo_before_an_at_sign_does_not_decide_the_host():
    """https://evil.example.com@meet.google.com/x is Meet, as a browser would read it."""
    assert I.parse_meeting_url("https://evil.example.com@meet.google.com/abc")[0] is not None
    assert I.parse_meeting_url("https://meet.google.com@evil.example.com/abc")[0] is None


def test_a_link_that_is_not_a_meeting_never_reaches_recall(rt):
    res, recall = join(rt, text="https://evil.example.com/x")
    assert not res.ok and "meeting link" in res.text
    assert recall.calls == []


# ---------------------------------------------------------------- lanes
def test_a_mapped_team_channel_files_the_meeting_in_the_team_lane(rt):
    res, recall = join(rt, channel="C-STANDUP")
    assert res.ok, res.text
    assert recall.calls[0]["url"] == MEET
    assert recall.calls[0]["metadata"]["lane"] == TEAM
    row = rt.db.meeting_bot("bot-1")
    assert (row["lane"], row["source"], row["meeting_url"]) == (TEAM, "adhoc", MEET)
    assert row["requested_by"] == "Rahul"        # the person, not the raw Slack id


def test_a_founder_channel_files_the_meeting_in_the_founder_lane(db):
    """The whole point of the lane split: a pay conversation must not reach the shared workspace."""
    db.upsert_people([RAHUL, NEERAJ])
    res, recall = join(founder_rt(db), uid="U-FOUNDER", channel="C-PAY")
    assert res.ok, res.text
    assert recall.calls[0]["metadata"]["lane"] == FOUNDER
    assert db.meeting_bot("bot-1")["lane"] == FOUNDER


def test_an_unmapped_channel_falls_back_to_team_and_says_so(rt):
    """The one knowing exception to "there is no default lane". It is only survivable because the
    reply names the destination, so a founder who ran it in the wrong place can still react."""
    res, _ = join(rt, channel="C-NOBODY-MAPPED-THIS")
    assert res.ok, res.text
    assert rt.db.meeting_bot("bot-1")["lane"] == TEAM
    assert "team" in res.text and "shared Notion" in res.text


def test_every_reply_names_the_lane_including_the_founder_one(db):
    db.upsert_people([RAHUL, NEERAJ])
    res, _ = join(founder_rt(db), uid="U-FOUNDER", channel="C-PAY")
    assert "founder" in res.text and "shared" not in res.text


def test_a_lane_this_process_did_not_build_refuses_rather_than_falling_back(rt):
    """A founder channel in a process with no founder lane must not quietly become a team meeting."""
    res, recall = join(rt, channel="C-PAY")      # rt has no founder lane
    assert not res.ok and "founder" in res.text
    assert recall.calls == []


# ---------------------------------------------------------------- permission
def test_only_a_founder_can_send_the_notetaker_into_a_founder_meeting(db):
    db.upsert_people([RAHUL, NEERAJ])
    res, recall = join(founder_rt(db), uid="U-RAHUL", channel="C-PAY")
    assert not res.ok and "Only a founder" in res.text
    assert recall.calls == []
    assert db.meeting_bot("bot-1") is None


def test_an_unlinked_person_may_still_send_the_team_notetaker(rt):
    """Sending a notetaker is not a write to anyone's work, and demanding a link first would make
    the command unusable for exactly the people most likely to be in an ad-hoc call."""
    res, _ = join(rt, uid="U-STRANGER")
    assert res.ok, res.text
    assert rt.db.meeting_bot("bot-1")["requested_by"] == "U-STRANGER"


# ---------------------------------------------------------------- duplicates
def test_the_same_link_twice_in_a_quarter_hour_sends_one_bot(rt):
    first, _ = join(rt)
    assert first.ok
    second, recall = join(rt, recall=FakeRecall("bot-2"), now=NOW + timedelta(minutes=4))
    assert not second.ok and "already in that call" in second.text
    assert "Rahul" in second.text          # who sent it, so the second person knows who to ask
    assert recall.calls == []
    assert rt.db.meeting_bot("bot-2") is None


def test_the_same_link_after_the_window_is_a_new_meeting(rt):
    """A standing link is legitimately recorded again next week -- a unique index here would turn
    the second genuine recording of a recurring call into a lost meeting."""
    join(rt)
    second, _ = join(rt, recall=FakeRecall("bot-2"), now=NOW + timedelta(minutes=30))
    assert second.ok, second.text
    assert rt.db.meeting_bot("bot-2") is not None


def test_a_different_link_at_the_same_moment_is_not_a_duplicate(rt):
    """The guard is keyed on the link, not on "a bot was sent recently" -- two meetings running at
    once is the normal case, not the exception.

    (Lane isolation of this check is not asserted here: it comes from the two lanes being two
    Postgres databases, and this suite deliberately shares one. See tests/test_lane_scoping.py.)
    """
    join(rt)
    res, _ = join(rt, text="https://meet.google.com/zzz-yyyy-xxx", recall=FakeRecall("bot-2"),
                  now=NOW + timedelta(minutes=1))
    assert res.ok, res.text
    assert rt.db.meeting_bot("bot-2") is not None


# ---------------------------------------------------------------- failure
def test_recall_refusing_creates_no_meeting_bots_row(rt):
    res, _ = join(rt, recall=FakeRecall(error=RecallError("507")))
    assert not res.ok and "notetaker" in res.text
    assert rt.db.meeting_bot("bot-1") is None


def test_a_response_that_names_no_bot_is_not_recorded(rt):
    res, _ = join(rt, recall=FakeRecall(bot_id=None))
    assert not res.ok and "did not name a bot" in res.text


def test_a_bot_that_joined_but_could_not_be_recorded_reports_its_id(rt):
    """The bot is already in the call and its webhooks will be refused for want of a lane row, so
    the id is the only way back. It has to reach a person, not just the log."""
    lane = rt.active_lanes()[TEAM]
    broken = MagicMock()
    broken.record_meeting_bot.side_effect = RuntimeError("neon is down")
    broken.recent_bot_for_url.return_value = None
    broken.load_people.return_value = [RAHUL]
    res = I.send_notetaker(CFG, Lane(TEAM, broken, lane.notion, lane.notifier, "T", "P", "M"),
                           MEET, requested_by="Rahul", now=NOW, client=FakeRecall())
    assert not res.ok
    assert "bot-1" in res.text and res.bot_id == "bot-1"


def test_no_recall_key_says_so_instead_of_failing_obscurely(rt):
    # Explicit None: Settings reads the repo's real .env, which has a key on a developer machine.
    res, recall = join(rt, cfg=Settings(database_url="postgresql://x", notion_tasks_ds="T",
                                        recall_api_key=None))
    assert not res.ok and "RECALL_API_KEY" in res.text
    assert recall.calls == []


# ---------------------------------------------------------------- dispatch
def test_every_name_for_the_notetaker_reaches_the_same_handler(rt):
    """Slash command names can be taken away: `/invite` is a Slack built-in no app may claim, and
    `/join` was refused outright by the workspace. `/ops notetaker` is the fallback that survives
    losing the top-level name, and the `join` verb is kept because it is what the docs said first.
    If any of these stops routing, somebody in a live meeting gets "I don't know that command"."""
    # One link per name: run_command stamps its own clock, so reusing a url would trip the
    # duplicate guard on the later passes rather than testing the dispatch.
    links = {
        "/notetaker":           {"command": "/notetaker", "text": MEET},
        "/ops notetaker":       {"command": "/ops", "text": "notetaker https://meet.google.com/zzz-yyyy-xxx"},
        "/ops join (legacy)":   {"command": "/ops", "text": "join https://meet.google.com/qqq-wwww-eee"},
    }
    for name, command in links.items():
        recall = FakeRecall(f"bot-{name}")
        original = I.RecallClient
        I.RecallClient = lambda *a, **k: recall      # noqa: ARG005
        try:
            res = A.run_command(rt, CFG, {**command, "user_id": "U-RAHUL", "channel_id": "C-STANDUP"})
        finally:
            I.RecallClient = original
        assert res.ok, f"{name}: {res.text}"
        assert recall.calls, f"{name} did not reach Recall"


def test_notetaker_with_no_link_explains_itself_rather_than_failing(rt):
    assert "meeting link" in A.run_command(rt, CFG, {"command": "/notetaker", "text": "",
                                                     "user_id": "U-RAHUL", "channel_id": "C"}).text


def test_help_mentions_notetaker(rt):
    assert "/notetaker" in A.run_command(rt, CFG, {"command": "/ops", "text": "", "user_id": "U-RAHUL"}).text


def test_a_queued_slash_command_reaches_the_command_dispatch(rt):
    """The regression this fixes: the drain had no `command` branch at all, so every /ops typed in
    the deployed doorbell path fell through to the button dispatch and answered
    "I don't know how to handle '/ops'"."""
    click = {"kind": "command", "slack_user_id": "U-RAHUL", "action_id": "/ops",
             "payload": {"command": "/ops", "text": "help", "user_id": "U-RAHUL", "channel_id": "C"}}
    res = D.run_click(rt, CFG, click, TODAY)
    assert res.ok and "Ops Brain" in res.text
    assert "I don't know how to handle" not in res.text


def test_a_queued_notetaker_command_sends_the_bot(rt):
    recall = FakeRecall()
    click = {"kind": "command", "slack_user_id": "U-RAHUL", "action_id": "/notetaker",
             "payload": {"command": "/notetaker", "text": f"<{MEET}>", "user_id": "U-RAHUL",
                         "channel_id": "C-STANDUP"}}
    original = I.RecallClient
    I.RecallClient = lambda *a, **k: recall          # noqa: ARG005
    try:
        res = D.run_click(rt, CFG, click, TODAY)
    finally:
        I.RecallClient = original
    assert res.ok, res.text
    assert recall.calls[0]["url"] == MEET
    assert rt.db.meeting_bot("bot-1")["source"] == "adhoc"

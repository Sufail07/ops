"""Matching voices to names in a room recording.

The whole module is built around one rule: **unassigned, never misassigned**. A blank owner reaches
somebody who was in the room and takes two seconds to fix; a wrong owner is believed. So most of
these tests check that a rule *refuses* to fire, not that it fires.

The elimination cases come straight from the table on page 4 of the evolution plan.
"""
from core.meetings.speakers import (ANSWERED, ELIMINATED, REFERRED, RESTATED, Utterance,
                                    label_speakers, resolve_speakers, roster_from_mentions)
from core.models import Person

MEERA = Person("p-meera", "Meera", slack_user_id="U-MEERA")
ARJUN = Person("p-arjun", "Arjun", slack_user_id="U-ARJUN")
PRIYA = Person("p-priya", "Priya", slack_user_id="U-PRIYA")
DEV = Person("p-dev", "Dev", slack_user_id="U-DEV")
ROOM = [MEERA, ARJUN, PRIYA, DEV]


def said(*pairs):
    return [Utterance(s, t) for s, t in pairs]


# ----- rule 1: asked, and the next voice answers --------------------------------------------------
def test_someone_is_asked_and_the_next_voice_answers():
    """The commonest case by far, and it needs nobody to behave differently."""
    r = resolve_speakers(said(
        ("Speaker 1", "Meera, can you take the API work this sprint?"),
        ("Speaker 2", "Yes, I can have it by the fifteenth."),
    ), ROOM)
    assert r.name_for("Speaker 2") == "Meera"
    assert r.basis("Speaker 2") == ANSWERED


def test_two_names_in_the_question_resolves_nobody():
    """'Meera, Arjun, who wants this?' names nobody. Guessing here is how you misattribute."""
    r = resolve_speakers(said(
        ("Speaker 1", "Meera, Arjun — who wants to take this one?"),
        ("Speaker 2", "I'll do it."),
    ), ROOM)
    assert r.name_for("Speaker 2") is None


def test_the_same_voice_continuing_is_not_an_answer():
    r = resolve_speakers(said(
        ("Speaker 1", "Meera should probably own the API."),
        ("Speaker 1", "Anyway, moving on."),
    ), ROOM)
    assert r.names == {}


# ----- rule 2: named afterwards --------------------------------------------------------------------
def test_someone_is_named_after_they_spoke():
    """'Like Arjun said about the schema' names a voice nobody addressed at the time."""
    r = resolve_speakers(said(
        ("Speaker 1", "The schema needs another column before any of this works."),
        ("Speaker 2", "Right — like Arjun said about the schema, that blocks us."),
    ), ROOM)
    assert r.name_for("Speaker 1") == "Arjun"
    assert r.basis("Speaker 1") == REFERRED


def test_a_bare_mention_is_not_a_reference_back():
    """'We should ask Priya' says nothing about who spoke before."""
    r = resolve_speakers(said(
        ("Speaker 1", "The contract is still unsigned."),
        ("Speaker 2", "We should ask Priya about it."),
    ), ROOM)
    assert r.name_for("Speaker 1") is None


# ----- rule 3: a promise repeated back ---------------------------------------------------------------
def test_a_promise_is_restated_with_a_name():
    r = resolve_speakers(said(
        ("Speaker 1", "I'll have the vendor contract signed by Tuesday."),
        ("Speaker 2", "Good. So Priya's vendor contract lands Tuesday, everyone."),
    ), ROOM)
    assert r.name_for("Speaker 1") == "Priya"
    assert r.basis("Speaker 1") == RESTATED


def test_a_restatement_about_something_else_does_not_match():
    r = resolve_speakers(said(
        ("Speaker 1", "I'll have the vendor contract signed by Tuesday."),
        ("Speaker 2", "Separately, Priya is redesigning the onboarding emails."),
    ), ROOM)
    assert r.name_for("Speaker 1") is None


# ----- rule 4: elimination, exactly as the plan specifies ---------------------------------------------
def test_four_tagged_four_heard_three_matched_settles_the_fourth():
    """Page 4, row 1. One unknown voice, one unclaimed name, so only one possible answer.

    All three earlier rules fire here, which is also the proof they compose: asked-and-answered
    names Meera, a reference back names Arjun, a restated promise names Priya, and Dev is what is
    left over.
    """
    r = resolve_speakers(said(
        ("Speaker 1", "Meera, can you take the API?"),
        ("Speaker 2", "Yes, by the fifteenth."),
        ("Speaker 3", "The schema blocks that."),
        ("Speaker 4", "Agreed — like Arjun said about the schema, it has to go first."),
        ("Speaker 4", "I'll have the vendor contract signed by Tuesday."),
        ("Speaker 1", "Good, so Priya's vendor contract lands Tuesday."),
    ), ROOM)
    assert (r.name_for("Speaker 2"), r.basis("Speaker 2")) == ("Meera", ANSWERED)
    assert (r.name_for("Speaker 3"), r.basis("Speaker 3")) == ("Arjun", REFERRED)
    assert (r.name_for("Speaker 4"), r.basis("Speaker 4")) == ("Priya", RESTATED)
    assert (r.name_for("Speaker 1"), r.basis("Speaker 1")) == ("Dev", ELIMINATED)
    assert r.unresolved == () and r.unclaimed == ()


def test_four_tagged_three_heard_two_matched_leaves_it_blank():
    """Page 4, row 2. Somebody stayed quiet, so either of two people could be the unknown voice."""
    r = resolve_speakers(said(
        ("Speaker 1", "Meera, can you take the API?"),
        ("Speaker 2", "Yes, by the fifteenth."),
        ("Speaker 3", "The schema blocks that."),
        ("Speaker 1", "Right — like Arjun said about the schema, that comes first."),
    ), ROOM)
    assert len(r.names) == 2 and r.name_for("Speaker 3") == "Arjun"
    assert r.name_for("Speaker 1") is None          # one unknown, two names left: not decidable
    assert r.unresolved == ("Speaker 1",) and sorted(r.unclaimed) == ["Dev", "Priya"]
    assert r.note and "quiet" in r.note


def test_four_tagged_four_heard_two_matched_leaves_both_blank():
    """Page 4, row 3. Two voices, two names, no way to pair them up."""
    r = resolve_speakers(said(
        ("Speaker 1", "Meera, can you take the API?"),
        ("Speaker 2", "Yes, by the fifteenth."),
        ("Speaker 3", "The schema blocks that."),
        ("Speaker 4", "Agreed — like Arjun said about the schema, it goes first."),
    ), ROOM)
    assert len(r.names) == 2
    assert r.name_for("Speaker 1") is None and r.name_for("Speaker 4") is None
    assert sorted(r.unresolved) == ["Speaker 1", "Speaker 4"]
    assert sorted(r.unclaimed) == ["Dev", "Priya"]
    assert r.note and "pair them up" in r.note


def test_more_voices_than_people_blocks_elimination_and_says_why():
    """A microphone turning one person into two defeats the whole scheme. Flag it rather than guess."""
    r = resolve_speakers(said(
        ("Speaker 1", "Meera, can you take the API?"),
        ("Speaker 2", "Yes, by the fifteenth."),
        ("Speaker 3", "Hmm."),
        ("Speaker 4", "Right."),
        ("Speaker 5", "Okay."),
    ), [MEERA, ARJUN, PRIYA, DEV])
    assert r.name_for("Speaker 3") is None
    assert r.note and "microphone split someone in two" in r.note


# ----- the invariant that matters -----------------------------------------------------------------
def test_one_voice_is_never_two_people_and_one_person_is_never_two_voices():
    """An individually-plausible later guess must not overwrite a confident earlier match."""
    r = resolve_speakers(said(
        ("Speaker 1", "Meera, can you take the API?"),
        ("Speaker 2", "Yes, by the fifteenth."),
        ("Speaker 3", "Meera, and the dashboard?"),
        ("Speaker 2", "That too."),
    ), ROOM)
    assert r.name_for("Speaker 2") == "Meera"
    assert list(r.names.values()).count("Meera") == 1
    assert len(set(r.names.values())) == len(r.names)


def test_nobody_tagged_means_nobody_named():
    r = resolve_speakers(said(("Speaker 1", "I'll do the API by Friday.")), [])
    assert r.names == {} and r.note and "nobody was tagged" in r.note


def test_an_alias_is_matched_but_a_substring_is_not():
    sam = Person("p-sam", "Sam", slack_user_id="U-SAM")
    samira = Person("p-samira", "Samira", slack_user_id="U-SAMIRA")
    r = resolve_speakers(said(
        ("Speaker 1", "Samira, can you take the migration?"),
        ("Speaker 2", "Yes."),
    ), [sam, samira])
    assert r.name_for("Speaker 2") == "Samira"      # not Sam, which is a substring of Samira


# ----- the roster, and the transcript humans read ------------------------------------------------
def test_the_roster_drops_anyone_we_do_not_know():
    """A stranger in the roster would make elimination confidently wrong."""
    assert roster_from_mentions(["U-MEERA", "U-GHOST", "U-ARJUN"], ROOM) == [MEERA, ARJUN]
    assert roster_from_mentions(["U-MEERA", "U-MEERA"], ROOM) == [MEERA]


def test_the_transcript_is_rewritten_with_names_where_we_have_them():
    lines = said(("Speaker 1", "Meera, the API?"), ("Speaker 2", "Yes."), ("Speaker 3", "Hmm."))
    out = label_speakers(lines, resolve_speakers(lines, ROOM))
    assert [u.speaker for u in out] == ["Speaker 1", "Meera", "Speaker 3"]

"""Vendor transcripts -> utterances -> Notion blocks.

The limits tested here are Notion's hard errors, not style preferences: a 2001-character rich-text
run and a 101st child are both 400s. Getting either wrong means a meeting is captured, transcribed,
paid for, and then fails to land.
"""
from core.meetings.speakers import Utterance
from core.meetings.transcript import (NOTION_CHILD_LIMIT, NOTION_TEXT_LIMIT, split_children,
                                      to_blocks, utterances_from_recall, utterances_from_soniox)


def words(*texts):
    return [{"text": t} for t in texts]


def recall_entry(name, *texts):
    return {"participant": {"id": 1, "name": name}, "words": words(*texts)}


# ----- Recall: already attributed, needs merging --------------------------------------------------
def test_consecutive_turns_by_one_person_become_one_utterance():
    """Recall emits a new entry on every active-speaker change, so one person talking steadily
    arrives in pieces. The extractor reads better sentences if they are put back together."""
    got = utterances_from_recall([recall_entry("Meera", "We ship ", "on Friday."),
                                  recall_entry("Meera", "Assuming the API holds.")])
    assert got == [Utterance("Meera", "We ship on Friday. Assuming the API holds.")]


def test_recall_words_are_joined_with_spaces():
    """Recall gives whole words with punctuation attached and no surrounding whitespace. Joining
    them directly spells "Okay,sothisis" -- which a person cannot read and the extractor cannot
    match an owner or a date in. (Soniox is the opposite: its tokens are word-pieces that carry
    their own spacing, so that branch concatenates.)"""
    got = utterances_from_recall([recall_entry("Sufail", "Okay,", "so", "this", "is", "testing.")])
    assert got == [Utterance("Sufail", "Okay, so this is testing.")]


def test_a_change_of_speaker_starts_a_new_utterance():
    got = utterances_from_recall([recall_entry("Meera", "Friday?"), recall_entry("Arjun", "Friday.")])
    assert [u.speaker for u in got] == ["Meera", "Arjun"]


def test_speech_from_before_the_bot_joined_is_kept_not_dropped():
    """participant.name is null when there is no active-speaker event yet. A decision made in the
    first ten seconds is still a decision, so it is kept under an Unknown label."""
    got = utterances_from_recall([{"participant": {"id": None, "name": None}, "words": words("Let's start.")}])
    assert got == [Utterance("Unknown", "Let's start.")]


def test_entries_with_no_words_are_skipped_rather_than_becoming_empty_blocks():
    assert utterances_from_recall([recall_entry("Meera"), recall_entry("Meera", "   ")]) == []
    assert utterances_from_recall([]) == []
    assert utterances_from_recall(None) == []


# ----- Soniox: a flat token stream from one mixed recording ---------------------------------------
def test_tokens_group_into_utterances_by_speaker():
    got = utterances_from_soniox({"tokens": [
        {"text": "We ", "speaker": "1"}, {"text": "ship Friday.", "speaker": "1"},
        {"text": "Not ", "speaker": "2"}, {"text": "a chance.", "speaker": "2"},
        {"text": "Friday.", "speaker": "1"}]})
    assert got == [Utterance("Speaker 1", "We ship Friday."),
                   Utterance("Speaker 2", "Not a chance."),
                   Utterance("Speaker 1", "Friday.")]


def test_word_pieces_are_joined_without_inventing_spaces():
    """Soniox tokens carry their own spacing; joining with ' ' would spell 'Hel lo'."""
    got = utterances_from_soniox({"tokens": [{"text": "Hel", "speaker": "1"}, {"text": "lo", "speaker": "1"}]})
    assert got == [Utterance("Speaker 1", "Hello")]


def test_a_transcript_with_no_speaker_labels_is_one_unknown_speaker_not_an_error():
    """Soniox only emits `speaker` when diarization was requested. Its absence means one
    unlabelled voice, which is still a usable meeting note."""
    assert utterances_from_soniox({"tokens": [{"text": "Hello there."}]}) == [Utterance("Unknown", "Hello there.")]
    assert utterances_from_soniox({"text": "Hello there."}) == [Utterance("Unknown", "Hello there.")]
    assert utterances_from_soniox({}) == []


# ----- Notion's limits ----------------------------------------------------------------------------
def _content(block):
    return block["paragraph"]["rich_text"][0]["text"]["content"]


def test_no_block_exceeds_notions_rich_text_limit():
    blocks = to_blocks([Utterance("Meera", "word " * 3000)])
    assert len(blocks) > 1
    assert all(len(_content(b)) <= NOTION_TEXT_LIMIT for b in blocks)


def test_a_long_turn_names_the_speaker_once_and_then_keeps_going():
    blocks = to_blocks([Utterance("Meera", "word " * 3000)])
    assert _content(blocks[0]).startswith("Meera: ")
    assert not _content(blocks[1]).startswith("Meera: ")


def test_an_unbroken_run_with_no_spaces_is_still_split():
    """rfind(' ') finds nothing here; without the hard-split fallback this would loop or emit a
    block Notion rejects."""
    blocks = to_blocks([Utterance("M", "x" * 5000)])
    assert all(len(_content(b)) <= NOTION_TEXT_LIMIT for b in blocks)
    assert "".join(_content(b) for b in blocks).endswith("x")


def test_a_three_hour_transcript_splits_into_batches_notion_will_accept():
    blocks = to_blocks([Utterance(f"P{i % 4}", f"turn {i}") for i in range(250)])
    first, batches = split_children(blocks)
    assert len(first) == NOTION_CHILD_LIMIT
    assert all(len(b) <= NOTION_CHILD_LIMIT for b in batches)
    assert len(first) + sum(len(b) for b in batches) == len(blocks)


def test_a_short_meeting_needs_no_second_call():
    first, batches = split_children(to_blocks([Utterance("Meera", "Short.")]))
    assert len(first) == 1 and batches == []

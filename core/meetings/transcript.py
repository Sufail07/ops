"""Vendor transcript JSON -> utterances -> Notion blocks. Pure functions, no I/O.

Two vendors deliver the same meeting in two different shapes, and both have to end up as the same
thing: a list of `Utterance`, which is what core/meetings/speakers.py already works in and what the
Notion page is built from.

The shapes differ because the paths differ. Recall transcribes each participant's own audio stream,
so it returns utterances already attributed to a named participant. Soniox, given one mixed
recording from a phone on a table, returns a flat run of word-pieces tagged with anonymous speaker
numbers. Everything downstream of this file is identical for both.
"""
from __future__ import annotations

from typing import Any

from core.meetings.speakers import Utterance

# Notion caps a single rich-text run at 2000 characters and takes at most 100 children on a create.
# Both are hard errors rather than truncations, so both are enforced here instead of discovered.
NOTION_TEXT_LIMIT = 2000
NOTION_CHILD_LIMIT = 100
UNKNOWN_SPEAKER = "Unknown"


def utterances_from_recall(transcript: Any) -> list[Utterance]:
    """Recall's normalised transcript -> utterances, merging consecutive runs by the same person.

    Shape is `[{"participant": {"name": ...}, "words": [{"text": ...}]}]`, one entry per run of
    speech, each word a separate object. Recall emits a new entry
    every time the active speaker changes, so one person talking for a minute can arrive as a dozen
    entries; merging them keeps the Notion page readable and gives the extractor whole sentences.

    `participant.name` is null for anything said before the bot finished joining -- there is no
    active-speaker event to attribute it to. That text is kept, not dropped: a decision made in the
    first ten seconds is still a decision.
    """
    out: list[Utterance] = []
    for entry in transcript or []:
        if not isinstance(entry, dict):
            continue
        words = entry.get("words") or []
        # Joined with spaces, unlike the Soniox branch below. Recall emits whole words with
        # punctuation attached and no surrounding whitespace ("Okay,", "so", "this"), so
        # concatenating them directly produces "Okay,sothis" -- readable to nobody and useless to
        # the extractor, which matches owner names and dates by word.
        text = " ".join(w.get("text", "").strip() for w in words if w.get("text", "").strip())
        if not text:
            continue
        speaker = ((entry.get("participant") or {}).get("name") or "").strip() or UNKNOWN_SPEAKER
        if out and out[-1].speaker == speaker:
            out[-1] = Utterance(speaker, f"{out[-1].text} {text}")
        else:
            out.append(Utterance(speaker, text))
    return out


def utterances_from_soniox(transcript: Any) -> list[Utterance]:
    """Soniox's token stream -> utterances, grouped by consecutive speaker label.

    Tokens are word-pieces ("Hel", "lo") carrying their own spacing, so they are concatenated
    verbatim and stripped once per utterance rather than joined with spaces.

    `speaker` is only present when enable_speaker_diarization was set -- which is exactly the case
    this path runs in. Soniox's own example response omits the field because that example has
    diarization off, so its absence here means one unlabelled speaker, not an error.
    """
    tokens = transcript.get("tokens") if isinstance(transcript, dict) else None
    if not tokens:
        text = (transcript or {}).get("text", "").strip() if isinstance(transcript, dict) else ""
        return [Utterance(UNKNOWN_SPEAKER, text)] if text else []

    out: list[Utterance] = []
    current, buf = None, []
    for t in tokens:
        label = t.get("speaker")
        # Soniox numbers speakers; speakers.py reads labels of the form "Speaker 2".
        speaker = f"Speaker {label}" if label not in (None, "") else UNKNOWN_SPEAKER
        if speaker != current:
            if buf and (joined := "".join(buf).strip()):
                out.append(Utterance(current or UNKNOWN_SPEAKER, joined))
            current, buf = speaker, []
        buf.append(t.get("text", ""))
    if buf and (joined := "".join(buf).strip()):
        out.append(Utterance(current or UNKNOWN_SPEAKER, joined))
    return out


def _chunk(text: str, limit: int = NOTION_TEXT_LIMIT) -> list[str]:
    """Split on whitespace where possible, hard-split where a single run has none."""
    out: list[str] = []
    while len(text) > limit:
        cut = text.rfind(" ", 0, limit)
        if cut <= 0:            # one unbroken run longer than the limit: cut it mid-word
            cut = limit
        out.append(text[:cut].strip())
        text = text[cut:].lstrip()
    if text:
        out.append(text)
    return out


def _paragraph(text: str) -> dict[str, Any]:
    return {"object": "block", "type": "paragraph",
            "paragraph": {"rich_text": [{"type": "text", "text": {"content": text}}]}}


def _heading(text: str) -> dict[str, Any]:
    return {"object": "block", "type": "heading_2",
            "heading_2": {"rich_text": [{"type": "text", "text": {"content": text}}]}}


def _bullet(text: str) -> dict[str, Any]:
    return {"object": "block", "type": "bulleted_list_item",
            "bulleted_list_item": {"rich_text": [{"type": "text", "text": {"content": text[:1900]}}]}}


def _toggle(text: str) -> dict[str, Any]:
    """A collapsed container. The transcript lives inside one so the page opens on the summary
    rather than on forty minutes of speech -- page_text still recurses into it, so the extractor
    reads the whole thing regardless of what a person sees."""
    return {"object": "block", "type": "toggle",
            "toggle": {"rich_text": [{"type": "text", "text": {"content": text}}]}}


def prose_blocks(text: str) -> list[dict[str, Any]]:
    """Free text -> paragraph blocks, respecting the 2000-character limit."""
    out: list[dict[str, Any]] = []
    for para in (p.strip() for p in (text or "").split("\n\n")):
        if para:
            out += [_paragraph(c) for c in _chunk(para)]
    return out


def to_blocks(utterances: list[Utterance]) -> list[dict[str, Any]]:
    """Utterances -> Notion paragraph blocks, none over the 2000-character limit.

    A long turn becomes several blocks; only the first carries the speaker's name, so the page
    reads as continuous speech rather than the same person being introduced four times.
    """
    blocks: list[dict[str, Any]] = []
    for u in utterances:
        parts = _chunk(f"{u.speaker}: {u.text}")
        blocks += [_paragraph(p) for p in parts]
    return blocks


def split_children(blocks: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[list[dict[str, Any]]]]:
    """(the first 100 blocks, the rest in batches of 100) -- what create_page then append_blocks need."""
    first, rest = blocks[:NOTION_CHILD_LIMIT], blocks[NOTION_CHILD_LIMIT:]
    batches = [rest[i:i + NOTION_CHILD_LIMIT] for i in range(0, len(rest), NOTION_CHILD_LIMIT)]
    return first, batches

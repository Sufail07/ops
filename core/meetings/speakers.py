"""Turn `Speaker 1, Speaker 2, Speaker 3` into names, or leave them blank.

An online call labels every line already: each person has their own audio feed and their own row in
the participant list. A phone on a table in a meeting room has neither. What comes back is the right
people in the right order with no names on them, and a commitment is only worth having if it carries
the right name.

Whoever drops the recording into Slack @-mentions who was in the room. That is the entire manual
step: one line, once, by somebody who was there. These rules do the rest.

**The design rule, and the only one that really matters: unassigned, never misassigned.** A task
with a blank owner reaches a person who was in the room and takes two seconds to fix. A task with
the *wrong* owner is believed. So every rule here refuses to fire unless it is certain, and a
refusal costs nothing.

Nothing in this file calls a model or a database. It is ordinary code over a transcript, so it can
be read, argued with and tested -- which is the point, because this is where a wrong answer does the
most damage.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from core.models import Person

# How a voice got its name. Carried onto the proposal so the approver knows what to check: a name
# someone said out loud deserves less scrutiny than one we worked out by elimination.
NAMED = "named"
ANSWERED = "answered when asked"
REFERRED = "named by someone else"
RESTATED = "their promise was repeated back"
ELIMINATED = "by elimination"


@dataclass(frozen=True)
class Utterance:
    """One line of transcript. `speaker` is the diarisation label ("Speaker 2"), not a person."""
    speaker: str
    text: str


@dataclass
class Resolution:
    """voice label -> person name, plus how each was reached and what stayed unknown."""
    names: dict[str, str] = field(default_factory=dict)
    how: dict[str, str] = field(default_factory=dict)
    unresolved: tuple[str, ...] = ()
    unclaimed: tuple[str, ...] = ()
    note: str | None = None        # why elimination did not fire, when it did not

    def name_for(self, speaker: str) -> str | None:
        return self.names.get(speaker)

    def basis(self, speaker: str) -> str | None:
        return self.how.get(speaker)


def _mentions(text: str, roster: list[Person]) -> list[str]:
    """Canonical names of people referred to in one line, longest name first.

    Longest first so "Meera Shah" is not matched as "Meera" when both are in the room, and word
    boundaries so "Sam" does not match inside "Samira".
    """
    found: list[str] = []
    candidates: list[tuple[str, str]] = []
    for p in roster:
        for label in (p.name, *p.aliases):
            candidates.append((label, p.name))
    for label, canon in sorted(candidates, key=lambda c: -len(c[0])):
        if canon in found:
            continue
        if re.search(rf"(?<!\w){re.escape(label)}(?!\w)", text, re.I):
            found.append(canon)
    return found


def _claim(res: Resolution, speaker: str, name: str, how: str) -> bool:
    """Assign a voice, unless either side is already taken.

    One voice is one person and one person is one voice. Refusing a second claim is what stops a
    chain of individually-plausible guesses from quietly overwriting a confident early match.
    """
    if speaker in res.names or name in res.names.values():
        return False
    res.names[speaker], res.how[speaker] = name, how
    return True


def resolve_speakers(utterances: list[Utterance], roster: list[Person]) -> Resolution:
    """Match voices to the people who were in the room.

    Applied in confidence order, because an earlier rule's certainty should not be overturned by a
    later rule's inference:

      1. Asked and answered -- "Meera, can you take the API?" and the next voice replies. The
         commonest case by far, and it needs nobody to behave differently.
      2. Named afterwards -- "like Arjun said about the schema" points back at an earlier voice.
      3. A promise repeated -- a voice says "I'll have the contract by Tuesday", later someone says
         "Priya's contract lands Tuesday".
      4. Elimination -- and only with exactly one voice and exactly one name left over.
    """
    res = Resolution()
    heard = list(dict.fromkeys(u.speaker for u in utterances))   # first-heard order, de-duplicated
    if not roster:
        res.unresolved, res.note = tuple(heard), "nobody was tagged as being in the room"
        return res

    # 1. asked, then answered by the next voice
    for i, u in enumerate(utterances[:-1]):
        nxt = utterances[i + 1]
        if nxt.speaker == u.speaker:
            continue
        said = _mentions(u.text, roster)
        # Exactly one name, or the rule is a guess: "Meera, Arjun, who wants this?" names nobody.
        if len(said) == 1:
            _claim(res, nxt.speaker, said[0], ANSWERED)

    # 2. somebody named afterwards -- "like Arjun said" refers back to the previous distinct voice
    for i, u in enumerate(utterances):
        said = _mentions(u.text, roster)
        if len(said) != 1 or said[0] in res.names.values():
            continue
        prior = next((p.speaker for p in reversed(utterances[:i]) if p.speaker != u.speaker), None)
        if prior and re.search(rf"{re.escape(said[0])}\b\s+(said|mentioned|raised|pointed)", u.text, re.I):
            _claim(res, prior, said[0], REFERRED)

    # 3. a first-person promise, restated later with a name attached
    promises = [(u.speaker, u.text) for u in utterances
                if re.search(r"\bI(?:'| a|'l|\s+w|\s+sh)|\bI\b.*\b(will|shall|can|'ll)\b", u.text, re.I)]
    for speaker, text in promises:
        if speaker in res.names:
            continue
        subject = _keywords(text)
        if not subject:
            continue
        for u in utterances:
            if u.speaker == speaker:
                continue
            said = _mentions(u.text, roster)
            if len(said) == 1 and subject & _keywords(u.text):
                if _claim(res, speaker, said[0], RESTATED):
                    break

    # 4. elimination -- the useful case and the easy one to get wrong
    unknown = [s for s in heard if s not in res.names]
    unclaimed = [p.name for p in roster if p.name not in res.names.values()]
    if len(unknown) == 1 and len(unclaimed) == 1:
        _claim(res, unknown[0], unclaimed[0], ELIMINATED)
        unknown, unclaimed = [], []
    elif unknown:
        if len(heard) > len(roster):
            # More voices than people in the room: somebody is missing from the roster, or one
            # person came back as two. Elimination cannot be trusted either way.
            res.note = (f"{len(heard)} voices but {len(roster)} people tagged — the roster is "
                        "incomplete or a microphone split someone in two")
        elif len(unknown) > 1 and len(unclaimed) > 1:
            res.note = f"{len(unknown)} voices and {len(unclaimed)} names left — no way to pair them up"
        elif not unclaimed:
            res.note = "someone was tagged who never spoke, or two voices are the same person"
        else:
            res.note = "someone stayed quiet — more than one person could be the unknown voice"

    res.unresolved, res.unclaimed = tuple(unknown), tuple(unclaimed)
    return res


_STOP = {"i", "a", "the", "to", "by", "on", "it", "ok", "and", "for", "of", "we", "ll", "will",
         "can", "have", "get", "do", "be", "is", "that", "this", "my", "me", "so", "then", "with"}


def _keywords(text: str) -> set[str]:
    """Content words, for spotting the same commitment described twice."""
    return {w for w in re.findall(r"[a-z]{3,}", text.lower()) if w not in _STOP}


def apply_to_speaker(name_or_label: str, res: Resolution) -> tuple[str | None, str | None]:
    """A diarisation label -> (person name, how we know) for the extractor's owner field.

    Returns (None, None) for a voice we could not place, which becomes a proposal with a blank owner
    and an "owner?" flag the approver sees.
    """
    return res.name_for(name_or_label), res.basis(name_or_label)


def roster_from_mentions(mention_ids: list[str], people: list[Person]) -> list[Person]:
    """Slack user ids from the upload message -> the people who were in the room.

    Mentions are real Slack accounts, so they already line up with the people Ops Brain can assign
    work to. Anyone unrecognised is dropped rather than invented: a roster containing a stranger
    would make elimination confidently wrong.
    """
    out: list[Person] = []
    for uid in mention_ids:
        p = next((x for x in people if x.slack_user_id == uid), None)
        if p and p not in out:
            out.append(p)
    return out


def label_speakers(utterances: list[Utterance], res: Resolution) -> list[Utterance]:
    """Rewrite the transcript with names where we have them, for the Notion page a human reads."""
    return [Utterance(res.name_for(u.speaker) or u.speaker, u.text) for u in utterances]

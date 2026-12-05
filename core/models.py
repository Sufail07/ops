"""Plain domain objects shared by the deterministic engines."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Iterable


class Status(str, Enum):
    TODO = "todo"
    DOING = "doing"
    BLOCKED = "blocked"
    DONE = "done"


@dataclass(frozen=True)
class Goal:
    id: str
    name: str
    weight: int = 3  # 1..5, set by founders in Notion Config
    target_date: date | None = None


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    owner: str | None = None
    due: date | None = None
    estimate_days: int = 1
    status: Status = Status.TODO
    goal_id: str | None = None
    depends_on: tuple[str, ...] = ()
    last_update: date | None = None


@dataclass(frozen=True)
class Person:
    id: str
    name: str
    aliases: tuple[str, ...] = ()
    is_lead: bool = False
    backup_id: str | None = None
    slack_user_id: str | None = None
    email: str | None = None


def match_person(name: str | None, people: Iterable[Person]) -> Person | None:
    """The person a Notion owner name refers to: exact name first, then aliases, ignoring case.

    Notion display names and Slack display names drift apart constantly ("Meera" against "Meera S."),
    and an owner we fail to match is not a no-op: they silently escalate to their lead on every
    digest, slip alert and follow-up. Everything that turns an owner name into a recipient goes
    through here, so the digest's idea of "linked" and the notifier's idea of "who to DM" cannot
    disagree.
    """
    if not name:
        return None
    want = name.casefold()
    people = list(people)
    for p in people:          # an exact name always beats somebody else's alias
        if p.name.casefold() == want:
            return p
    for p in people:
        if any(a.casefold() == want for a in p.aliases):
            return p
    return None

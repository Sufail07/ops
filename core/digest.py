"""The morning digest: one personal message per person, built from the daily ranking.

Pure formatting, like core/alerts/format.py: no database and no Slack calls here. The caller loads the
state, ranks it, and delivers the Alerts through the outbox.

Who gets one: anyone who owns at least one open task, plus every lead (who also gets a team roll-up).
Not the whole workspace — core/slack/linking.py creates a people row for every Slack member, and most
of them own nothing, so a workspace-wide send would be a daily empty message for most of the company.
"""
from __future__ import annotations

from typing import Any, Collection, Iterable, Sequence

from core.alerts.format import Alert, AlertItem, _d  # _d: shared "6 Dec" / "no date" day formatter
from core.followups.rules import resolve_recipient
from core.graph.engine import Analysis, Risk, TaskGraph
from core.models import Person, Status, match_person
from core.priority.engine import PriorityItem
from core.slack.blocks import MAX_ITEMS  # the renderer drops anything past this, so the builder respects it

# The icon says how the task is doing; the band (P0..P3) already says how important it is. Colouring
# by band would paint a healthy top priority red, which is exactly the signal we don't want to dilute.
RISK_ICON = {Risk.OFF_TRACK: "🔴", Risk.AT_RISK: "🟠", Risk.UNKNOWN: "⚪", Risk.OK: "🟢", Risk.DONE: "✅"}
TASK_ACTIONS = ("Done", "On track", "Slipping")
MAX_TASKS = 5          # task items per digest; the rest become a "+N more" line
MAX_BULLETS = 5        # bullets inside a roll-up section


def _why(item: PriorityItem) -> str:
    """'P1: goal X; overdue by 3 day(s)' -> 'goal X; overdue by 3 day(s)' (the band is already in the line)."""
    return item.why.split(": ", 1)[1] if ": " in item.why else item.why


def _bullets(header: str, lines: list[str]) -> str:
    shown = lines[:MAX_BULLETS]
    if len(lines) > MAX_BULLETS:
        shown = shown + [f"• …and {len(lines) - MAX_BULLETS} more"]
    return "\n".join([header, *shown])


def _task_line(graph: TaskGraph, analysis: Analysis, item: PriorityItem) -> str:
    t = graph.tasks[item.task_id]
    when = f"due {_d(t.due)}" if t.due else "no due date"
    icon = RISK_ICON.get(analysis[item.task_id].risk, "•") if item.task_id in analysis else "•"
    return f"{icon} *{item.band} · {t.title}* — {when}\n{_why(item)}"


def _severity(analysis: Analysis, items: Sequence[PriorityItem]) -> str:
    risks = {analysis[i.task_id].risk for i in items if i.task_id in analysis}
    if Risk.OFF_TRACK in risks:
        return "off_track"
    return "at_risk" if Risk.AT_RISK in risks else "info"


def _holding_up(graph: TaskGraph, analysis: Analysis, mine: Sequence[PriorityItem], owner: str) -> list[str]:
    """Other people's open tasks waiting behind one of yours that is already at risk or off track.

    Only slipping tasks count: every open task has dependents waiting on it, so listing all of them
    would say nothing. These are the ones where the waiting is turning into a problem.
    """
    out: list[str] = []
    seen: set[str] = set()
    for i in mine:
        if i.task_id not in analysis or analysis[i.task_id].risk not in (Risk.AT_RISK, Risk.OFF_TRACK):
            continue
        for dep in graph.dependents.get(i.task_id, ()):
            d = graph.tasks[dep]
            if dep in seen or d.status is Status.DONE or d.owner is None or d.owner == owner:
                continue
            seen.add(dep)
            out.append(f"• {d.owner} — “{d.title}”")
    return out


def _team_sections(graph: TaskGraph, analysis: Analysis, items: Sequence[PriorityItem], lead: str) -> list[str]:
    """The lead's roll-up: what is off track across everyone, and what nobody owns."""
    parts: list[str] = []
    off = [i for i in items if i.task_id in analysis and analysis[i.task_id].risk is Risk.OFF_TRACK
           and i.owner != lead]
    if off:
        lines = []
        for i in off:
            late = analysis[i.task_id].delay_days
            tail = f" ({late} day(s) late)" if late else ""
            lines.append(f"• {i.owner or 'no owner'} — “{graph.tasks[i.task_id].title}”{tail}")
        parts.append(_bullets("*Off track across the team*", lines))
    unowned = [i for i in items if not i.owner]
    if unowned:
        parts.append(_bullets("*Nobody owns these*", [f"• “{graph.tasks[i.task_id].title}”" for i in unowned]))
    return parts


def _approval_lines(unconfirmed: Iterable[dict[str, Any]]) -> list[str]:
    """Meeting proposals still waiting on a yes. Only leads can approve (actions.is_approver)."""
    by_meeting: dict[str, list[dict[str, Any]]] = {}
    for r in unconfirmed:
        by_meeting.setdefault(r["meeting_id"], []).append(r)
    lines = []
    for rows in by_meeting.values():
        since = min(r["created_at"] for r in rows)
        lines.append(f"• {len(rows)} task(s) from a meeting, waiting since {_d(since.date())}")
    return lines


def build_digests(graph: TaskGraph, analysis: Analysis, items: Sequence[PriorityItem], people: Sequence[Person],
                  unconfirmed: Iterable[dict[str, Any]] = (), *, max_tasks: int = MAX_TASKS,
                  escalate: bool = True, only: Collection[str] | None = None) -> list[Alert]:
    """One Alert per recipient. kind='digest', and task_ids is deliberately empty — see below.

    Two switches exist for confidential lanes (core/lane.py), and both are about who may *read* a
    digest rather than what goes in one:

    escalate=False — an owner with no Slack account gets no digest at all, rather than having their
    list forwarded to a backup or a lead. Forwarding is right for team work and precisely wrong for
    founder work, where the fallback reader is chosen by is_lead.

    only=<slack ids> — restricts recipients to that set. Without it the roll-up below goes to every
    person flagged is_lead in this lane's people table, which in the founder lane is whoever
    happens to carry the flag rather than whoever is a founder.
    """
    by_owner: dict[str, list[PriorityItem]] = {}
    for i in items:                       # items arrive in rank order, so each person's list is too
        if i.owner:
            by_owner.setdefault(i.owner, []).append(i)

    if only is not None:
        # Names allowed to receive anything in this lane. Checked at the point of delivery below as
        # well, so a task owned by somebody outside the set still cannot produce a message for them.
        allowed = {p.name for p in people if p.slack_user_id in only}
        people = [p for p in people if p.name in allowed]
    leads = {p.name for p in people if p.is_lead}
    approvals = _approval_lines(unconfirmed)

    alerts: list[Alert] = []
    for name in sorted(set(by_owner) | leads):
        if only is not None and name not in allowed:
            continue
        mine = by_owner.get(name, [])

        extras: list[AlertItem] = []
        holding = _holding_up(graph, analysis, mine, name)
        if holding:
            extras.append(AlertItem("_holding", _bullets("*You're holding up*", holding)))
        if name in leads:
            sections = _team_sections(graph, analysis, items, name)
            if approvals:
                sections.append(_bullets("*Waiting on your yes*", approvals))
            if sections:
                extras.append(AlertItem("_team", "\n\n".join(sections)))
        if not mine and not extras:
            continue                      # nothing to say: say nothing

        # Keep the whole message inside the renderer's item cap, so the roll-up is never the part dropped.
        room = max(0, MAX_ITEMS - len(extras) - (1 if len(mine) > max_tasks else 0))
        n = min(max_tasks, room)
        shown = [AlertItem(i.task_id, _task_line(graph, analysis, i), TASK_ACTIONS, graph.tasks[i.task_id].title)
                 for i in mine[:n]]
        if len(mine) > n:
            shown.append(AlertItem("_more", f"…and {len(mine) - n} more. Use `/ops plan` to see your whole list."))

        if mine:
            head = (f"Good morning, {name} — {len(mine)} thing is yours today." if len(mine) == 1
                    else f"Good morning, {name} — {len(mine)} things are yours today.")
        else:
            head = f"Good morning, {name} — nothing is assigned to you, but the team needs a look."

        # An owner with no Slack account would otherwise have their list dumped in the shared channel
        # every morning. Send it to their backup, then their lead, instead.
        recipient = name
        who = match_person(name, people)          # same name-then-alias rule the notifier delivers by
        if not (who and who.slack_user_id):
            if not escalate:
                continue                          # confidential: no reader beats the wrong reader
            alt = resolve_recipient("backup", name, list(people))
            if alt and alt != name:
                recipient = alt
                head = f"{name} has no Slack account linked — here is their list."

        basis = mine or [i for i in items if i.task_id in analysis
                         and analysis[i.task_id].risk is Risk.OFF_TRACK]
        out = tuple(shown + extras)
        # task_ids stays empty on purpose: db.finish_outbox stamps risk_events.notified_at for every id
        # it carries, and that suppresses genuine slip alerts for an hour. The buttons read items, not this.
        alerts.append(Alert(recipient, _severity(analysis, basis), "\n".join([head, *(i.text for i in out)]),
                            (), "digest", out))

    alerts.sort(key=lambda a: (a.severity != "off_track", a.severity != "at_risk", str(a.owner)))
    return alerts

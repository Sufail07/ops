from __future__ import annotations

from typing import Protocol

from core.alerts.format import Alert


class Notifier(Protocol):
    # Does this notifier actually reach a person? A printed message "succeeds" exactly like a
    # posted one, so without this a run with no Slack token marks its notice delivered and the
    # sweep that exists to retry it can never find it again. Nobody is told, and nothing knows.
    delivers: bool

    def send(self, alert: Alert) -> None: ...

    def send_proposals(self, meeting_id: str, title: str, rows: list, goal_names: dict[str, str]) -> None: ...

    def send_meeting_ready(self, meeting_id: str, title: str, n: int) -> None: ...


class ConsoleNotifier:
    delivers = False        # a terminal nobody is watching in production

    def send(self, alert: Alert) -> None:
        print(f"\n--- ALERT to {alert.owner or 'team lead'} [{alert.severity}] ---\n{alert.text}", flush=True)


    def send_proposals(self, meeting_id: str, title: str, rows: list, goal_names: dict[str, str]) -> None:
        print(f"\n--- {len(rows)} PROPOSAL(S) from '{title}' ({meeting_id}) ---", flush=True)


class MemoryNotifier:
    delivers = True         # a list the test then asserts on: delivery, for its purposes

    def __init__(self) -> None:
        self.sent: list[Alert] = []
        self.proposal_cards: list[tuple[str, str, list]] = []
        self.meeting_notices: list[tuple[str, str, int]] = []

    def send(self, alert: Alert) -> None:
        self.sent.append(alert)

    def send_proposals(self, meeting_id: str, title: str, rows: list, goal_names: dict[str, str]) -> None:
        self.proposal_cards.append((meeting_id, title, rows))

    def send_meeting_ready(self, meeting_id: str, title: str, n: int) -> None:
        self.meeting_notices.append((meeting_id, title, n))

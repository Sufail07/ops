"""Run Ops Brain's scheduled work once, then exit. The entrypoint for every host that has no
long-lived process: GitHub Actions, a Claude cloud routine, a Railway cron, a laptop cron.

The service normally runs these as Procrastinate periodic jobs inside a process that stays up
(core/jobs.py). Here there is no process and no worker, so the same service functions are called
directly. Nothing is duplicated: core/poll.py is the real implementation in both cases.

    python scripts/tick.py              # sync Notion, alert, extract meetings, follow-ups, sweep
    python scripts/tick.py --digest     # the 09:00 message (skips non-working days)
    python scripts/tick.py --sweep      # outbox only: cheap, safe to call very often
    python scripts/tick.py --dry        # with --digest: print what would be sent, send nothing

    python scripts/tick.py --meetings   # finished meetings -> Notion pages (run this unscoped)
    python scripts/tick.py --lane founder --notes-pending    # one lane, and no key for the other

`--lane` narrows the whole run to a single lane. Without it a run builds both lanes, which means a
single process holds both Notion keys and both database pools -- fine for a trusted scheduled job,
wrong for the reading step, where an agent reads the notes themselves. With it, the other lane's
Database is never opened and its key is never handed to a client (core/runtime.py), so founder
notes and team notes cannot arrive in the same hands.

Safe to run concurrently with itself or with a hosted worker. The poll takes a per-lane advisory
lock, the outbox claims rows with FOR UPDATE SKIP LOCKED, and the digest checks
db.digest_recipients_since, so an overlapping run skips rather than double-sends.

Exits 0 on success, 1 if any lane failed, 2 on a configuration error. Prints a JSON summary on
stdout and never prints a credential.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import services  # noqa: E402
from core.followups.hours import WorkingHours  # noqa: E402
from core.lane import FOUNDER, TEAM  # noqa: E402
from core.poll import run_poll  # noqa: E402
from core.runtime import get_runtime  # noqa: E402
from core.settings import get_settings  # noqa: E402


def _digest(rt, cfg, hours: WorkingHours, now: datetime, dry: bool) -> dict:
    today = hours.local_today(now)
    if not hours.is_working_day(today):
        return {"skipped": "not a working day", "day": today.isoformat()}
    out = {}
    for name, lane in rt.active_lanes().items():
        # escalate and only match the real send, so a preview shows the same recipients it would use.
        limits = {"escalate": not lane.confidential,
                  "only": lane.approvers if lane.confidential else None}
        out[name] = (services.preview_daily_digest(lane.db, today, **limits) if dry
                     else services.run_daily_digest(lane.db, lane.notifier, today, hours, **limits))
    return out


def _failed(result: dict) -> bool:
    """True if any lane reported an error or a failed delivery."""
    def walk(v) -> bool:
        if isinstance(v, dict):
            return bool(v.get("error")) or bool(v.get("failed")) or any(walk(x) for x in v.values())
        return False
    return walk(result)


def _notes_pending(rt, hours: WorkingHours, now: datetime) -> list[dict]:
    """Meeting notes waiting to be read, for every lane this process built. Consumed by the agent.

    With --lane that is one lane, which is how it should be run: the reading step is the only part
    of Ops Brain where a general-purpose agent sees the text of a meeting, and a founder note and a
    team note must never be two entries in one array it is holding.
    """
    from core.notion.sync import pending_meeting_notes
    today = hours.local_today(now)
    return [n for lane in rt.active_lanes().values() for n in pending_meeting_notes(lane, today)]


def _notes_save(rt, hours: WorkingHours, now: datetime, path: str, *, send_card: bool = True) -> dict:
    """Store extractions the agent produced, after the same validation the gateway path uses.

    The file is `[{"lane": ..., "meeting_id": ..., "summary": ..., "decisions": [...],
    "tasks": [...]}, ...]`. Only the ids, the prose and the tasks come from the agent; goals,
    people and the meeting date are re-read here, so a stale or invented meeting_id simply finds
    no note and is reported rather than acted on.

    Each note is saved independently: a malformed one does not discard the ones that parsed. The
    exit code is non-zero if anything failed, and record_extraction's marker makes a retry of the
    whole file safe -- notes already stored no longer appear as pending.

    `send_card=False` stores the proposals and leaves the approval card unposted, so the next
    ordinary run's sweep posts it instead. That is the right choice when this runs somewhere that
    should not hold a Slack token: with no token the notifier is ConsoleNotifier, whose
    send_proposals succeeds by printing, which would mark the card sent and strand the proposals
    where db.unposted_cards can never find them again.
    """
    from core.extractor.extract import RawExtraction
    from core.notion.sync import pending_meeting_notes, save_extraction

    today = hours.local_today(now)
    lanes = rt.active_lanes()
    notes = {(n["lane"], n["meeting_id"]): n for lane in lanes.values()
             for n in pending_meeting_notes(lane, today)}

    entries = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(entries, dict):           # tolerate a single object
        entries = [entries]
    saved, errors = {}, {}
    for i, e in enumerate(entries):
        key = (e.get("lane", "team"), e.get("meeting_id"))
        note = notes.get(key)
        if note is None:
            errors[str(key)] = "no pending note with that lane and meeting_id (already extracted?)"
            continue
        try:
            raw = RawExtraction.model_validate({"tasks": e.get("tasks", []),
                                                "summary": e.get("summary") or "",
                                                "decisions": e.get("decisions") or []})
        except Exception as ex:  # noqa: BLE001  the agent reads this and corrects itself
            errors[str(key)] = f"invalid extraction at entry {i}: {ex}"
            continue
        saved[str(key)] = save_extraction(lanes[note["lane"]], note, raw, send_card=send_card)
    return {"saved": saved, "errors": errors}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--digest", action="store_true", help="send the morning digest")
    mode.add_argument("--sweep", action="store_true", help="redeliver the outbox only")
    mode.add_argument("--notes-pending", action="store_true",
                      help="print meeting notes waiting to be read (for the routine agent)")
    mode.add_argument("--notes-save", metavar="FILE",
                      help="store extractions the agent produced; non-zero exit on invalid output")
    mode.add_argument("--drain", action="store_true",
                      help="run the Slack clicks the edge doorbell queued")
    mode.add_argument("--meetings", action="store_true",
                      help="run the meeting webhooks the doorbell queued (transcript -> Notion page)")
    ap.add_argument("--lane", choices=(TEAM, FOUNDER),
                    help="narrow the run to one lane; the other lane's key and database are never built")
    ap.add_argument("--no-card", action="store_true",
                    help="with --notes-save: store the proposals but leave the approval card for the "
                         "next run's sweep to post (use where there is no Slack token)")
    ap.add_argument("--dry", action="store_true", help="with --digest: show what would be sent")
    ap.add_argument("-v", "--verbose", action="store_true", help="log what each step is doing")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)

    try:
        cfg, rt = get_settings(), get_runtime(args.lane)
    except Exception as e:  # noqa: BLE001  almost always a missing DATABASE_URL
        print(f"configuration error: {type(e).__name__}: {e}", file=sys.stderr)
        return 2

    now = datetime.now(timezone.utc)
    hours = WorkingHours.from_settings(cfg)
    try:
        if args.digest:
            result = _digest(rt, cfg, hours, now, args.dry)
        elif args.sweep:
            result = {n: services.sweep(ln.db, ln.notifier) for n, ln in rt.active_lanes().items()}
        elif args.notes_pending:
            result = _notes_pending(rt, hours, now)
        elif args.notes_save:
            result = _notes_save(rt, hours, now, args.notes_save, send_card=not args.no_card)
        elif args.drain:
            from core.slack.drain import drain
            result = drain(rt, cfg, hours.local_today(now))
        elif args.meetings:
            # Deliberately not scoped by --lane: a meeting is resolved through the bot row in its
            # own lane's database, and a process holding one lane cannot resolve the other's.
            from core.meetings.drain import drain_meetings
            result = drain_meetings(rt, cfg, hours.local_today(now))
        else:
            result = run_poll(rt, cfg, now)
    except Exception as e:  # noqa: BLE001  one bad run must exit cleanly, not dump a traceback at a cron
        logging.getLogger("ops.tick").exception("tick failed")
        print(json.dumps({"error": f"{type(e).__name__}: {e}"}), flush=True)
        return 1
    finally:
        for lane in rt.active_lanes().values():
            lane.db.close()

    # --notes-pending is read by an agent, so it is always pretty-printed.
    indent = 2 if (args.verbose or args.notes_pending) else None
    print(json.dumps(result, default=str, indent=indent), flush=True)
    if isinstance(result, dict) and result.get("errors"):
        print(f"{len(result['errors'])} extraction(s) rejected; see 'errors' above", file=sys.stderr)
        return 1
    return 1 if isinstance(result, dict) and _failed(result) else 0


if __name__ == "__main__":
    raise SystemExit(main())

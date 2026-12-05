"""Run Ops Brain's scheduled work once, then exit. The entrypoint for every host that has no
long-lived process: GitHub Actions, a Claude cloud routine, a Railway cron, a laptop cron.

The service normally runs these as Procrastinate periodic jobs inside a process that stays up
(core/jobs.py). Here there is no process and no worker, so the same service functions are called
directly. Nothing is duplicated: core/poll.py is the real implementation in both cases.

    python scripts/tick.py              # sync Notion, alert, extract meetings, follow-ups, sweep
    python scripts/tick.py --digest     # the 09:00 message (skips non-working days)
    python scripts/tick.py --sweep      # outbox only: cheap, safe to call very often
    python scripts/tick.py --dry        # with --digest: print what would be sent, send nothing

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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--digest", action="store_true", help="send the morning digest")
    mode.add_argument("--sweep", action="store_true", help="redeliver the outbox only")
    ap.add_argument("--dry", action="store_true", help="with --digest: show what would be sent")
    ap.add_argument("-v", "--verbose", action="store_true", help="log what each step is doing")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)

    try:
        cfg, rt = get_settings(), get_runtime()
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
        else:
            result = run_poll(rt, cfg, now)
    except Exception as e:  # noqa: BLE001  one bad run must exit cleanly, not dump a traceback at a cron
        logging.getLogger("ops.tick").exception("tick failed")
        print(json.dumps({"error": f"{type(e).__name__}: {e}"}), flush=True)
        return 1
    finally:
        for lane in rt.active_lanes().values():
            lane.db.close()

    print(json.dumps(result, default=str, indent=2 if args.verbose else None), flush=True)
    return 1 if _failed(result) else 0


if __name__ == "__main__":
    raise SystemExit(main())

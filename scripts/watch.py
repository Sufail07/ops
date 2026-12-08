"""Drain finished meetings on a loop, so a call that just ended becomes a Notion page by itself.

    python scripts/watch.py                 # every 20 seconds until Ctrl-C
    python scripts/watch.py --every 60
    python scripts/watch.py --once          # one pass, for a cron or a keystroke

This is a stand-in, not the answer. In production the doorbell wakes something the moment a
webhook lands -- a Cloudflare Container, or a hosted worker -- and nothing depends on a laptop
being open. This exists because that something needs a paid plan or a host, and testing should
not have to wait for either.

What it replaces is only the *trigger*. The work is identical: core/meetings/drain.py, the same
function the production path calls, against the same queue the deployed Worker is already filling
with signature-verified events. So a meeting captured this way is not a simulation of the real
thing; it is the real thing, woken by a different alarm clock.

It deliberately does NOT read the notes. That half needs a model, and giving a loop on a laptop an
API key is how a decision gets made by accident. It tells you when notes are waiting instead.
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.followups.hours import WorkingHours  # noqa: E402
from core.meetings.drain import drain_meetings  # noqa: E402
from core.runtime import get_runtime  # noqa: E402
from core.settings import get_settings  # noqa: E402


def _pending_notes(rt, today) -> int:
    """How many meeting notes are waiting for somebody to read them."""
    from core.notion.sync import pending_meeting_notes  # noqa: PLC0415

    try:
        return sum(len(pending_meeting_notes(lane, today)) for lane in rt.active_lanes().values())
    except Exception:  # noqa: BLE001  a Notion blip must not stop the drain loop
        return -1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--every", type=int, default=20, metavar="SECONDS")
    ap.add_argument("--once", action="store_true", help="one pass, then exit")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)

    cfg, rt = get_settings(), get_runtime()
    hours = WorkingHours.from_settings(cfg)
    lanes = ", ".join(rt.active_lanes())
    print(f"watching for finished meetings every {args.every}s  (lanes: {lanes})")
    print("end a call and it will appear in Notion on its own. Ctrl-C to stop.\n")

    seen_notes = 0
    try:
        while True:
            now = datetime.now(timezone.utc)
            today = hours.local_today(now)
            stamp = now.astimezone().strftime("%H:%M:%S")
            try:
                out = drain_meetings(rt, cfg, today)
            except Exception as e:  # noqa: BLE001  the loop outliving one bad pass is the point
                print(f"{stamp}  drain failed: {type(e).__name__}: {e}")
            else:
                if out.get("events") or out.get("failed"):
                    print(f"{stamp}  {out}")
                waiting = _pending_notes(rt, today)
                if waiting > 0 and waiting != seen_notes:
                    print(f"{stamp}  {waiting} note(s) waiting to be read "
                          f"-- `python scripts/tick.py --notes-pending`")
                seen_notes = max(waiting, 0)

            if args.once:
                return 0
            time.sleep(args.every)
    except KeyboardInterrupt:
        print("\nstopped")
        return 0
    finally:
        for lane in rt.active_lanes().values():
            lane.db.close()


if __name__ == "__main__":
    raise SystemExit(main())

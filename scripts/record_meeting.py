"""Send the notetaker into a meeting that is happening now, by URL.

    python scripts/record_meeting.py --lane team --url https://meet.google.com/abc-defg-hij

In production nobody runs this: somebody invites notes@ or founders@ to the event, Recall syncs
that calendar, and core/meetings/schedule.py books the bot. This is the same bot with the same
recording config, addressed directly instead -- for a call that was never in a diary, and for
testing before the calendars are connected.

The lane is still decided before a word is spoken, and still written to meeting_bots in that
lane's own database. The only difference is that you are the one deciding, rather than the address
that was invited. Everything downstream -- the transcript, the Notion page, the approval card --
cannot tell the two apart.

Google Meet keeps unknown participants in the waiting room, so **somebody already in the call has
to admit the bot**. It will sit there until they do, and then leave.
"""
from __future__ import annotations

import argparse
import getpass
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.lane import FOUNDER, TEAM  # noqa: E402
from core.meetings.invite import SUPPORTED, default_title, is_meeting_url, send_notetaker  # noqa: E402
from core.runtime import get_runtime  # noqa: E402
from core.settings import get_settings  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="the meeting link (Meet, Zoom or Teams)")
    ap.add_argument("--lane", choices=(TEAM, FOUNDER), default=TEAM,
                    help="which lane this meeting belongs to (default: team)")
    ap.add_argument("--title", default=None, help="what to call the Notion page")
    args = ap.parse_args(argv)

    cfg = get_settings()
    if not cfg.recall_api_key:
        print("RECALL_API_KEY is not set", file=sys.stderr)
        return 2

    rt = get_runtime()
    lane = rt.lane_for(args.lane)
    if lane is None:
        print(f"the {args.lane} lane is not configured in this process; see core/lane.py",
              file=sys.stderr)
        return 2

    now = datetime.now(timezone.utc)
    title = args.title or default_title(now)
    if not is_meeting_url(args.url):
        print(f"that is not a meeting link I can join; I can join {SUPPORTED}", file=sys.stderr)
        return 2

    # The same call `/notetaker` makes in Slack. Sharing it is the point: a second copy of the Recall
    # request here is how the recording config drifts between the two ways in.
    try:
        res = send_notetaker(cfg, lane, args.url, requested_by=f"cli:{getpass.getuser()}",
                             title=title, now=now)
    finally:
        lane.db.close()
    if not res.ok:
        print(res.text, file=sys.stderr)
        return 1

    print(f"bot {res.bot_id} is joining the {args.lane} meeting as {cfg.meeting_bot_name!r}")
    print(f"  title    : {title}")
    print(f"  provider : {cfg.recall_transcript_provider} ({cfg.recall_transcript_model})")
    print(f"  languages: {', '.join(cfg.meeting_language_hints)}")
    print("\nAdmit it from the waiting room, then talk. When the call ends:")
    print("  python scripts/tick.py --meetings -v        # transcript -> Notion page")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

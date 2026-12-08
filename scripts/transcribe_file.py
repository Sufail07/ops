"""Turn a recording made in a room into a meeting note, without Slack.

    python scripts/transcribe_file.py standup.m4a --lane team --who "Meera,Rahul,Sufail Salim"

In production this arrives by someone dropping the file into a Slack channel, and the channel
decides the lane. That needs the Slack app, `files:read` and a channel mapping, none of which
exist yet -- so this is the same journey with the lane named on the command line instead.

Like scripts/decide.py, it is a doorway rather than a second implementation: the upload, the
diarization settings, the voice-to-name rules and the Notion page all come from the modules the
Slack path uses. Nothing here decides anything those do not.

Why this path exists at all: Recall will not touch it. It transcribes only audio its own bots or
SDK captured and explicitly refuses uploaded media, which is the entire reason Soniox is in this
project. So the credential is ours, and so is the job.

Expect generic speaker labels. One microphone in a room is one mixed stream, so the best any
engine can do is separate voices and number them -- the opposite of the Recall path, where each
participant has their own stream and comes back already named. core/meetings/speakers.py then
recovers names from what the conversation itself reveals, and fails closed: an unresolved voice
still produces its task, with a blank owner the approver is asked about.
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from core.lane import FOUNDER, TEAM  # noqa: E402
from core.meetings import ingest, room  # noqa: E402
from core.meetings.soniox import AUDIO_TYPES, TERMINAL_BAD, TERMINAL_OK  # noqa: E402
from core.meetings.speakers import label_speakers, resolve_speakers  # noqa: E402
from core.meetings.transcript import utterances_from_soniox  # noqa: E402
from core.runtime import get_runtime  # noqa: E402
from core.settings import get_settings  # noqa: E402


def _roster(lane, who: str) -> list:
    """Names on the command line -> the people they refer to, or refuse.

    This bounds the whole problem: speakers.py will never produce a name that is not on this list,
    so an empty or wrong roster means blank owners rather than invented ones. A name that matches
    nobody is an error here, because silently dropping it would look identical to that person
    simply never being identified in the recording.
    """
    people = lane.db.load_people()
    by_name = {p.name.casefold(): p for p in people}
    roster, missing = [], []
    for raw in (n.strip() for n in who.split(",") if n.strip()):
        hit = by_name.get(raw.casefold()) or next(
            (p for p in people if raw.casefold() in (a.casefold() for a in p.aliases)), None)
        (roster.append(hit) if hit else missing.append(raw))
    if missing:
        known = ", ".join(sorted(p.name for p in people))
        raise SystemExit(f"not in the {lane.name} people table: {', '.join(missing)}\nknown: {known}")
    return roster


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("audio", type=Path)
    ap.add_argument("--lane", choices=(TEAM, FOUNDER), default=TEAM)
    ap.add_argument("--who", required=True,
                    help="comma-separated names of everyone in the room; voices are only ever "
                         "matched to these people")
    ap.add_argument("--title", default=None)
    ap.add_argument("--keep-file", action="store_true",
                    help="leave the upload on Soniox (it is deleted once transcribed by default)")
    args = ap.parse_args(argv)

    cfg = get_settings()
    if not cfg.soniox_api_key:
        print("SONIOX_API_KEY is not set.\n"
              "  console.soniox.com -> API keys -> create one with\n"
              "  'Speech-to-text, async -> Write' (leave Full access off), then add it to .env.\n"
              "  This is a different credential from the one in Recall's dashboard: that one is\n"
              "  Recall's to use on calls, this one is ours for files.", file=sys.stderr)
        return 2
    if not args.audio.is_file():
        print(f"no such file: {args.audio}", file=sys.stderr)
        return 2
    kind = args.audio.suffix.lstrip(".").lower()
    if kind not in AUDIO_TYPES:
        print(f"{kind!r} is not audio Soniox accepts ({', '.join(sorted(AUDIO_TYPES))})", file=sys.stderr)
        return 2

    rt = get_runtime()
    lane = rt.lane_for(args.lane)
    if lane is None:
        print(f"the {args.lane} lane is not configured; see core/lane.py", file=sys.stderr)
        return 2

    try:
        roster = _roster(lane, args.who)
        client = room.soniox_client(cfg)
        title = args.title or f"Room recording {datetime.now().strftime('%d %b %H:%M')}"

        print(f"uploading {args.audio.name} ({args.audio.stat().st_size // 1024} KB)...")
        file_id = client.upload(args.audio.name, args.audio.read_bytes())
        # Diarization ON here and deliberately OFF on the Recall path: one mixed stream has no
        # per-participant audio to attribute, so separating voices by sound is all there is.
        tid = client.create_transcription(file_id, cfg.soniox_model,
                                          list(cfg.meeting_language_hints))
        bot_id = f"soniox:{tid}"
        # Recorded before the transcript exists, exactly as a scheduled bot is: the lane is settled
        # before there is any content to settle it by.
        lane.db.record_meeting_bot(bot_id, args.lane, source="soniox", title=title,
                                   roster=[p.name for p in roster])
        lane.db.update_meeting_bot(bot_id, transcript_id=tid)
        print(f"transcribing ({tid})", end="", flush=True)

        for _ in range(240):                      # up to 20 minutes
            status = client.get_transcription(tid).get("status")
            if status == TERMINAL_OK:
                break
            if status == TERMINAL_BAD:
                raise SystemExit("\nSoniox could not transcribe the recording")
            print(".", end="", flush=True)
            time.sleep(5)
        else:
            raise SystemExit("\ngave up waiting; the job is still on Soniox and can be collected later")
        print(" done")

        utterances = utterances_from_soniox(client.get_transcript(tid))
        if not utterances:
            print("the transcript came back empty; no page written", file=sys.stderr)
            return 1
        res = resolve_speakers(utterances, roster)
        page = ingest.create_meeting_page(lane, title, date.today(), label_speakers(utterances, res),
                                          note=room._provenance(res))
        if not args.keep_file:
            client.delete_file(file_id)

        print(f"\n{len(utterances)} utterance(s) from {len({u.speaker for u in utterances})} voice(s)")
        for label, name in sorted(res.names.items()):
            print(f"   {label} = {name}   ({res.basis(label)})")
        for label in sorted(res.unresolved):
            print(f"   {label} = not identified")
        if res.note:
            print(f"   {res.note}")
        print(f"\nnotion: https://notion.so/{page.replace('-', '')}")
        print("then: python scripts/tick.py --notes-pending")
        return 0
    finally:
        lane.db.close()


if __name__ == "__main__":
    raise SystemExit(main())

"""Approve or reject meeting proposals from the terminal, until Slack exists.

    python scripts/decide.py                          # what is waiting, and who may decide it
    python scripts/decide.py --approve --as Sufail    # create the Notion tasks
    python scripts/decide.py --approve --as Sufail --meeting <id> --only t1,t3
    python scripts/decide.py --reject  --as Sufail

This does NOT bypass approval. It calls core.slack.actions.decide_meeting_proposals -- the exact
function the Slack button calls -- so the lane rules, the approver check, the dependency linking
and the rollback on a half-finished batch are all the production ones. The only thing replaced is
the surface the decision arrives on.

That distinction matters: a second code path that creates tasks would be free to drift from the
real one, and the first time anybody noticed would be a founder task in the shared database. There
is one implementation, and this is a different doorway into it.

`--as` names a person who is linked and entitled to decide in that lane. It is recorded as the
approver, exactly as a Slack click would be, so the audit trail stays true.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# ActionResult carries the same text Slack would show, emoji included, and a Windows console is
# cp1252 by default -- printing it unguarded raises UnicodeEncodeError *after* the tasks were
# already created, which reads like a failure that was actually a success.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from core.runtime import get_runtime  # noqa: E402
from core.settings import get_settings  # noqa: E402
from core.slack.actions import decide_meeting_proposals, is_approver  # noqa: E402


def _waiting(rt) -> list[tuple[str, str, list[dict]]]:
    """(lane, meeting_id, rows) for every meeting with undecided proposals."""
    out = []
    for name, lane in rt.active_lanes().items():
        seen: dict[str, list[dict]] = {}
        for r in lane.db._exec("SELECT meeting_id, local_id, payload FROM proposals "
                               "WHERE status = 'Proposed' ORDER BY meeting_id, local_id"):
            seen.setdefault(r["meeting_id"], []).append(r)
        out += [(name, mid, rows) for mid, rows in seen.items()]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--as", dest="who", help="the person deciding (their name)")
    ap.add_argument("--meeting", help="meeting id; default is every meeting with proposals waiting")
    ap.add_argument("--only", help="comma-separated local ids (t1,t3); default is all of them")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--approve", action="store_true", help="create the Notion tasks")
    mode.add_argument("--reject", action="store_true")
    args = ap.parse_args(argv)

    cfg, rt = get_settings(), get_runtime()
    waiting = _waiting(rt)
    if not waiting:
        print("nothing is waiting to be decided")
        return 0

    if not (args.approve or args.reject):
        for lane_name, mid, rows in waiting:
            print(f"\n{lane_name}  {mid}   {len(rows)} proposal(s)")
            for r in rows:
                p = r["payload"]
                flags = "; ".join(p.get("needs_attention", []))
                print(f"   {r['local_id']}  {p['title']}")
                print(f"       owner={p.get('owner') or '(unassigned)'}  due={p.get('due') or '-'}"
                      f"  deps={p.get('depends_on') or []}")
                if flags:
                    print(f"       needs attention: {flags}")
        print("\nwho may decide:")
        for lane_name, lane in rt.active_lanes().items():
            people = lane.db.load_people()
            for p in people:
                if p.slack_user_id and is_approver(p, people, lane):
                    print(f"   --as {p.name!r}  ({lane_name})")
        print("\nthen: python scripts/decide.py --approve --as <name>")
        return 0

    if not args.who:
        print("--as is required: a decision has to be recorded against somebody", file=sys.stderr)
        return 2

    # Resolve the name to the Slack id the real function identifies people by, so the approver
    # recorded on the proposal is a real linked person rather than a placeholder.
    uid = None
    for lane in rt.active_lanes().values():
        hit = next((p for p in lane.db.load_people()
                    if p.name.casefold() == args.who.casefold() and p.slack_user_id), None)
        if hit:
            uid = hit.slack_user_id
            break
    if not uid:
        print(f"no linked person called {args.who!r}; run without --approve to see who can decide",
              file=sys.stderr)
        return 2

    only = args.only.split(",") if args.only else None
    targets = [(m, rows) for _, m, rows in waiting if not args.meeting or m == args.meeting]
    if not targets:
        print(f"no proposals waiting for meeting {args.meeting}", file=sys.stderr)
        return 2

    failures = 0
    for mid, rows in targets:
        res = decide_meeting_proposals(rt, cfg, uid, mid, only, approve=args.approve)
        print(f"{mid}  ({len(rows)} waiting)  ->  {res.text}")
        if not res.ok:
            failures += 1
        for local_id, page in (res.data or {}).get("created", {}).items():
            print(f"     {local_id} -> https://notion.so/{page.replace('-', '')}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

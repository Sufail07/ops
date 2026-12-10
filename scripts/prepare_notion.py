"""Add the columns and status options approval-in-Notion needs. Idempotent; safe to re-run.

    python scripts/prepare_notion.py [--lane team] [--dry]

What it adds to the lane's Tasks database:

  Status: Draft       a task is created here and waits for a person
  Status: Rejected    discarded, and NOT the same as Archived -- status_map sends Archived to
                      `done`, so rejecting by archiving would report the work as finished
  Owner (text)        the spoken owner name when that person is not a Notion user

Nothing here is destructive: existing options and properties are left exactly as they are, and a
name that is already present is reported and skipped.

ONE THING THIS CANNOT DO. The default view that hides Draft from the board has to be set by a
person -- Notion's public API cannot create or edit views. Without it every draft is visible in
the main Tasks list alongside real work.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.lane import FOUNDER, TEAM  # noqa: E402
from core.notion import mapping as m  # noqa: E402
from core.runtime import get_runtime  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lane", choices=(TEAM, FOUNDER), default=TEAM)
    ap.add_argument("--dry", action="store_true", help="say what would change, change nothing")
    args = ap.parse_args(argv)

    sys.stdout.reconfigure(encoding="utf-8")
    lane = get_runtime().lane_for(args.lane)
    if lane is None:
        print(f"the {args.lane} lane is not configured", file=sys.stderr)
        return 2

    ds = lane.notion.get_data_source(lane.tasks_ds)
    props = ds["properties"]
    changes: dict = {}

    # ----- status options -------------------------------------------------------------------
    status_prop = props.get(m.T_STATUS)
    if not status_prop or status_prop["type"] != "status":
        print(f"'{m.T_STATUS}' is not a status property in this database", file=sys.stderr)
        return 2
    have = {o["name"].strip().lower(): o["name"] for o in status_prop["status"]["options"]}
    wanted = [(m.STATUS_DRAFT, "gray"), (m.STATUS_REJECTED, "red")]
    missing = [(n, c) for n, c in wanted if n and n.strip().lower() not in have]
    for n, _ in wanted:
        if n and n.strip().lower() in have:
            print(f"  status {n!r:12} already there")
    if missing:
        changes[m.T_STATUS] = {"status": {"options": [*status_prop["status"]["options"],
                                                      *({"name": n, "color": c} for n, c in missing)]}}

    # ----- the owner-name fallback ----------------------------------------------------------
    if m.T_OWNER_TEXT:
        if m.T_OWNER_TEXT in props:
            print(f"  column {m.T_OWNER_TEXT!r} already there")
        else:
            changes[m.T_OWNER_TEXT] = {"rich_text": {}}

    if not changes:
        print("nothing to do; this database is already prepared")
        return 0

    for name in changes:
        print(f"  will add: {name!r}" + (f" -> {[n for n, _ in missing]}" if name == m.T_STATUS else ""))
    if args.dry:
        print("(dry run; nothing changed)")
        return 0

    after = lane.notion.update_data_source(lane.tasks_ds, changes)

    st = after["properties"][m.T_STATUS]["status"]
    by_id = {o["id"]: o["name"] for o in st["options"]}
    print("\nstatus groups now:")
    for g in st.get("groups", []):
        print(f"  {g['name']!r:14} -> {[by_id.get(i) for i in g['option_ids']]}")
    print("\nIf Rejected landed outside the Complete group, drag it there in Notion. Grouping is")
    print("cosmetic -- the engine matches on the NAME, via ignored_statuses in the config.")
    print("\nStill to do by hand: filter Draft out of the board's default view.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

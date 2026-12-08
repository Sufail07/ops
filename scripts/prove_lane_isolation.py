"""Prove the team lane cannot reach founder data. Run before any real founder meeting is recorded.

The founder lane (core/lane.py) is built on a claim that cannot be verified by reading code: that
Notion itself refuses the team key on founder pages. Notion has no row-level permissions, so the
boundary is entirely "which integration was added to which database" -- a checkbox in a UI, set by
a human, easy to get wrong and invisible once wrong.

So this asserts the boundary from the outside:

  1. The team key cannot READ any founder data source.
  2. The team key cannot WRITE to one either (read access and write access are granted separately).
  3. The founder key CAN reach them, so a pass does not merely mean "both keys are broken".
  4. The founder key cannot reach the team's databases, so the split is not one-way.
  5. The two lanes point at different Postgres databases.
  6. `--lane founder` builds only the founder lane, so the reading step holds one key and not two.
  7. Nothing that assigns a meeting to a lane -- a notetaker calendar, an upload channel, a
     recordings space -- is shared between the two, or answers for something unmapped.

Checks 6 and 7 are the process boundary rather than the vendor one, and it is here rather than only in the
test suite because it depends on this machine's configuration: the tests prove the code narrows
correctly, this proves that what it narrows to is the lane you think it is.

A failure here is not a test failure, it is a live misconfiguration. Re-run it whenever the Notion
connections change.

    python scripts/prove_lane_isolation.py
"""
from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.notion.client import NotionClient, NotionError  # noqa: E402
from core.settings import get_settings  # noqa: E402

OK, BAD = "  PASS", "  FAIL"


def _refused(fn, *a) -> tuple[bool, str]:
    """True when Notion refused. A refusal must come from Notion, not from our own code declining."""
    try:
        fn(*a)
    except NotionError as e:
        msg = str(e)
        if "-> 40" in msg:                      # 400/401/403/404: not shared with this integration
            return True, msg.split(":")[0]
        return False, f"error, but not a refusal: {msg[:120]}"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__} (not a Notion refusal): {e}"
    return False, "SUCCEEDED -- the key can reach this data source"


def main() -> int:
    s = get_settings()
    if not s.founder_configured:
        print("founder lane is not configured; nothing to prove. Set the NOTION_FOUNDER_* settings "
              "and FOUNDER_SLACK_IDS first.", file=sys.stderr)
        return 2

    team, founder = NotionClient(s.notion_pat), NotionClient(s.notion_founder_pat)
    team_ds = {"Tasks": s.notion_tasks_ds, "Projects": s.notion_projects_ds, "Meetings": s.notion_meetings_ds}
    founder_ds = {"Founder Tasks": s.notion_founder_tasks_ds, "Founder Projects": s.notion_founder_projects_ds,
                  "Founder Meetings": s.notion_founder_meetings_ds}
    failures: list[str] = []

    def check(label: str, passed: bool, detail: str) -> None:
        print(f"{OK if passed else BAD}  {label}: {detail}")
        if not passed:
            failures.append(label)

    print("\n1. the TEAM key must be refused by every founder data source")
    for name, ds in founder_ds.items():
        refused, detail = _refused(team.query_all, ds)
        check(f"team reads {name}", refused, detail)
        refused, detail = _refused(team.update_data_source, ds, {})
        check(f"team writes {name}", refused, detail)

    print("\n2. the FOUNDER key must actually work (otherwise the above proves nothing)")
    for name, ds in founder_ds.items():
        try:
            founder.get_data_source(ds)
            check(f"founder reads {name}", True, "reachable")
        except Exception as e:  # noqa: BLE001
            check(f"founder reads {name}", False, f"{type(e).__name__}: {e}")

    print("\n3. the FOUNDER key must be refused by the team's data sources")
    for name, ds in team_ds.items():
        refused, detail = _refused(founder.query_all, ds)
        check(f"founder reads {name}", refused, detail)

    print("\n4. the two lanes must be different Postgres databases")
    t, f = urlparse(s.direct_url), urlparse(s.founder_direct_url)
    same = (t.hostname, t.path) == (f.hostname, f.path)
    check("separate databases", not same, f"{t.path.lstrip('/')} vs {f.path.lstrip('/')}")

    print("\n5. --lane founder must build the founder lane and nothing else")
    # get_runtime caches, so only one scoping can be built per process; the founder one is the
    # direction that matters, because that is how the reading step runs.
    from core.lane import FOUNDER, TEAM          # noqa: PLC0415  (kept out of the import block above
    from core.runtime import get_runtime         # noqa: PLC0415   so checks 1-4 run without a database)
    try:
        lanes = set(get_runtime(FOUNDER).lanes)
        check("only the founder lane is built", lanes == {FOUNDER}, f"built: {sorted(lanes) or 'nothing'}")
        check("no team lane in a founder run", TEAM not in lanes,
              "the team key and pool were never created" if TEAM not in lanes
              else "THE TEAM LANE WAS BUILT TOO")
    except Exception as e:  # noqa: BLE001  a failure to build is itself the answer
        check("only the founder lane is built", False, f"{type(e).__name__}: {e}")

    print("\n6. a meeting must not be able to be filed into the wrong lane")
    # The calendar that was invited and the channel a recording landed in are the only two things
    # that assign a lane. Both must refuse to answer for anything they were not told about.
    check("an unmapped calendar has no lane", s.lane_for_calendar("some-other-calendar") is None,
          "a calendar nobody mapped is skipped, not treated as team")
    check("the two notetaker calendars are different",
          not (s.recall_team_calendar_id and s.recall_team_calendar_id == s.recall_founder_calendar_id),
          "one calendar for both lanes would put founder meetings in the shared workspace")
    check("an unmapped channel has no lane", s.lane_for_upload_channel("C-SOMETHING") is None,
          "a recording dropped anywhere else is ignored")
    overlap = set(s.meeting_upload_channels) & set(s.founder_meeting_upload_channels)
    check("no channel feeds both lanes", not overlap, f"shared: {sorted(overlap) or 'none'}")
    check("the founder recordings board is not the shared one",
          not (s.playbook_founder_board and s.playbook_founder_board == s.playbook_team_board),
          "founder audio leaks as badly as a founder task")

    if failures:
        print(f"\n{len(failures)} CHECK(S) FAILED -- do not record a founder meeting until these pass:")
        for f_ in failures:
            print(f"  - {f_}")
        return 1
    print("\nAll checks passed. The team lane cannot reach founder data.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

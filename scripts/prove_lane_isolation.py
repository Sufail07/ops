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

    if failures:
        print(f"\n{len(failures)} CHECK(S) FAILED -- do not record a founder meeting until these pass:")
        for f_ in failures:
            print(f"  - {f_}")
        return 1
    print("\nAll checks passed. The team lane cannot reach founder data.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

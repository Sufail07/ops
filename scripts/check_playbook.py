"""Probe Playbook, and list the boards so the two lanes can be pointed at the right ones.

    python scripts/check_playbook.py            # who am I, which org, which boards
    python scripts/check_playbook.py --upload   # actually create one probe asset in the team board

Playbook's routes are org-scoped and assets are created from a URL rather than uploaded as
multipart -- both discovered by probing, because neither is in the public docs. This script is how
that stays true: if any of it changes, this says so before a real meeting does.

It also checks the thing that matters more than any of it -- that the founder board is not the
shared one. If it is, founder recordings must not be filed at all until it isn't.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.meetings import playbook  # noqa: E402
from core.settings import get_settings  # noqa: E402

# A tiny public image, so --upload exercises the real path without uploading anything meaningful.
PROBE_URL = "https://upload.wikimedia.org/wikipedia/commons/thumb/a/a9/Example.jpg/320px-Example.jpg"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--upload", action="store_true",
                    help="create one probe asset in the team board (leaves a real file behind)")
    args = ap.parse_args(argv)

    cfg = get_settings()
    if not cfg.playbook_api_token:
        print("PLAYBOOK_API_TOKEN is not set", file=sys.stderr)
        return 2

    ok = True
    orgs = playbook.organizations(cfg)
    print("organizations:")
    for o in orgs:
        print(f"  slug={o.get('slug')!r}  plan={o.get('plan')}  name={o.get('name')!r}")
    if not cfg.playbook_org:
        slug = orgs[0].get("slug") if orgs else None
        print(f"\nPLAYBOOK_ORG is not set. Add to .env:\n  PLAYBOOK_ORG={slug}\n")
        return 1

    print(f"\nboards in {cfg.playbook_org}:")
    for b in playbook.boards(cfg):
        print(f"  id={b.get('id')}  {b.get('title')!r}")

    print(f"\nteam board    {cfg.playbook_team_board or '(unset)'}")
    print(f"founder board {cfg.playbook_founder_board or '(unset)'}")

    if not cfg.playbook_founder_board:
        print("\nNo founder board configured. Founder recordings will not be filed anywhere, which\n"
              "is the correct behaviour -- falling back to the shared board would be the worst\n"
              "thing this integration could do.")
    elif cfg.playbook_founder_board == cfg.playbook_team_board:
        print("\nREFUSE: the founder board and the team board are the same. Founder recordings\n"
              "would be filed where the whole team can reach them.")
        ok = False

    if args.upload:
        if not cfg.playbook_team_board:
            print("\nno PLAYBOOK_TEAM_BOARD set; nothing to upload into")
            return 1
        try:
            ref = playbook.create_asset(cfg, cfg.playbook_team_board, PROBE_URL, "ops-brain probe")
            print(f"\nupload ok -> {ref or '(no reference returned)'}")
            print("  Delete it from the board when you are done looking at it.")
        except playbook.PlaybookError as e:
            print(f"\nupload FAILED: {e}")
            ok = False

    print("\nok" if ok else "\nnot ready")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

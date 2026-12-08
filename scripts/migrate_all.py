"""Run Alembic against every configured lane's database.

Two lanes means two Postgres databases (core/lane.py), and a migration applied to one but not the
other is a silent inconsistency: the founder lane would keep running against an old schema until
something failed at an unrelated moment. Nothing else is allowed to migrate a lane, so this script
is the only correct way to upgrade.

    python scripts/migrate_all.py            # upgrade every lane to head
    python scripts/migrate_all.py current    # show where each lane is

Exits non-zero if any lane fails, and does not stop at the first failure -- a half-migrated estate
should be reported in full, not one database at a time.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from core.settings import ROOT, get_settings  # noqa: E402


def _targets(s) -> list[tuple[str, str, str]]:
    out = [("team", s.database_url, s.direct_url)]
    if s.founder_database_url:
        out.append(("founder", s.founder_database_url, s.founder_direct_url))
    return out


def main(action: str = "upgrade") -> int:
    s = get_settings()
    targets = _targets(s)
    if len(targets) == 1:
        print("note: no founder lane configured (FOUNDER_DATABASE_URL unset); migrating the team lane only")

    saved = {k: os.environ.get(k) for k in ("DATABASE_URL", "DATABASE_URL_UNPOOLED")}
    failed: list[str] = []
    try:
        for name, pooled, direct in targets:
            host = urlparse(direct).hostname          # never print credentials
            print(f"\n=== {name}: {host} ===", flush=True)
            os.environ["DATABASE_URL"], os.environ["DATABASE_URL_UNPOOLED"] = pooled, direct
            cfg = Config(str(ROOT / "alembic.ini"))
            try:
                if action == "current":
                    command.current(cfg, verbose=True)
                else:
                    command.upgrade(cfg, "head")
            except Exception as e:  # noqa: BLE001  report every lane, then fail
                print(f"FAILED ({type(e).__name__}): {e}", file=sys.stderr)
                failed.append(name)
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    if failed:
        print(f"\n{len(failed)} lane(s) failed: {', '.join(failed)}", file=sys.stderr)
        return 1
    print(f"\nok: {len(targets)} lane(s) at head" if action != "current" else "\nok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "upgrade"))

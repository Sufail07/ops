"""Connect one notetaker mailbox's calendar to Recall. Run once per lane.

    python scripts/connect_calendar.py --lane team       # sign in as notes@justsortd.com
    python scripts/connect_calendar.py --lane founder    # sign in as founders@justsortd.com

Recall's own guide describes a multi-tenant flow: a hosted OAuth page, a redirect your users land
on, a refresh token captured per customer. None of that applies here. There are exactly two
accounts and both are ours, so this does the authorization-code flow against a loopback address on
this machine, takes the refresh token once, hands it to Recall, and exits. No public page is ever
needed, and no OAuth plumbing has to live in the running system.

Two things will waste an afternoon if they are skipped:

  * **Publish the OAuth consent screen** (or mark it Internal). A client left in "testing" issues
    refresh tokens that expire after seven days, and the only symptom is that meetings quietly stop
    being recorded a week after everything worked.
  * **Sign in as the notetaker mailbox**, not as yourself. Recall syncs the *primary* calendar of
    whichever account authorizes, so signing in as the wrong person wires the wrong diary -- and on
    the founder lane that means founder meetings going to the team workspace.

Scopes requested: calendar.events.readonly and userinfo.email. Nothing can be written to a diary
with either of them.
"""
from __future__ import annotations

import argparse
import http.server
import secrets
import sys
import threading
import urllib.parse
import webbrowser
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.lane import FOUNDER, TEAM  # noqa: E402
from core.meetings.recall import RecallClient  # noqa: E402
from core.settings import get_settings  # noqa: E402

AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"  # noqa: S105  an endpoint, not a credential
SCOPES = "https://www.googleapis.com/auth/calendar.events.readonly openid email"
PORT = 8765
REDIRECT = f"http://127.0.0.1:{PORT}/oauth"


def _capture_code(state: str) -> str:
    """Serve exactly one request: the redirect Google sends the browser to."""
    got: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            ok = got.get("state") == state and "code" in got
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h3>Done. You can close this tab.</h3>" if ok
                             else b"<h3>That did not work. Check the terminal.</h3>")

        def log_message(self, *_: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()

    params = {"client_id": CLIENT_ID, "redirect_uri": REDIRECT, "response_type": "code",
              "scope": SCOPES, "access_type": "offline", "prompt": "consent", "state": state}
    url = f"{AUTH}?{urllib.parse.urlencode(params)}"
    print(f"\nSign in as the notetaker mailbox for this lane:\n  {url}\n")
    webbrowser.open(url)
    for _ in range(600):                      # five minutes, then give up
        if got:
            break
        threading.Event().wait(0.5)
    if got.get("state") != state:
        raise SystemExit("the redirect did not carry our state value; start again")
    if "code" not in got:
        raise SystemExit(f"Google refused: {got.get('error', 'no code returned')}")
    return got["code"]


def main(argv: list[str] | None = None) -> int:
    global CLIENT_ID
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lane", choices=(TEAM, FOUNDER), required=True)
    ap.add_argument("--client-id", required=True, help="Google OAuth client id")
    ap.add_argument("--client-secret", required=True)
    args = ap.parse_args(argv)
    CLIENT_ID = args.client_id

    cfg = get_settings()
    if not cfg.recall_api_key:
        print("RECALL_API_KEY is not set", file=sys.stderr)
        return 2

    code = _capture_code(secrets.token_urlsafe(16))
    tokens = httpx.post(TOKEN, data={"code": code, "client_id": args.client_id,
                                     "client_secret": args.client_secret,
                                     "redirect_uri": REDIRECT,
                                     "grant_type": "authorization_code"}, timeout=30).json()
    refresh = tokens.get("refresh_token")
    if not refresh:
        # Google only returns a refresh token on the first consent, which is why prompt=consent is
        # forced above. Seeing this usually means that was dropped.
        print(f"Google returned no refresh token: {tokens}", file=sys.stderr)
        return 1

    calendar = RecallClient(cfg.recall_api_key, cfg.recall_region).create_calendar(
        "google_calendar", args.client_id, args.client_secret, refresh)

    var = "RECALL_FOUNDER_CALENDAR_ID" if args.lane == FOUNDER else "RECALL_TEAM_CALENDAR_ID"
    print(f"\nConnected the {args.lane} calendar ({calendar.get('platform_email', 'unknown account')}).")
    print(f"Check that address is the {args.lane} notetaker before going further.\n")
    print(f"Add to .env:\n  {var}={calendar['id']}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

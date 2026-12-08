"""Answer one question and exit cleanly either way: can this container reach Postgres on 5432?

Reports the failure rather than raising, because "it crashed" and "the port is blocked" look the
same from outside and only one of them means the architecture is wrong.
"""
import json
import os
import socket
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse


def probe() -> dict:
    url = os.environ.get("DATABASE_URL")
    if not url:
        return {"ok": False, "stage": "config", "error": "DATABASE_URL is not set"}

    host = urlparse(url).hostname or ""
    out: dict = {"host": host}

    # Split DNS from TCP from Postgres: each failing means something different.
    try:
        t = time.monotonic()
        ips = sorted({a[4][0] for a in socket.getaddrinfo(host, 5432, proto=socket.IPPROTO_TCP)})
        out["dns"] = {"ok": True, "ips": ips, "ms": int((time.monotonic() - t) * 1000)}
    except Exception as e:
        return {**out, "ok": False, "stage": "dns", "error": f"{type(e).__name__}: {e}"}

    try:
        t = time.monotonic()
        with socket.create_connection((host, 5432), timeout=10):
            out["tcp_5432"] = {"ok": True, "ms": int((time.monotonic() - t) * 1000)}
    except Exception as e:
        return {**out, "ok": False, "stage": "tcp", "error": f"{type(e).__name__}: {e}"}

    try:
        import psycopg
        t = time.monotonic()
        with psycopg.connect(url, connect_timeout=15) as c:
            ver = c.execute("SELECT version()").fetchone()[0]
        out["postgres"] = {"ok": True, "ms": int((time.monotonic() - t) * 1000),
                           "server": ver.split(",")[0]}
    except Exception as e:
        return {**out, "ok": False, "stage": "postgres", "error": f"{type(e).__name__}: {e}"}

    return {**out, "ok": True}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        body = json.dumps(probe(), indent=2).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: object) -> None:
        pass


if __name__ == "__main__":
    print("probe listening on 8080", flush=True)
    HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()

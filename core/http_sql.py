"""Postgres over HTTPS, for processes that are not allowed to open a socket.

Neon exposes SQL over HTTP as well as the wire protocol. Normally that is an implementation detail
of their JavaScript driver -- it is why edge/slack-doorbell can reach the database at all, since a
Cloudflare Worker cannot open a TCP connection either. This is the same endpoint, from Python.

It exists because the Claude routine that reads meeting notes runs in a sandbox whose egress only
carries HTTP. A connection to port 5432 there is accepted and then closed, identically on a
restricted and an unrestricted network, so no allowlist entry fixes it: the path cannot carry the
Postgres wire protocol at all.

This is deliberately NOT a general replacement for psycopg. Three things do not survive a stateless
connection, and all three are load-bearing where they are used:

    advisory locks        two polls running at once would double-send every alert
    FOR UPDATE SKIP LOCKED  the outbox claims rows with it; without it, two drains send twice
    pipelining            an optimisation, not a guarantee -- the only one safely lost

So core/db.py uses this for reads and for batched writes, and keeps psycopg wherever a real socket
exists. A process that cannot open one is also a process that must not be running the poll.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID
from typing import Any, Sequence
from urllib.parse import urlparse

import httpx

# psycopg writes %s, or %(name)s when the parameters are a dict; the HTTP endpoint takes
# Postgres' own $1, $2. A literal %% is an escaped percent in psycopg and must survive as one.
#
# The named form is why the hourly sweep died with 42601 "syntax error at or near %": it was not
# matched here, so the % reached Postgres untouched.
_PLACEHOLDER = re.compile(r"%%|%s|%\(([A-Za-z_][A-Za-z0-9_]*)\)s")


class HttpSqlError(RuntimeError):
    pass


def to_positional(sql: str) -> tuple[str, list[str] | None]:
    """psycopg placeholders -> Postgres ones, plus the names if they were named.

        WHERE a = %s AND b = %s          -> ($1, $2), None
        VALUES (%(x)s, %(y)s)            -> ($1, $2), ["x", "y"]

    The second element is how a dict of parameters becomes an ordered list: a name used twice is
    bound twice, because $1 and $3 are separate parameters to Postgres even when they carry the
    same value.
    """
    n = 0
    order: list[str] = []

    def sub(m: re.Match[str]) -> str:
        nonlocal n
        if m.group(0) == "%%":
            return "%"
        n += 1
        if m.group(1) is not None:
            order.append(m.group(1))
        return f"${n}"

    out = _PLACEHOLDER.sub(sub, sql)
    if order and len(order) != n:
        # psycopg refuses this too, and for the same reason: there is no sane way to decide which
        # value belongs to which slot, and guessing would bind the wrong one silently.
        raise HttpSqlError("cannot mix %s and %(name)s placeholders in one statement")
    return out, (order or None)


def bind(params: Any, order: list[str] | None) -> list[Any]:
    """Parameters -> the positional list the endpoint wants, adapted for JSON."""
    if order is not None:
        if not hasattr(params, "get"):
            raise HttpSqlError("named placeholders need a mapping of parameters")
        return [adapt(params[name]) for name in order]
    return [adapt(p) for p in (params or [])]


def adapt(value: Any) -> Any:
    """Python -> something the JSON body can carry, matching what psycopg would have sent.

    psycopg adapts types on the wire; over HTTP everything goes through JSON, so the few types this
    codebase actually binds are converted here. Anything unrecognised is passed through rather than
    guessed at -- a silent str() of an object would store something plausible and wrong.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    # psycopg.types.json.Jsonb and friends wrap the object in .obj
    obj = getattr(value, "obj", None)
    if obj is not None or type(value).__name__ in ("Jsonb", "Json"):
        return json.dumps(obj if obj is not None else value, default=str)
    if isinstance(value, (list, tuple, set, frozenset)):
        return [adapt(v) for v in value]
    if isinstance(value, dict):
        return json.dumps(value, default=str)
    return value


# Postgres type OIDs whose JSON form is a string but whose psycopg form is not. Everything else
# the endpoint already types correctly -- ints arrive as ints, jsonb as a dict -- so only these
# need converting. Getting it wrong is the dangerous kind of wrong: `row["starts_at"].date()`
# raises on a str, but a date compared against a str silently never matches.
_TIMESTAMPTZ, _TIMESTAMP, _DATE, _NUMERIC, _UUID = 1184, 1114, 1082, 1700, 2950

# Not converted, and deliberately: interval (1186) arrives as "01:23:45" and only outbox_stats
# reads one, which no HTTP-transport caller runs. Converting it would mean parsing Postgres'
# interval grammar for a single admin endpoint. If that changes, it belongs here rather than at
# the call site.


def _convert(value: Any, oid: int) -> Any:
    if value is None or not isinstance(value, str):
        return value
    try:
        if oid in (_TIMESTAMPTZ, _TIMESTAMP):
            # Postgres renders the offset as +00, which fromisoformat rejects before 3.11
            v = value.replace(" ", "T")
            if v.endswith("+00") or v.endswith("-00"):
                v = v[:-3] + "+00:00"
            return datetime.fromisoformat(v)
        if oid == _DATE:
            return date.fromisoformat(value)
        if oid == _NUMERIC:
            return Decimal(value)
        if oid == _UUID:
            return UUID(value)
    except ValueError:
        return value      # an unexpected shape is better returned raw than turned into a wrong date
    return value


def _typed(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Rows with the few string-encoded types converted back to what psycopg would have given."""
    oids = {f["name"]: f["dataTypeID"] for f in payload.get("fields") or []}
    return [{k: _convert(v, oids.get(k, 0)) for k, v in row.items()} for row in payload.get("rows") or []]


class HttpSql:
    """One Neon database, addressed over HTTPS."""

    def __init__(self, url: str, timeout: float = 30.0, http: httpx.Client | None = None):
        host = urlparse(url).hostname
        if not host or not host.endswith(".neon.tech"):
            raise HttpSqlError(f"not a Neon host, so SQL over HTTP is unavailable: {host}")
        self.endpoint = f"https://{host}/sql"
        # The connection string is the credential; it travels in a header, never in the body or a url.
        self.headers = {"Neon-Connection-String": url}
        self.http = http or httpx.Client(timeout=timeout)

    def close(self) -> None:
        self.http.close()

    def _post(self, body: Any, headers: dict[str, str] | None = None) -> dict[str, Any]:
        r = self.http.post(self.endpoint, headers={**self.headers, **(headers or {})}, json=body)
        if r.status_code >= 400:
            # The body carries Postgres' own message; surfacing it is the difference between
            # "400" and "column X does not exist".
            try:
                err = r.json()
                raise HttpSqlError(f"{err.get('code') or r.status_code}: {err.get('message')}")
            except (ValueError, KeyError):
                raise HttpSqlError(f"{r.status_code}: {r.text[:300]}") from None
        return r.json()

    def execute(self, sql: str, params: Sequence[Any] | None = None) -> list[dict[str, Any]]:
        q, order = to_positional(sql)
        return _typed(self._post({"query": q, "params": bind(params, order)}))

    def batch(self, queries: list[tuple[str, Sequence[Any] | None]],
              isolation: str = "ReadCommitted") -> list[list[dict[str, Any]]]:
        """Several statements in ONE request, inside one transaction.

        This is what keeps record_extraction atomic: the proposals and the 'meeting.extracted'
        marker commit together or not at all. Without it a crash between them would leave a meeting
        marked read with nothing to show for it, and it would never be offered to a reader again.
        """
        if not queries:
            return []
        body = {"queries": [{"query": (qo := to_positional(sql))[0], "params": bind(params, qo[1])}
                            for sql, params in queries]}
        res = self._post(body, {"Neon-Batch-Isolation-Level": isolation})
        return [_typed(r) for r in res.get("results", [])]

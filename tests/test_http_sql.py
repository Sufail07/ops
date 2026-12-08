"""SQL over HTTPS must return what psycopg returns, or it is worse than not working.

A transport that fails loudly is a bad afternoon. A transport that returns a date as a string, or
a jsonb as text, is a silent corruption: `row["starts_at"].date()` raises, but a str compared
against a date simply never matches, and the system quietly decides nothing is due.

So these tests do not check that HTTP "works". They check that both transports give the same
answer for the queries the reading step actually runs, against the same database.
"""
from datetime import date, datetime

import pytest

from core.db import Database
from core.http_sql import HttpSql, adapt, to_positional
from core.settings import get_settings


# ----- the translation, which needs no database ---------------------------------------------------
def test_psycopg_placeholders_become_positional_ones():
    assert to_positional("SELECT * FROM t WHERE a=%s AND b=%s") == "SELECT * FROM t WHERE a=$1 AND b=$2"


def test_an_escaped_percent_survives_as_a_percent():
    """`LIKE 'slip:%%'` appears in core/db.py. Turned into a parameter it would match nothing, and
    the proposals it is meant to exclude would silently come back."""
    assert to_positional("WHERE meeting_id NOT LIKE 'slip:%%' AND id=%s") == \
        "WHERE meeting_id NOT LIKE 'slip:%' AND id=$1"


def test_values_are_adapted_the_way_psycopg_would_send_them():
    from psycopg.types.json import Jsonb

    assert adapt(date(2026, 12, 8)) == "2026-12-08"
    assert adapt(datetime(2026, 12, 8, 9, 30)) == "2026-12-08T09:30:00"
    assert adapt(Jsonb({"a": 1})) == '{"a": 1}'
    assert adapt(["x", "y"]) == ["x", "y"]
    assert adapt(None) is None and adapt(7) == 7 and adapt(True) is True


def test_a_non_neon_url_is_refused_rather_than_attempted():
    """The endpoint is Neon's. Pointing this at any other Postgres would build a url that 404s on
    every query, which is a far more confusing failure than refusing up front."""
    with pytest.raises(Exception, match="not a Neon host"):
        HttpSql("postgresql://user:pw@localhost:5432/db")


# ----- the part that needs the real thing ---------------------------------------------------------
@pytest.fixture(scope="module")
def both(test_db_url):
    """The same database, reached two ways."""
    sock = Database(test_db_url, transport="socket")
    http = Database(test_db_url, transport="http")
    yield sock, http
    sock.close()
    http.close()


def test_the_two_transports_agree_on_the_reading_step(both, db):
    """load_extraction_state is three SELECTs the routine runs before it reads anything. Over a
    socket they are pipelined; over HTTP they are one transactional batch. Same answer either way
    or the routine is reading a different world from the one the poll writes."""
    sock, http = both
    assert sock.load_extraction_state() == http.load_extraction_state()


def test_types_survive_the_round_trip(both, db):
    """The failure this is really about: Neon's JSON renders a timestamp as a string. Code that
    calls .date() on it raises; code that compares it to a date just never matches."""
    sock, http = both
    sock._exec("INSERT INTO meeting_bots(bot_id, lane, source, starts_at, roster) "
               "VALUES (%s,%s,%s,%s,%s)",
               ("bot-http", "team", "recall", datetime(2026, 12, 8, 9, 30), __import__("psycopg").types.json.Jsonb(["a"])))
    q = "SELECT bot_id, lane, starts_at, created_at, roster FROM meeting_bots WHERE bot_id=%s"
    a, b = sock._exec(q, ("bot-http",))[0], http._exec(q, ("bot-http",))[0]
    assert a == b
    assert isinstance(b["starts_at"], datetime) and isinstance(b["created_at"], datetime)
    assert b["roster"] == ["a"]          # jsonb, not a string of JSON


def test_a_batched_write_is_atomic_over_http(both, db):
    """record_extraction depends on this: the proposals and the 'meeting.extracted' marker commit
    together, or a meeting is marked read with nothing to show and is never offered again."""
    sock, http = both
    with pytest.raises(Exception):
        http._write_batch([
            ("INSERT INTO goals(id, name, weight) VALUES (%s,%s,%s)", [("g-http", "fine", 3)]),
            ("INSERT INTO goals(id, name, weight) VALUES (%s,%s,%s)", [("g-http", "duplicate", 3)]),
        ])
    assert sock._exec("SELECT 1 FROM goals WHERE id='g-http'") == [], "the first insert should have rolled back"


def test_an_extraction_saved_over_http_reads_back_the_same(both, db):
    from psycopg.types.json import Jsonb

    sock, http = both
    payload = {"local_id": "t1", "title": "Ship it", "due": "2026-12-20", "depends_on": []}
    http._write_batch([
        ("INSERT INTO proposals(meeting_id, local_id, payload) VALUES (%s,%s,%s)",
         [("mtg-http", "t1", Jsonb(payload))]),
        ("INSERT INTO events(kind, entity, payload, actor) VALUES (%s,%s,%s,%s)",
         [("meeting.extracted", "mtg-http", Jsonb({"proposals": 1}), "extractor")]),
    ])
    assert sock.get_proposals("mtg-http") == http.get_proposals("mtg-http")
    assert http.get_proposals("mtg-http")[0]["payload"] == payload
    assert "mtg-http" in sock.load_extraction_state()[2]


# ----- the guarantees HTTP cannot keep -------------------------------------------------------------
def test_an_advisory_lock_over_http_refuses_instead_of_pretending(both, db):
    """try_lock stops two polls double-alerting. A stateless connection cannot hold one, and
    quietly returning True would mean the guarantee is gone while every caller believes it holds."""
    _sock, http = both
    with pytest.raises(RuntimeError, match="needs a real Postgres session"):
        with http.try_lock("notion_sync:team"):
            pass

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
    assert to_positional("SELECT * FROM t WHERE a=%s AND b=%s") == ("SELECT * FROM t WHERE a=$1 AND b=$2", None)


def test_an_escaped_percent_survives_as_a_percent():
    """`LIKE 'slip:%%'` appears in core/db.py. Turned into a parameter it would match nothing, and
    the proposals it is meant to exclude would silently come back."""
    assert to_positional("WHERE meeting_id NOT LIKE 'slip:%%' AND id=%s") == \
        ("WHERE meeting_id NOT LIKE 'slip:%' AND id=$1", None)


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


# ----- the mutex, without a session ---------------------------------------------------------------
def test_only_one_holder_at_a_time_over_http(both, db):
    """The guarantee the advisory lock provides, provided by a lease instead. Two polls running at
    once would alert everybody twice about the same slip."""
    _sock, http = both
    other = Database(http.url, transport="http")
    try:
        with http.try_lock("sync:team") as mine:
            assert mine
            with other.try_lock("sync:team") as theirs:
                assert not theirs, "a second holder got the same lock"
        with other.try_lock("sync:team") as after:
            assert after, "the lock should be free once the first holder is done"
    finally:
        other.close()


def test_an_expired_lease_can_be_taken_over(both, db):
    """The cost of not having a session: a run that dies cannot release, so the lock has to time
    out instead. With no expiry, one crash would wedge the poll permanently."""
    _sock, http = both
    with http.try_lock("sync:stale", ttl_seconds=-1):     # already expired on acquisition
        other = Database(http.url, transport="http")
        try:
            with other.try_lock("sync:stale") as got:
                assert got, "an expired lease should be claimable"
        finally:
            other.close()


def test_a_late_run_cannot_release_a_lock_somebody_else_now_holds(both, db):
    """The subtle one, and the reason release is scoped to a holder.

    A slow run whose lease expired must not delete the lock a different run has since taken. If it
    could, a third run would then acquire it too and two syncs would overlap -- the exact thing
    this lock exists to prevent, reintroduced by the cleanup.

    The second holder is taken out directly rather than with a context manager, so it is still
    holding when the first holder's release runs.
    """
    _sock, http = both
    try:
        with http.try_lock("sync:handover", ttl_seconds=-1):     # expired the moment it is taken
            taken = http._exec(Database._LEASE_SQL, ("sync:handover", "somebody-else", 300))
            assert taken, "an expired lease should be claimable by another run"
        # the first holder's release has now run
        held = http._exec("SELECT holder FROM locks WHERE name = 'sync:handover'")
        assert held and held[0]["holder"] == "somebody-else", \
            "the first holder deleted a lease it no longer owned"
    finally:
        http._exec("DELETE FROM locks WHERE name = 'sync:handover'")


def test_both_transports_exclude_each_other_is_not_claimed(both, db):
    """Worth stating plainly: a socket advisory lock and a lease row are different mechanisms and
    do NOT exclude one another. That is safe only because exactly one scheduler runs the poll --
    if a laptop and the scheduled task both polled, they could overlap."""
    sock, http = both
    with sock.try_lock("sync:mixed") as a, http.try_lock("sync:mixed") as b:
        assert a and b      # documents the limitation rather than hiding it
    http._exec("DELETE FROM locks WHERE name='sync:mixed'")


# ----- named placeholders ------------------------------------------------------------------
def test_named_placeholders_become_positional_ones():
    """psycopg takes %(name)s with a dict. Untranslated, the % reaches Postgres and it answers
    42601 syntax error at or near "%" -- which is exactly how the hourly sweep died."""
    sql, order = to_positional("INSERT INTO t(a,b) VALUES (%(x)s,%(y)s)")
    assert sql == "INSERT INTO t(a,b) VALUES ($1,$2)"
    assert order == ["x", "y"]


def test_a_name_used_twice_is_bound_twice():
    sql, order = to_positional("SELECT %(a)s, %(b)s, %(a)s")
    assert sql == "SELECT $1, $2, $3"
    assert order == ["a", "b", "a"]


def test_positional_sql_reports_no_order():
    sql, order = to_positional("SELECT * FROM t WHERE a=%s")
    assert sql == "SELECT * FROM t WHERE a=$1" and order is None


def test_the_two_styles_are_not_mixed():
    """psycopg refuses this too. Silently picking one would bind the wrong values."""
    with pytest.raises(Exception, match="mix"):
        to_positional("SELECT %s, %(a)s")


def test_the_two_statements_with_named_parameters_work_over_http(both, db):
    """The regression in full. insert_followups and ensure_people are the only two statements
    that bind a dict, and both died over HTTP with 42601 before the translator knew the form.

    insert_followups is what the hourly sweep calls, so this failure meant no follow-up was ever
    inserted or sent from a sandbox with no socket -- silently, apart from one error line.
    """
    from datetime import datetime, timezone

    _sock, http = both
    http.upsert_tasks([__import__("core.models", fromlist=["Task"]).Task(
        "t-http-named", "Chase me", "Asha", None, 1)])

    new = http.insert_followups([{
        "entity_id": "t-http-named", "kind": "due_soon", "step": 0,
        "dedupe_key": "http-named-1", "due_at": datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc),
        "recipient_role": "owner", "text": "Due tomorrow", "severity": "info"}])
    assert len(new) == 1 and new[0]["dedupe_key"] == "http-named-1"

    # the dedupe key is the whole point: a second insert must add nothing
    assert http.insert_followups([{
        "entity_id": "t-http-named", "kind": "due_soon", "step": 0,
        "dedupe_key": "http-named-1", "due_at": datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc),
        "recipient_role": "owner", "text": "Due tomorrow", "severity": "info"}]) == []

    http.ensure_people([{"id": "http-named-person", "name": "Named Over Http", "email": None}])
    assert any(p.id == "http-named-person" for p in http.load_people())

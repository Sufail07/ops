"""a lease table, so a process without a Postgres session can still hold a mutex

try_lock stops two Notion syncs running at once and double-alerting. It uses a session advisory
lock, which is the right tool and costs nothing -- but it needs a session, and the scheduled task
that runs the poll reaches Postgres over HTTPS because its sandbox cannot open a socket.

A lease row does the same job without one. The difference is in how it ends: an advisory lock is
released the moment the connection drops, a lease has to expire. So a run that dies holds the lock
until its TTL, where an advisory lock would have freed it instantly. That is the price of not
needing a session, and it is why the socket path still uses the advisory lock -- this is the
fallback, not the replacement.

`holder` is checked on release so a process can only ever release its own lease: without it, a
slow run returning after its lease expired would delete the lock a different run is holding.
"""
revision = "0007"
down_revision = "0006"

from alembic import op


def upgrade() -> None:
    op.execute("""
    CREATE TABLE locks (
        name text PRIMARY KEY,
        holder text NOT NULL,          -- random per acquisition; only this value may release it
        acquired_at timestamptz NOT NULL DEFAULT now(),
        expires_at timestamptz NOT NULL
    );
    """)


def downgrade() -> None:
    op.execute("DROP TABLE locks;")

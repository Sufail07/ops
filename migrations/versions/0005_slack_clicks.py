"""queue for Slack interactions received by the edge doorbell

Slack gives a Request URL three seconds to respond. Nothing that runs the brain can answer that
fast, so a Cloudflare Worker verifies the signature, writes the click here, and acks. The next tick
drains the queue and runs the real handlers -- with every permission check still in Python.

The Worker records intent; it never grants it. A forged or replayed row can do nothing a genuine
click could not, because the lane rules, can_act_on and is_approver all run at drain time.
"""
revision = "0005"
down_revision = "0004"

from alembic import op


def upgrade() -> None:
    op.execute("""
    CREATE TABLE slack_clicks (
        id bigserial PRIMARY KEY,
        created_at timestamptz NOT NULL DEFAULT now(),
        kind text NOT NULL,                 -- block_actions | view_submission | command
        slack_user_id text NOT NULL,
        action_id text,                     -- ops_done:<lane>:<task_id>, etc.
        payload jsonb NOT NULL,
        -- response_url expires after 30 minutes and 5 uses, so keep the coordinates needed to fall
        -- back to chat_update when a drain is delayed.
        response_url text,
        channel_id text,
        message_ts text,
        processed_at timestamptz,
        error text
    );
    CREATE INDEX slack_clicks_pending_idx ON slack_clicks(created_at) WHERE processed_at IS NULL;

    -- Replay guard: Slack retries a delivery it thinks failed, and a retried Done must not be
    -- recorded twice. Slack's own action/trigger id makes each interaction unique.
    CREATE UNIQUE INDEX slack_clicks_dedupe_idx
        ON slack_clicks((payload->>'trigger_id')) WHERE payload ? 'trigger_id';
    """)


def downgrade() -> None:
    op.execute("DROP TABLE slack_clicks;")

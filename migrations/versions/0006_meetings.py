"""queue for meeting webhooks, and the bot -> lane record that makes the lane structural

A meeting arrives as a webhook from Recall (a bot joined a call) or Soniox (a recording dropped in
Slack finished transcribing). Neither vendor can be answered slowly, and neither should be trusted
to tell us which lane a conversation belongs to, so this mirrors slack_clicks: the edge verifies
and writes a row, the next tick does the work.

`meeting_bots` is the part that matters. The lane is decided when the bot is scheduled -- from the
calendar that was invited, or the Slack channel the file landed in -- and written here *before a
single word of the meeting exists*. At drain time the bot is looked up in the lane's own database.
A webhook that arrives in the wrong lane finds no row and is refused, so a misroute loses a
meeting rather than leaking one.

Not reusing `inbox`: it has no payload column, and its primary key is event_id alone rather than
(source, event_id), so two vendors emitting the same opaque id would silently collide.
"""
revision = "0006"
down_revision = "0005"

from alembic import op


def upgrade() -> None:
    op.execute("""
    CREATE TABLE meeting_events (
        id bigserial PRIMARY KEY,
        created_at timestamptz NOT NULL DEFAULT now(),
        source text NOT NULL,               -- recall | soniox
        event text NOT NULL,                -- recording.done | transcript.done | calendar.sync_events | ...
        -- The vendor's own delivery id (Recall sends it as the `webhook-id` header). Both vendors
        -- retry a delivery they believe failed, and a retried transcript.done must not create a
        -- second Notion page.
        event_id text NOT NULL,
        payload jsonb NOT NULL,
        processed_at timestamptz,
        error text
    );
    CREATE UNIQUE INDEX meeting_events_dedupe_idx ON meeting_events(source, event_id);
    CREATE INDEX meeting_events_pending_idx ON meeting_events(created_at) WHERE processed_at IS NULL;

    CREATE TABLE meeting_bots (
        bot_id text PRIMARY KEY,            -- Recall bot id, or 'soniox:<transcription_id>'
        created_at timestamptz NOT NULL DEFAULT now(),
        -- Written at schedule time and never derived from the transcript. The row existing in THIS
        -- database is what proves the meeting belongs to THIS lane.
        lane text NOT NULL,
        source text NOT NULL DEFAULT 'recall',
        calendar_id text,
        calendar_event_id text,
        title text,
        starts_at timestamptz,
        recording_id text,
        transcript_id text,
        notion_page_id text,                -- set once ingested; also the did-we-already-do-this guard
        recording_url text,                 -- where the audio was filed, when it was
        -- Who was in the room, from the @-mentions on the Slack upload. Only the file path uses it:
        -- a call gives every participant a stream of their own, so names arrive with the transcript.
        roster jsonb NOT NULL DEFAULT '[]'::jsonb,
        error text
    );
    CREATE INDEX meeting_bots_recording_idx ON meeting_bots(recording_id) WHERE recording_id IS NOT NULL;
    CREATE INDEX meeting_bots_transcript_idx ON meeting_bots(transcript_id) WHERE transcript_id IS NOT NULL;
    -- Deliberately NOT unique. Recall reschedules by issuing a fresh bot for the same event, and a
    -- "perpetual" event that people keep dragging forward legitimately collects one bot per
    -- occurrence. A unique index here would turn an ordinary reschedule into a lost meeting.
    CREATE INDEX meeting_bots_event_idx ON meeting_bots(calendar_event_id, created_at DESC)
        WHERE calendar_event_id IS NOT NULL;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE meeting_events; DROP TABLE meeting_bots;")

"""remember which call an ad-hoc bot was sent to, and who sent it

Until now every bot was booked from a calendar event, so `calendar_event_id` answered both
"which meeting is this?" and "who decided it belonged to this lane?" -- the invited address did,
before anybody typed anything.

A bot sent from Slack has neither. Somebody pastes a link into `/notetaker` and a person, not a
calendar, chooses the lane. That makes two facts worth keeping that the calendar path never
needed:

  meeting_url   The only handle on an ad-hoc call. Without it, a second `/notetaker` for a link the
                notetaker is already sitting in cannot be recognised, and two bots walk into the
                same meeting -- which participants see, and which bills twice.

  requested_by  The Slack user who sent it. On the calendar path the lane is provable from the
                invite; here the audit trail is the only record of who pointed a notetaker at a
                conversation, and that matters most in the lane where it would matter most.

The index is deliberately NOT unique. A standing link -- the same Meet room every Monday -- is
legitimately recorded many times, and a unique constraint would turn the second genuine recording
of a recurring call into a lost meeting. Recency is the question being asked ("am I already in
this call *now*?"), so the index carries created_at and the check is a time window, not a
constraint.
"""
revision = "0009"
down_revision = "0008"

from alembic import op


def upgrade() -> None:
    op.execute("""ALTER TABLE meeting_bots
                      ADD COLUMN meeting_url  text,
                      ADD COLUMN requested_by text;""")
    # Partial: only ad-hoc bots ever carry a url, and the lookup is always "is there a recent bot
    # for this link", never a scan of the calendar-booked nulls.
    op.execute("""CREATE INDEX meeting_bots_url_idx ON meeting_bots (meeting_url, created_at DESC)
                  WHERE meeting_url IS NOT NULL;""")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS meeting_bots_url_idx;")
    op.execute("ALTER TABLE meeting_bots DROP COLUMN requested_by, DROP COLUMN meeting_url;")

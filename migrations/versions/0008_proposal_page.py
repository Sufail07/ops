"""remember which Notion page a proposal created

Approval used to happen in Slack, and the Notion page was the *result* of approving: no page
existed until somebody pressed a button, so a proposal had nothing to point at.

That order is now reversed. A proposal becomes a Notion task immediately, in Draft, and a person
approves it by changing its status there. The proposal still exists -- it carries the evidence
quote, the confidence, and the flags a human should look at -- but it is no longer the thing that
creates the page, so it has to record which page is its own.

Without this column there is no way back from a proposal to its task. Reconciliation could not
tell which rows had been approved, and the CLI approval path would create a second page rather
than promoting the one already sitting on the board.
"""
revision = "0008"
down_revision = "0007"

from alembic import op


def upgrade() -> None:
    op.execute("ALTER TABLE proposals ADD COLUMN notion_page_id text;")
    # Partial: only a minority of rows ever carry one, and the lookup is always "which proposal
    # owns this page id", never a scan of the nulls.
    op.execute("""CREATE INDEX proposals_notion_page_id_idx ON proposals (notion_page_id)
                  WHERE notion_page_id IS NOT NULL;""")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS proposals_notion_page_id_idx;")
    op.execute("ALTER TABLE proposals DROP COLUMN notion_page_id;")

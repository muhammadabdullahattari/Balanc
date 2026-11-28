"""Stop defaulting the workspace WhatsApp recipient to a fixed phone number.

New connections now start with no recipient, so nothing is sent until a business
enters its own. Existing rows are not changed here.
"""

from alembic import op

revision = "0050"
down_revision = "0049"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE app.workspace_channel_connections "
        "ALTER COLUMN default_whatsapp_recipient SET DEFAULT ''"
    )


def downgrade() -> None:
    # The previous default was a real phone number and is deliberately not restored.
    pass

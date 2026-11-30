"""Record when an emailed authenticator reset takes effect.

A reset confirmed with an emailed code and the password is held for an hour, so the
real owner can cancel it by signing in with their authenticator. Null means no reset
is pending.
"""

from alembic import op

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE app.mfa_factors ADD COLUMN IF NOT EXISTS reset_after timestamptz")


def downgrade() -> None:
    op.execute("ALTER TABLE app.mfa_factors DROP COLUMN IF EXISTS reset_after")

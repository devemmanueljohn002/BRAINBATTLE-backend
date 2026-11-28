"""Add secure password reset fields."""
from alembic import op
import sqlalchemy as sa

revision = "0007_password_reset_fields"
down_revision = "0006_account_management"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("User")}
    if "passwordResetTokenHash" not in columns:
        op.add_column("User", sa.Column("passwordResetTokenHash", sa.String(length=64), nullable=True))
    if "passwordResetExpiresAt" not in columns:
        op.add_column("User", sa.Column("passwordResetExpiresAt", sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column("User", "passwordResetExpiresAt")
    op.drop_column("User", "passwordResetTokenHash")

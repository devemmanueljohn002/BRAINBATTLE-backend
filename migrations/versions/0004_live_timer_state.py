"""Add persisted live competition timer state."""
from alembic import op
import sqlalchemy as sa

revision = "0004_live_timer_state"
down_revision = "0003_live_competitions"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("LiveCompetition")}
    if "timerStatus" not in columns:
        op.add_column("LiveCompetition", sa.Column("timerStatus", sa.String(length=24), nullable=False, server_default="STOPPED"))
    if "timerDurationSeconds" not in columns:
        op.add_column("LiveCompetition", sa.Column("timerDurationSeconds", sa.Integer(), nullable=False, server_default="60"))
    if "timerRemainingSeconds" not in columns:
        op.add_column("LiveCompetition", sa.Column("timerRemainingSeconds", sa.Integer(), nullable=False, server_default="60"))
    if "timerStartedAt" not in columns:
        op.add_column("LiveCompetition", sa.Column("timerStartedAt", sa.DateTime(), nullable=True))


def downgrade():
    with op.batch_alter_table("LiveCompetition") as batch:
        batch.drop_column("timerStartedAt")
        batch.drop_column("timerRemainingSeconds")
        batch.drop_column("timerDurationSeconds")
        batch.drop_column("timerStatus")

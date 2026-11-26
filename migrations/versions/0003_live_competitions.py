"""Add live competition, contestant, buzzer, answer and score event tables."""
from alembic import op
from app import models  # noqa: F401
from app.db.base import Base
import sqlalchemy as sa

revision = "0003_live_competitions"
down_revision = "0002_examination_live_fields"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    names = {"LiveCompetition", "LiveRound", "LiveContestant", "LiveQuestion", "BuzzerEvent", "LiveAnswer", "ScoreEvent"}
    Base.metadata.create_all(bind=bind, tables=[table for table in Base.metadata.sorted_tables if table.name in names])
    columns = {column["name"] for column in sa.inspect(bind).get_columns("LiveCompetition")}
    if "questionOpenedAt" not in columns:
        op.add_column("LiveCompetition", sa.Column("questionOpenedAt", sa.DateTime(), nullable=True))
    if "questionDeadlineAt" not in columns:
        op.add_column("LiveCompetition", sa.Column("questionDeadlineAt", sa.DateTime(), nullable=True))
    if "pausedAt" not in columns:
        op.add_column("LiveCompetition", sa.Column("pausedAt", sa.DateTime(), nullable=True))
    if "buzzerStateBeforePause" not in columns:
        op.add_column("LiveCompetition", sa.Column("buzzerStateBeforePause", sa.String(length=24), nullable=True))


def downgrade():
    bind = op.get_bind()
    names = ["LiveAnswer", "BuzzerEvent", "ScoreEvent", "LiveQuestion", "LiveContestant", "LiveRound", "LiveCompetition"]
    for name in names:
        op.drop_table(name)

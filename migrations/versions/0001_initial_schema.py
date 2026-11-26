"""Create the original CBT and school administration schema."""
from alembic import op
from app.db.base import Base
from app import models  # noqa: F401

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None

LIVE_TABLES = {
    "LiveCompetition",
    "LiveRound",
    "LiveContestant",
    "LiveQuestion",
    "BuzzerEvent",
    "LiveAnswer",
    "ScoreEvent",
    "SpeedChallenge",
    "SpeedChallengeAttempt",
    "SpeedChallengeAnswer",
}


def upgrade():
    bind = op.get_bind()
    legacy_tables = [table for table in Base.metadata.sorted_tables if table.name not in LIVE_TABLES]
    Base.metadata.create_all(bind=bind, tables=legacy_tables)


def downgrade():
    bind = op.get_bind()
    legacy_tables = [table for table in Base.metadata.sorted_tables if table.name not in LIVE_TABLES]
    Base.metadata.drop_all(bind=bind, tables=legacy_tables)

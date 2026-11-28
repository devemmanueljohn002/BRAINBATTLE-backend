"""Add individual timed speed challenges."""
from alembic import op
import sqlalchemy as sa

revision = "0005_speed_challenges"
down_revision = "0004_live_timer_state"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "SpeedChallenge" not in existing_tables:
        op.create_table(
        "SpeedChallenge",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(length=180), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("classId", sa.String(), nullable=False),
        sa.Column("subjectId", sa.String(), nullable=False),
        sa.Column("topicIds", sa.JSON(), nullable=False),
        sa.Column("questionCount", sa.Integer(), nullable=False),
        sa.Column("durationSeconds", sa.Integer(), nullable=False),
        sa.Column("randomizeQuestions", sa.Boolean(), nullable=False),
        sa.Column("randomizeOptions", sa.Boolean(), nullable=False),
        sa.Column("allowMultipleAttempts", sa.Boolean(), nullable=False),
        sa.Column("maxAttempts", sa.Integer(), nullable=True),
        sa.Column("correctPoints", sa.Float(), nullable=False),
        sa.Column("negativeMarking", sa.Boolean(), nullable=False),
        sa.Column("incorrectPoints", sa.Float(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("startsAt", sa.DateTime(), nullable=True),
        sa.Column("endsAt", sa.DateTime(), nullable=True),
        sa.Column("leaderboardVisible", sa.Boolean(), nullable=False),
        sa.Column("allowReview", sa.Boolean(), nullable=False),
        sa.Column("createdAt", sa.DateTime(), nullable=False),
        sa.Column("updatedAt", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["classId"], ["SchoolClass.id"]),
        sa.ForeignKeyConstraint(["subjectId"], ["Subject.id"]),
        sa.PrimaryKeyConstraint("id"),
        )
    existing_indexes = {index["name"] for index in inspector.get_indexes("SpeedChallenge")} if "SpeedChallenge" in existing_tables else set()
    if "ix_SpeedChallenge_status" not in existing_indexes:
        op.create_index("ix_SpeedChallenge_status", "SpeedChallenge", ["status"])
    if "SpeedChallenge_classId_status_idx" not in existing_indexes:
        op.create_index("SpeedChallenge_classId_status_idx", "SpeedChallenge", ["classId", "status"])
    if "SpeedChallenge_subjectId_idx" not in existing_indexes:
        op.create_index("SpeedChallenge_subjectId_idx", "SpeedChallenge", ["subjectId"])

    if "SpeedChallengeAttempt" not in existing_tables:
        op.create_table(
        "SpeedChallengeAttempt",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("challengeId", sa.String(), nullable=False),
        sa.Column("studentId", sa.String(), nullable=False),
        sa.Column("attemptNumber", sa.Integer(), nullable=False),
        sa.Column("questionOrder", sa.JSON(), nullable=False),
        sa.Column("startedAt", sa.DateTime(), nullable=False),
        sa.Column("deadlineAt", sa.DateTime(), nullable=False),
        sa.Column("completedAt", sa.DateTime(), nullable=True),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("correct", sa.Integer(), nullable=False),
        sa.Column("incorrect", sa.Integer(), nullable=False),
        sa.Column("unanswered", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["challengeId"], ["SpeedChallenge.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["studentId"], ["Student.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        )
    for index_name, columns in (
        ("ix_SpeedChallengeAttempt_challengeId", ["challengeId"]),
        ("ix_SpeedChallengeAttempt_studentId", ["studentId"]),
        ("SpeedChallengeAttempt_studentId_completedAt_idx", ["studentId", "completedAt"]),
    ):
        existing = {index["name"] for index in sa.inspect(bind).get_indexes("SpeedChallengeAttempt")} if "SpeedChallengeAttempt" in existing_tables else set()
        if index_name not in existing:
            op.create_index(index_name, "SpeedChallengeAttempt", columns)

    if "SpeedChallengeAnswer" not in existing_tables:
        op.create_table(
        "SpeedChallengeAnswer",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("attemptId", sa.String(), nullable=False),
        sa.Column("questionId", sa.String(), nullable=False),
        sa.Column("optionId", sa.String(), nullable=False),
        sa.Column("isCorrect", sa.Boolean(), nullable=False),
        sa.Column("pointsAwarded", sa.Float(), nullable=False),
        sa.Column("answeredAt", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["attemptId"], ["SpeedChallengeAttempt.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["optionId"], ["QuestionOption.id"]),
        sa.ForeignKeyConstraint(["questionId"], ["Question.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "attemptId",
            "questionId",
            name="SpeedChallengeAnswer_attemptId_questionId_key",
        ),
        )
    existing_answer_indexes = {index["name"] for index in sa.inspect(bind).get_indexes("SpeedChallengeAnswer")} if "SpeedChallengeAnswer" in existing_tables else set()
    if "ix_SpeedChallengeAnswer_attemptId" not in existing_answer_indexes:
        op.create_index("ix_SpeedChallengeAnswer_attemptId", "SpeedChallengeAnswer", ["attemptId"])


def downgrade():
    op.drop_index("ix_SpeedChallengeAnswer_attemptId", table_name="SpeedChallengeAnswer")
    op.drop_table("SpeedChallengeAnswer")
    op.drop_index("SpeedChallengeAttempt_studentId_completedAt_idx", table_name="SpeedChallengeAttempt")
    op.drop_index("ix_SpeedChallengeAttempt_studentId", table_name="SpeedChallengeAttempt")
    op.drop_index("ix_SpeedChallengeAttempt_challengeId", table_name="SpeedChallengeAttempt")
    op.drop_table("SpeedChallengeAttempt")
    op.drop_index("SpeedChallenge_subjectId_idx", table_name="SpeedChallenge")
    op.drop_index("SpeedChallenge_classId_status_idx", table_name="SpeedChallenge")
    op.drop_index("ix_SpeedChallenge_status", table_name="SpeedChallenge")
    op.drop_table("SpeedChallenge")

"""Add individual timed speed challenges."""
from alembic import op
import sqlalchemy as sa

revision = "0005_speed_challenges"
down_revision = "0004_live_timer_state"
branch_labels = None
depends_on = None


def upgrade():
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
    op.create_index("ix_SpeedChallenge_status", "SpeedChallenge", ["status"])
    op.create_index("SpeedChallenge_classId_status_idx", "SpeedChallenge", ["classId", "status"])
    op.create_index("SpeedChallenge_subjectId_idx", "SpeedChallenge", ["subjectId"])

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
    op.create_index("ix_SpeedChallengeAttempt_challengeId", "SpeedChallengeAttempt", ["challengeId"])
    op.create_index("ix_SpeedChallengeAttempt_studentId", "SpeedChallengeAttempt", ["studentId"])
    op.create_index(
        "SpeedChallengeAttempt_studentId_completedAt_idx",
        "SpeedChallengeAttempt",
        ["studentId", "completedAt"],
    )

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

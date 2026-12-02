"""Add multi-tenant schools and tenant ownership fields."""
from alembic import op
import sqlalchemy as sa
from uuid import uuid4

revision = "0008_multi_tenant_saas"
down_revision = "0007_password_reset_fields"
branch_labels = None
depends_on = None


def add_nullable_column(table, name, column):
    bind = op.get_bind()
    if name not in {item["name"] for item in sa.inspect(bind).get_columns(table)}:
        op.add_column(table, column)


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "School" not in inspector.get_table_names():
        op.create_table(
            "School",
            sa.Column("id", sa.String(), nullable=False),
            sa.Column("name", sa.String(length=200), nullable=False),
            sa.Column("abbreviation", sa.String(length=40), nullable=True),
            sa.Column("code", sa.String(length=40), nullable=False),
            sa.Column("slug", sa.String(length=120), nullable=False),
            sa.Column("schoolType", sa.String(length=80), nullable=False),
            sa.Column("address", sa.Text(), nullable=True),
            sa.Column("state", sa.String(length=120), nullable=True),
            sa.Column("lga", sa.String(length=120), nullable=True),
            sa.Column("phone", sa.String(length=40), nullable=True),
            sa.Column("email", sa.String(length=254), nullable=True),
            sa.Column("website", sa.String(length=2048), nullable=True),
            sa.Column("logoUrl", sa.String(length=2048), nullable=True),
            sa.Column("motto", sa.String(length=240), nullable=True),
            sa.Column("accessStatus", sa.String(length=20), nullable=False),
            sa.Column("subscriptionPlan", sa.String(length=80), nullable=False),
            sa.Column("subscriptionStart", sa.DateTime(), nullable=True),
            sa.Column("subscriptionExpiresAt", sa.DateTime(), nullable=True),
            sa.Column("studentLimit", sa.Integer(), nullable=True),
            sa.Column("teacherLimit", sa.Integer(), nullable=True),
            sa.Column("features", sa.JSON(), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("lastStatusChange", sa.DateTime(), nullable=True),
            sa.Column("updatedBy", sa.String(), nullable=True),
            sa.Column("createdAt", sa.DateTime(), nullable=False),
            sa.Column("updatedAt", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("name"),
            sa.UniqueConstraint("code"),
            sa.UniqueConstraint("slug"),
        )

    legacy_id = uuid4().hex
    school_row = bind.execute(sa.text("SELECT id FROM \"School\" WHERE slug = 'legacy-school' LIMIT 1")).first()
    if not school_row:
        bind.execute(sa.text(
            'INSERT INTO "School" '
            '("id","name","code","slug","schoolType","accessStatus","subscriptionPlan","features","createdAt","updatedAt") '
            "VALUES (:id,:name,:code,:slug,'LEGACY','ACTIVE','LEGACY',:features,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
        ), {"id": legacy_id, "name": "Legacy BRAINBATTLE School", "code": "BB-SCH-LEGACY", "slug": "legacy-school", "features": "{}"})
    else:
        legacy_id = school_row[0]

    for table in ("User", "Teacher", "SchoolClass", "Student", "Question", "Examination", "AuditLog", "SchoolSetting", "LiveCompetition", "SpeedChallenge"):
        add_nullable_column(table, "schoolId", sa.Column("schoolId", sa.String(), nullable=True))
    bind.execute(sa.text('UPDATE "User" SET "schoolId" = :school_id WHERE "schoolId" IS NULL AND role != \'SUPER_ADMIN\''), {"school_id": legacy_id})
    bind.execute(sa.text('UPDATE "Teacher" SET "schoolId" = :school_id WHERE "schoolId" IS NULL'), {"school_id": legacy_id})
    bind.execute(sa.text('UPDATE "SchoolClass" SET "schoolId" = :school_id WHERE "schoolId" IS NULL'), {"school_id": legacy_id})
    bind.execute(sa.text('UPDATE "Student" SET "schoolId" = :school_id WHERE "schoolId" IS NULL'), {"school_id": legacy_id})
    bind.execute(sa.text('UPDATE "Question" SET "schoolId" = :school_id WHERE "schoolId" IS NULL'), {"school_id": legacy_id})
    bind.execute(sa.text('UPDATE "Examination" SET "schoolId" = :school_id WHERE "schoolId" IS NULL'), {"school_id": legacy_id})
    bind.execute(sa.text('UPDATE "SchoolSetting" SET "schoolId" = :school_id WHERE "schoolId" IS NULL'), {"school_id": legacy_id})
    bind.execute(sa.text('UPDATE "LiveCompetition" SET "schoolId" = :school_id WHERE "schoolId" IS NULL'), {"school_id": legacy_id})
    bind.execute(sa.text('UPDATE "SpeedChallenge" SET "schoolId" = :school_id WHERE "schoolId" IS NULL'), {"school_id": legacy_id})


def downgrade():
    for table in ("SpeedChallenge", "LiveCompetition", "SchoolSetting", "AuditLog", "Examination", "Question", "Student", "SchoolClass", "Teacher", "User"):
        bind = op.get_bind()
        if "schoolId" in {item["name"] for item in sa.inspect(bind).get_columns(table)}:
            op.drop_column(table, "schoolId")
    bind = op.get_bind()
    if "School" in sa.inspect(bind).get_table_names():
        op.drop_table("School")

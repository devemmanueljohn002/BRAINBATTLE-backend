"""Add profile fields needed for public school and teacher registration."""
from alembic import op
import sqlalchemy as sa

revision = "0009_public_registration"
down_revision = "0008_multi_tenant_saas"
branch_labels = None
depends_on = None


def _add_column_if_missing(table: str, column: sa.Column) -> None:
    bind = op.get_bind()
    existing = {item["name"] for item in sa.inspect(bind).get_columns(table)}
    if column.name not in existing:
        op.add_column(table, column)


def upgrade() -> None:
    _add_column_if_missing("School", sa.Column("country", sa.String(length=120), nullable=True))
    _add_column_if_missing("Teacher", sa.Column("department", sa.String(length=120), nullable=True))
    _add_column_if_missing("Teacher", sa.Column("subjects", sa.JSON(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    for table, column in (("Teacher", "subjects"), ("Teacher", "department"), ("School", "country")):
        existing = {item["name"] for item in sa.inspect(bind).get_columns(table)}
        if column in existing:
            op.drop_column(table, column)

"""Add account profiles, approval state, and administrative roles."""
from alembic import op
import sqlalchemy as sa

revision = "0006_account_management"
down_revision = "0005_speed_challenges"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    user_columns = {column["name"] for column in inspector.get_columns("User")}
    student_columns = {column["name"] for column in inspector.get_columns("Student")}
    if "email" not in user_columns:
        op.add_column("User", sa.Column("email", sa.String(length=254), nullable=True))
    if "phone" not in user_columns:
        op.add_column("User", sa.Column("phone", sa.String(length=40), nullable=True))
    if "approved" not in user_columns:
        op.add_column("User", sa.Column("approved", sa.Boolean(), nullable=False, server_default=sa.true()))
    if "accountStatus" not in user_columns:
        op.add_column("User", sa.Column("accountStatus", sa.String(length=20), nullable=False, server_default="ACTIVE"))
    if "updatedAt" not in user_columns:
        op.add_column("User", sa.Column("updatedAt", sa.DateTime(), nullable=True))
        op.execute('UPDATE "User" SET "updatedAt" = CURRENT_TIMESTAMP')
    if "ix_User_email" not in {index["name"] for index in inspector.get_indexes("User")}:
        op.create_index("ix_User_email", "User", ["email"], unique=True)
    if "classArm" not in student_columns:
        op.add_column("Student", sa.Column("classArm", sa.String(length=40), nullable=True))
    if "academicSession" not in student_columns:
        op.add_column("Student", sa.Column("academicSession", sa.String(length=32), nullable=True))
    op.execute('UPDATE "User" SET "accountStatus" = CASE WHEN active THEN \'ACTIVE\' ELSE \'SUSPENDED\' END')


def downgrade():
    op.execute("UPDATE \"User\" SET role = 'ADMIN' WHERE role = 'SUPER_ADMIN'")
    op.drop_column("Student", "academicSession")
    op.drop_column("Student", "classArm")
    op.drop_index("ix_User_email", table_name="User")
    op.drop_column("User", "updatedAt")
    op.drop_column("User", "accountStatus")
    op.drop_column("User", "approved")
    op.drop_column("User", "phone")
    op.drop_column("User", "email")

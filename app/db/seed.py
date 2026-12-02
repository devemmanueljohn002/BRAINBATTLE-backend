from sqlalchemy import func, or_, select
from app.db.session import SessionLocal
from app.models import User, Administrator, SchoolClass, Subject, Role
from app.core.config import settings
from app.core.security import hash_password


def seed():
    if not settings.admin_login or not settings.admin_password:
        raise SystemExit("Set ADMIN_LOGIN and ADMIN_PASSWORD in backend/.env before seeding.")
    if settings.admin_password.lower().startswith("change-me") or len(settings.admin_password) < 12:
        raise SystemExit("ADMIN_PASSWORD must be a real password of at least 12 characters.")
    login_id = settings.admin_login.strip()
    admin_email = login_id.lower() if "@" in login_id else None
    with SessionLocal() as db:
        identity = User.loginId == login_id
        if admin_email:
            identity = or_(identity, func.lower(User.email) == admin_email)
        user = db.scalar(select(User).where(identity))
        if not user:
            user = User(
                loginId=login_id,
                email=admin_email,
                passwordHash=hash_password(settings.admin_password),
                role=Role.SUPER_ADMIN,
            )
            db.add(user); db.flush()
        elif user.role in {Role.ADMIN, Role.SCHOOL_ADMIN}:
            user.role = Role.SUPER_ADMIN
        elif user.role != Role.SUPER_ADMIN:
            raise SystemExit("ADMIN_LOGIN is already assigned to a non-administrator account. Choose a different login ID.")
        user.passwordHash = hash_password(settings.admin_password)
        user.active = True
        user.approved = True
        user.accountStatus = "ACTIVE"
        if admin_email and not user.email:
            user.email = admin_email
        if not db.scalar(select(Administrator).where(Administrator.userId == user.id)):
            db.add(Administrator(userId=user.id, fullName="Administrator"))
        defaults = [("JSS1", "JUNIOR"), ("JSS2", "JUNIOR"), ("JSS3", "JUNIOR"), ("SS1", "SENIOR"), ("SS2", "SENIOR"), ("SS3", "SENIOR")]
        for name, category in defaults:
            if not db.scalar(select(SchoolClass).where(SchoolClass.name == name)):
                db.add(SchoolClass(name=name, category=category))
        for name in ["Mathematics", "ICT / Data Processing"]:
            if not db.scalar(select(Subject).where(Subject.name == name)):
                db.add(Subject(name=name))
        db.commit()
    print("Seed completed: administrator, six classes and two subjects (missing records only).")

if __name__ == "__main__":
    seed()

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.security import verify_password
from app.db import seed as seed_module
from app.db.base import Base
from app.models import Role, User


def test_seed_creates_super_admin_with_email_login(monkeypatch):
    engine = create_engine("sqlite://")
    testing_session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(seed_module, "SessionLocal", testing_session)
    monkeypatch.setattr(seed_module.settings, "admin_login", "admin@example.test")
    monkeypatch.setattr(seed_module.settings, "admin_password", "Seed-Test-Password-123")

    try:
        seed_module.seed()
        with testing_session() as db:
            user = db.scalar(select(User).where(User.email == "admin@example.test"))
            assert user is not None
            assert user.loginId == "admin@example.test"
            assert user.role == Role.SUPER_ADMIN
            assert verify_password("Seed-Test-Password-123", user.passwordHash)
            assert user.active
            assert user.approved
            assert user.accountStatus == "ACTIVE"
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_seed_resets_existing_super_admin_credentials_and_status(monkeypatch):
    engine = create_engine("sqlite://")
    testing_session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(seed_module, "SessionLocal", testing_session)
    monkeypatch.setattr(seed_module.settings, "admin_login", "admin@example.test")
    monkeypatch.setattr(seed_module.settings, "admin_password", "Seed-Test-Password-123")

    try:
        with testing_session() as db:
            user = User(
                loginId="admin@example.test",
                email="admin@example.test",
                passwordHash=seed_module.hash_password("Outdated-Password-123"),
                role=Role.SUPER_ADMIN,
                active=False,
                approved=False,
                accountStatus="SUSPENDED",
            )
            db.add(user)
            db.commit()

        seed_module.seed()
        with testing_session() as db:
            user = db.scalar(select(User).where(User.email == "admin@example.test"))
            assert user is not None
            assert user.role == Role.SUPER_ADMIN
            assert verify_password("Seed-Test-Password-123", user.passwordHash)
            assert user.active
            assert user.approved
            assert user.accountStatus == "ACTIVE"
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()

import pytest
pytest.importorskip("bcrypt")
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import User, Administrator, Role
from app.core.security import hash_password

@pytest.fixture()
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    Base.metadata.create_all(engine)
    with TestingSession() as db:
        user = User(
            loginId="test-admin",
            email="test-admin@example.test",
            passwordHash=hash_password("Strong-Test-Password-123"),
            role=Role.ADMIN,
        )
        db.add(user); db.flush(); db.add(Administrator(userId=user.id, fullName="Test Administrator")); db.commit()
    def override_get_db():
        db = TestingSession()
        try: yield db
        finally: db.close()
    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()

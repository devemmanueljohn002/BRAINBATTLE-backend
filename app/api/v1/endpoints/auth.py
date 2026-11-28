from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, Request, Response, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session as DBSession
from app.api.deps import get_current_user, client_ip
from app.core.config import settings
from app.core.security import hash_password, hash_session_token, new_session_token, verify_password
from app.db.session import get_db
from app.models import AuditLog, Session, User, Student, SchoolClass, SchoolSetting, Role, School
from app.core.time import utcnow
from app.services.audit import write_audit

router = APIRouter(prefix="/auth", tags=["Authentication"])

class LoginInput(BaseModel):
    loginId: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=200)

class StudentRegistrationInput(BaseModel):
    studentCode: str = Field(min_length=2, max_length=40)
    username: str | None = Field(default=None, min_length=2, max_length=60)
    fullName: str = Field(min_length=2, max_length=120)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=40)
    classId: str
    classArm: str | None = Field(default=None, max_length=40)
    academicSession: str | None = Field(default=None, max_length=32)
    gender: str | None = Field(default=None, pattern="^(M|F)$")
    password: str = Field(min_length=8, max_length=100)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().lower()
        if not normalized:
            return None
        if "@" not in normalized or "." not in normalized.rsplit("@", 1)[-1]:
            raise ValueError("Enter a valid email address")
        return normalized

class ProfileUpdate(BaseModel):
    fullName: str | None = Field(default=None, min_length=2, max_length=160)
    email: str | None = Field(default=None, min_length=5, max_length=254)
    phone: str | None = Field(default=None, max_length=40)
    classArm: str | None = Field(default=None, max_length=40)
    academicSession: str | None = Field(default=None, max_length=32)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().lower()
        if normalized and ("@" not in normalized or "." not in normalized.rsplit("@", 1)[-1]):
            raise ValueError("Enter a valid email address")
        return normalized or None

@router.post("/login")
def login(data: LoginInput, request: Request, response: Response, db: DBSession = Depends(get_db)):
    login_id = data.loginId.strip()
    since = utcnow() - timedelta(minutes=15)
    failures = db.scalars(select(AuditLog).where(AuditLog.action == "LOGIN_FAIL", AuditLog.createdAt >= since).order_by(AuditLog.createdAt.desc())).all()
    fail_count = sum(1 for row in failures if (row.detail or {}).get("loginId") == login_id)
    if fail_count >= 5:
        raise HTTPException(status_code=429, detail="Too many failed attempts. Try again in 15 minutes.")
    user = db.scalar(select(User).where(or_(User.loginId == login_id, func.lower(User.email) == login_id.lower())))
    if not user or not user.active or not user.approved or user.accountStatus != "ACTIVE" or not verify_password(data.password, user.passwordHash):
        write_audit(db, "LOGIN_FAIL", {"loginId": login_id}, ip=client_ip(request))
        db.commit()
        raise HTTPException(status_code=401, detail="Wrong ID or password")
    token = new_session_token()
    db.add(Session(id=hash_session_token(token), userId=user.id, expiresAt=utcnow() + timedelta(days=settings.session_days)))
    write_audit(db, "LOGIN", {}, user.id, client_ip(request))
    db.commit()
    response.set_cookie(settings.session_cookie_name, token, max_age=settings.session_days * 86400,
                        httponly=True, secure=settings.cookie_secure, samesite=settings.cookie_samesite, path="/")
    return {"role": user.role.value, "mustChangePw": user.mustChangePw}

@router.get("/registration-options")
def registration_options(db: DBSession = Depends(get_db)):
    settings_row = db.scalar(select(SchoolSetting).order_by(SchoolSetting.id).limit(1))
    settings = settings_row.settings if settings_row and isinstance(settings_row.settings, dict) else {}
    enabled = settings.get("studentRegistrationEnabled", True) is True
    classes = db.scalars(select(SchoolClass).order_by(SchoolClass.name)).all() if enabled else []
    return {"enabled": enabled,
            "requiresApproval": settings.get("studentRegistrationRequiresApproval", True) is True,
            "requireEmail": settings.get("requireEmail", False) is True,
            "requireStudentId": settings.get("requireStudentId", True) is True,
            "classes": [{"id": row.id, "name": row.name, "category": row.category} for row in classes]}

@router.post("/register", status_code=201)
def register_student(data: StudentRegistrationInput, request: Request, db: DBSession = Depends(get_db)):
    settings_row = db.scalar(select(SchoolSetting).order_by(SchoolSetting.id).limit(1))
    settings = settings_row.settings if settings_row and isinstance(settings_row.settings, dict) else {}
    if settings.get("studentRegistrationEnabled", True) is not True:
        raise HTTPException(status_code=403, detail="Student registration is currently closed")
    if not db.get(SchoolClass, data.classId):
        raise HTTPException(status_code=400, detail="Selected class does not exist")
    student_code = data.studentCode.strip()
    username = (data.username or "").strip() or student_code
    full_name = data.fullName.strip()
    email = data.email.strip().lower() if data.email else None
    if settings.get("requireStudentId", True) is True and not student_code:
        raise HTTPException(status_code=400, detail="Student ID is required")
    if settings.get("requireEmail", False) is True and not email:
        raise HTTPException(status_code=400, detail="Email is required")
    password = data.password
    if len(password) < 8 or not any(char.isupper() for char in password) or not any(char.islower() for char in password) or not any(char.isdigit() for char in password):
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters and include upper, lower, and numeric characters")
    if db.scalar(select(Student.id).where(Student.studentCode == student_code)):
        raise HTTPException(status_code=409, detail="Student ID is already registered")
    if db.scalar(select(User.id).where(User.loginId == username)):
        raise HTTPException(status_code=409, detail="Username is already registered")
    if email and db.scalar(select(User.id).where(func.lower(User.email) == email)):
        raise HTTPException(status_code=409, detail="Email is already registered")
    requires_approval = settings.get("studentRegistrationRequiresApproval", True) is True
    status = "PENDING" if requires_approval else "ACTIVE"
    user = User(loginId=username, email=email, phone=data.phone.strip() if data.phone else None,
                passwordHash=hash_password(data.password), role=Role.STUDENT,
                active=not requires_approval, approved=not requires_approval, accountStatus=status)
    db.add(user)
    db.flush()
    student = Student(userId=user.id, studentCode=student_code, fullName=full_name, gender=data.gender,
                      classId=data.classId, classArm=data.classArm, academicSession=data.academicSession)
    db.add(student)
    write_audit(db, "STUDENT_SELF_REGISTER", {"studentId": student.id, "classId": data.classId}, ip=client_ip(request))
    db.commit()
    return {"status": status, "message": "Registration submitted for administrator approval." if requires_approval else "Registration complete."}

@router.post("/forgot-password")
def forgot_password(data: dict, request: Request, db: DBSession = Depends(get_db)):
    login_id = str(data.get("loginId") or data.get("email") or "").strip()
    user = db.scalar(select(User).where(or_(User.loginId == login_id, func.lower(User.email) == login_id.lower()))) if login_id else None
    if user and user.email:
        token = new_session_token()
        user.passwordResetTokenHash = hash_session_token(token)
        user.passwordResetExpiresAt = utcnow() + timedelta(minutes=30)
        write_audit(db, "PASSWORD_RESET_REQUESTED", {"userId": user.id}, ip=client_ip(request))
        db.commit()
        if settings.app_env == "development":
            return {"ok": True, "resetToken": token}
    return {"ok": True, "message": "If the account exists, password reset instructions will be sent."}

@router.post("/reset-password")
def reset_password(data: dict, request: Request, db: DBSession = Depends(get_db)):
    token = str(data.get("token", "")).strip()
    new_password = str(data.get("password") or data.get("newPassword") or "")
    if len(new_password) < 8 or not any(char.isupper() for char in new_password) or not any(char.islower() for char in new_password) or not any(char.isdigit() for char in new_password):
        raise HTTPException(400, "Password must be at least 8 characters and include upper, lower, and numeric characters")
    if not token:
        raise HTTPException(400, "Reset token is required")
    token_hash = hash_session_token(token)
    user = db.scalar(select(User).where(User.passwordResetTokenHash == token_hash))
    if not user or not user.passwordResetExpiresAt or user.passwordResetExpiresAt <= utcnow():
        raise HTTPException(400, "Reset token is invalid or expired")
    user.passwordHash = hash_password(new_password)
    user.mustChangePw = False
    user.passwordResetTokenHash = None
    user.passwordResetExpiresAt = None
    db.query(Session).filter(Session.userId == user.id).delete(synchronize_session=False)
    write_audit(db, "PASSWORD_RESET_COMPLETED", {"userId": user.id}, ip=client_ip(request))
    db.commit()
    return {"ok": True}

@router.post("/logout")
def logout(request: Request, response: Response, db: DBSession = Depends(get_db)):
    token = request.cookies.get(settings.session_cookie_name)
    if token:
        row = db.get(Session, hash_session_token(token))
        if row:
            db.delete(row)
            db.commit()
    response.delete_cookie(settings.session_cookie_name, path="/", httponly=True, secure=settings.cookie_secure, samesite=settings.cookie_samesite)
    return {"ok": True}

@router.get("/me")
def me(user: User = Depends(get_current_user), db: DBSession = Depends(get_db)):
    payload = {"id": user.id, "loginId": user.loginId, "role": user.role.value,
               "schoolId": user.schoolId,
               "active": user.active, "approved": user.approved, "accountStatus": user.accountStatus,
               "email": user.email, "phone": user.phone, "mustChangePw": user.mustChangePw,
               "createdAt": user.createdAt, "updatedAt": user.updatedAt}
    if user.student:
        payload["student"] = {"id": user.student.id, "studentCode": user.student.studentCode, "fullName": user.student.fullName,
                              "classId": user.student.classId, "classArm": user.student.classArm,
                              "academicSession": user.student.academicSession, "photoUrl": user.student.photoUrl}
    if user.teacher:
        payload["teacher"] = {"id": user.teacher.id, "fullName": user.teacher.fullName}
    if user.admin:
        payload["admin"] = {"id": user.admin.id, "fullName": user.admin.fullName}
    if user.schoolId:
        school = db.get(School, user.schoolId)
        if school:
            payload["school"] = {"id": school.id, "name": school.name, "code": school.code,
                                 "slug": school.slug, "accessStatus": school.accessStatus,
                                 "logoUrl": school.logoUrl}
    return payload

@router.patch("/profile")
def update_profile(data: ProfileUpdate, user: User = Depends(get_current_user), db: DBSession = Depends(get_db)):
    changes = data.model_dump(exclude_unset=True)
    if "fullName" in changes:
        changes["fullName"] = (changes["fullName"] or "").strip()
        if len(changes["fullName"]) < 2:
            raise HTTPException(status_code=400, detail="Full name is required")
    if "email" in changes and changes["email"] and db.scalar(
        select(User.id).where(func.lower(User.email) == changes["email"], User.id != user.id)
    ):
        raise HTTPException(status_code=409, detail="Email is already registered")
    for key in ("email", "phone"):
        if key in changes:
            setattr(user, key, changes[key].strip() if changes[key] else None)
    if user.student:
        for key in ("fullName", "classArm", "academicSession"):
            if key in changes:
                setattr(user.student, key, changes[key])
    elif user.teacher and "fullName" in changes:
        user.teacher.fullName = changes["fullName"]
    elif user.admin and "fullName" in changes:
        user.admin.fullName = changes["fullName"]
    db.commit()
    return {"ok": True}

@router.post("/change-password")
def change_password(data: dict, user: User = Depends(get_current_user), db: DBSession = Depends(get_db)):
    current = str(data.get("currentPassword", ""))
    new = str(data.get("newPassword", ""))
    if len(new) < 8 or len(new) > 200:
        raise HTTPException(400, "New password must contain between 8 and 200 characters")
    if not verify_password(current, user.passwordHash):
        raise HTTPException(400, "Current password is incorrect")
    user.passwordHash = hash_password(new)
    user.mustChangePw = False
    db.commit()
    return {"ok": True}

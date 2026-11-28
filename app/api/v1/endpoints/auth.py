from datetime import datetime, timedelta
import re
import secrets
from fastapi import APIRouter, Depends, Request, Response, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session as DBSession
from app.api.deps import get_current_user, client_ip
from app.core.config import settings
from app.core.security import hash_password, hash_session_token, new_session_token, verify_password
from app.db.session import get_db
from app.models import AuditLog, Session, User, Student, Teacher, Administrator, SchoolClass, SchoolSetting, Role, School
from app.core.time import utcnow
from app.services.audit import write_audit

router = APIRouter(prefix="/auth", tags=["Authentication"])

class LoginInput(BaseModel):
    loginId: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=200)
    rememberMe: bool = True

class StudentRegistrationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    studentCode: str | None = Field(default=None, min_length=2, max_length=40)
    username: str | None = Field(default=None, min_length=2, max_length=60)
    fullName: str = Field(min_length=2, max_length=120)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=40)
    classId: str
    schoolCode: str | None = Field(default=None, min_length=4, max_length=40)
    classArm: str | None = Field(default=None, max_length=40)
    academicSession: str | None = Field(default=None, max_length=32)
    gender: str | None = Field(default=None, pattern="^(M|F)$")
    password: str = Field(min_length=8, max_length=100)

    @field_validator("fullName")
    @classmethod
    def normalize_full_name(cls, value: str) -> str:
        normalized = value.strip()
        if len(normalized) < 2:
            raise ValueError("Full name is required")
        return normalized

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().lower()
        if not normalized:
            return None
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized):
            raise ValueError("Enter a valid email address")
        return normalized

class SchoolRegistrationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=200)
    abbreviation: str | None = Field(default=None, max_length=40)
    schoolType: str = Field(default="PRIVATE", max_length=80)
    country: str = Field(min_length=2, max_length=120)
    state: str | None = Field(default=None, max_length=120)
    lga: str | None = Field(default=None, max_length=120)
    address: str | None = Field(default=None, max_length=1000)
    phone: str | None = Field(default=None, max_length=40)
    email: str | None = Field(default=None, max_length=254)
    website: str | None = Field(default=None, max_length=2048)
    logoUrl: str | None = Field(default=None, max_length=2048)
    motto: str | None = Field(default=None, max_length=240)
    adminFullName: str = Field(min_length=2, max_length=160)
    adminEmail: str = Field(min_length=5, max_length=254)
    adminPhone: str | None = Field(default=None, max_length=40)
    password: str = Field(min_length=8, max_length=100)

    @field_validator("name", "country", "adminFullName")
    @classmethod
    def normalize_required_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("This field is required")
        if len(normalized) < 2:
            raise ValueError("This field must contain at least two characters")
        return normalized

    @field_validator("email", "adminEmail")
    @classmethod
    def normalize_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized):
            raise ValueError("Enter a valid email address")
        return normalized

    @field_validator("schoolType")
    @classmethod
    def validate_school_type(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in {"PRIVATE", "PUBLIC", "PRIMARY", "JUNIOR_SECONDARY", "SENIOR_SECONDARY", "COMBINED", "OTHER"}:
            raise ValueError("Choose a valid school type")
        return normalized

class TeacherRegistrationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fullName: str = Field(min_length=2, max_length=160)
    email: str = Field(min_length=5, max_length=254)
    phone: str | None = Field(default=None, max_length=40)
    password: str = Field(min_length=8, max_length=100)
    schoolCode: str = Field(min_length=4, max_length=40)
    subjects: list[str] = Field(default_factory=list, max_length=20)
    department: str | None = Field(default=None, max_length=120)

    @field_validator("fullName")
    @classmethod
    def normalize_full_name(cls, value: str) -> str:
        normalized = value.strip()
        if len(normalized) < 2:
            raise ValueError("Full name is required")
        return normalized

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized):
            raise ValueError("Enter a valid email address")
        return normalized

def validate_registration_password(password: str) -> None:
    if not any(char.isupper() for char in password) or not any(char.islower() for char in password) or not any(char.isdigit() for char in password):
        raise HTTPException(status_code=400, detail="Password must include upper, lower, and numeric characters")

def available_school(db: DBSession, code: str) -> School:
    school = db.scalar(select(School).where(School.code == code.strip().upper()))
    if not school:
        raise HTTPException(status_code=404, detail="We couldn't find a school associated with this school code. Please verify it.")
    if school.accessStatus not in {"ACTIVE", "TRIAL"}:
        raise HTTPException(status_code=403, detail="This school is not currently accepting registrations")
    return school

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
    if not user or not verify_password(data.password, user.passwordHash):
        write_audit(db, "LOGIN_FAIL", {"loginId": login_id}, ip=client_ip(request))
        db.commit()
        raise HTTPException(status_code=401, detail="Wrong ID or password")
    if not user.active or not user.approved or user.accountStatus != "ACTIVE":
        if user.accountStatus == "PENDING":
            raise HTTPException(status_code=403, detail="Your registration is awaiting approval.")
        if user.accountStatus == "REJECTED":
            raise HTTPException(status_code=403, detail="Your registration was not approved. Please contact your school administrator.")
        raise HTTPException(status_code=403, detail="Your account is not active. Please contact your administrator.")
    if user.schoolId and user.role != Role.SUPER_ADMIN:
        school = db.get(School, user.schoolId)
        if not school or school.accessStatus in {"PENDING", "REJECTED", "SUSPENDED", "EXPIRED"}:
            raise HTTPException(status_code=403, detail="Your school account is not currently active.")
    token = new_session_token()
    db.add(Session(id=hash_session_token(token), userId=user.id, expiresAt=utcnow() + timedelta(days=settings.session_days)))
    write_audit(db, "LOGIN", {}, user.id, client_ip(request))
    db.commit()
    response.set_cookie(settings.session_cookie_name, token,
                        max_age=settings.session_days * 86400 if data.rememberMe else None,
                        httponly=True, secure=settings.cookie_secure, samesite=settings.cookie_samesite, path="/")
    return {"role": user.role.value, "mustChangePw": user.mustChangePw}

@router.get("/registration-options")
def registration_options(schoolCode: str | None = None, db: DBSession = Depends(get_db)):
    school = available_school(db, schoolCode) if schoolCode else None
    settings_row = db.scalar(select(SchoolSetting).where(
        SchoolSetting.schoolId == (school.id if school else None)
    ).order_by(SchoolSetting.id).limit(1))
    settings = settings_row.settings if settings_row and isinstance(settings_row.settings, dict) else {}
    enabled = settings.get("studentRegistrationEnabled", True) is True
    classes_stmt = select(SchoolClass).order_by(SchoolClass.name)
    if school:
        classes_stmt = classes_stmt.where(SchoolClass.schoolId == school.id)
    else:
        classes_stmt = classes_stmt.where(SchoolClass.schoolId.is_(None))
    classes = db.scalars(classes_stmt).all() if enabled else []
    return {"enabled": enabled,
            "requiresApproval": settings.get("studentRegistrationRequiresApproval", True) is True,
            "requireEmail": settings.get("requireEmail", False) is True,
            "requireStudentId": settings.get("requireStudentId", True) is True,
            "school": {"name": school.name, "code": school.code} if school else None,
            "classes": [{"id": row.id, "name": row.name, "category": row.category} for row in classes]}

@router.get("/schools/validate-code/{code}")
def validate_school_code(code: str, db: DBSession = Depends(get_db)):
    school = available_school(db, code)
    return {"valid": True, "school": {"name": school.name, "code": school.code}}

@router.post("/register-school", status_code=201)
def register_school(data: SchoolRegistrationInput, request: Request, db: DBSession = Depends(get_db)):
    name = data.name.strip()
    admin_email = data.adminEmail
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="School name is required")
    if db.scalar(select(School.id).where(func.lower(School.name) == name.lower())):
        raise HTTPException(status_code=409, detail="A school with this name is already registered")
    if db.scalar(select(User.id).where(func.lower(User.email) == admin_email)):
        raise HTTPException(status_code=409, detail="Administrator email is already registered")
    validate_registration_password(data.password)
    base_slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "school"
    slug = base_slug[:120]
    while db.scalar(select(School.id).where(School.slug == slug)):
        suffix = secrets.token_hex(3)
        slug = f"{base_slug[:112]}-{suffix}"
    code = f"BB-SCH-{secrets.token_hex(4).upper()}"
    while db.scalar(select(School.id).where(School.code == code)):
        code = f"BB-SCH-{secrets.token_hex(4).upper()}"
    school = School(
        name=name, abbreviation=data.abbreviation.strip() if data.abbreviation else None,
        code=code, slug=slug, schoolType=data.schoolType.strip().upper(),
        country=data.country.strip(), state=data.state.strip() if data.state else None,
        lga=data.lga.strip() if data.lga else None, address=data.address.strip() if data.address else None,
        phone=data.phone.strip() if data.phone else None, email=data.email,
        website=data.website.strip() if data.website else None, logoUrl=data.logoUrl.strip() if data.logoUrl else None,
        motto=data.motto.strip() if data.motto else None,
        accessStatus="PENDING", subscriptionPlan="TRIAL", features={},
    )
    db.add(school)
    db.flush()
    login_id = f"bb-s-{secrets.token_hex(10)}"
    user = User(
        loginId=login_id, email=admin_email, phone=data.adminPhone.strip() if data.adminPhone else None,
        passwordHash=hash_password(data.password), role=Role.SCHOOL_ADMIN,
        active=False, approved=False, accountStatus="PENDING", schoolId=school.id,
    )
    db.add(user)
    db.flush()
    db.add(Administrator(userId=user.id, fullName=data.adminFullName.strip()))
    write_audit(db, "SCHOOL_REGISTRATION_SUBMITTED", {"schoolId": school.id, "schoolCode": school.code},
                ip=client_ip(request), school_id=school.id)
    db.commit()
    return {
        "status": "PENDING",
        "school": {"name": school.name, "code": school.code},
        "administrator": {"email": user.email},
        "message": "Your school registration has been received and is awaiting platform approval.",
    }

@router.post("/register-teacher", status_code=201)
def register_teacher(data: TeacherRegistrationInput, request: Request, db: DBSession = Depends(get_db)):
    school = available_school(db, data.schoolCode)
    if db.scalar(select(User.id).where(func.lower(User.email) == data.email)):
        raise HTTPException(status_code=409, detail="Email is already registered")
    validate_registration_password(data.password)
    user = User(
        loginId=f"bb-t-{secrets.token_hex(10)}", email=data.email,
        phone=data.phone.strip() if data.phone else None,
        passwordHash=hash_password(data.password), role=Role.TEACHER,
        active=False, approved=False, accountStatus="PENDING", schoolId=school.id,
    )
    db.add(user)
    db.flush()
    teacher = Teacher(
        userId=user.id, fullName=data.fullName.strip(), schoolId=school.id,
        department=data.department.strip() if data.department else None,
        subjects=[subject.strip() for subject in data.subjects if subject.strip()],
    )
    db.add(teacher)
    write_audit(db, "TEACHER_REGISTRATION_SUBMITTED", {"teacherId": teacher.id}, ip=client_ip(request), school_id=school.id)
    db.commit()
    return {"status": "PENDING", "message": "Your registration is awaiting approval from your school administrator."}

@router.post("/register", status_code=201)
def register_student(data: StudentRegistrationInput, request: Request, db: DBSession = Depends(get_db)):
    school = available_school(db, data.schoolCode) if data.schoolCode else None
    settings_row = db.scalar(select(SchoolSetting).where(
        SchoolSetting.schoolId == (school.id if school else None)
    ).order_by(SchoolSetting.id).limit(1))
    settings = settings_row.settings if settings_row and isinstance(settings_row.settings, dict) else {}
    if settings.get("studentRegistrationEnabled", True) is not True:
        raise HTTPException(status_code=403, detail="Student registration is currently closed")
    school_class = db.get(SchoolClass, data.classId)
    if not school_class or school_class.schoolId != (school.id if school else None):
        raise HTTPException(status_code=400, detail="Selected class does not exist")
    student_code = (data.studentCode or "").strip()
    if not student_code and settings.get("requireStudentId", True) is not True:
        student_code = f"STU-{secrets.token_hex(5).upper()}"
    requested_username = (data.username or "").strip()
    username = requested_username or student_code
    full_name = data.fullName.strip()
    email = data.email.strip().lower() if data.email else None
    if settings.get("requireStudentId", True) is True and not student_code:
        raise HTTPException(status_code=400, detail="Student ID is required")
    if settings.get("requireEmail", False) is True and not email:
        raise HTTPException(status_code=400, detail="Email is required")
    password = data.password
    validate_registration_password(password)
    school_id = school.id if school else None
    if db.scalar(select(Student.id).where(Student.studentCode == student_code, Student.schoolId == school_id)):
        raise HTTPException(status_code=409, detail="Student ID is already registered")
    if db.scalar(select(User.id).where(User.loginId == username)):
        if requested_username:
            raise HTTPException(status_code=409, detail="Username is already registered")
        username = f"{student_code}-{school.code[-4:]}" if school else ""
        if not username or db.scalar(select(User.id).where(User.loginId == username)):
            raise HTTPException(status_code=409, detail="Please choose a unique username")
    if email and db.scalar(select(User.id).where(func.lower(User.email) == email)):
        raise HTTPException(status_code=409, detail="Email is already registered")
    requires_approval = settings.get("studentRegistrationRequiresApproval", True) is True
    status = "PENDING" if requires_approval else "ACTIVE"
    user = User(loginId=username, email=email, phone=data.phone.strip() if data.phone else None,
                passwordHash=hash_password(data.password), role=Role.STUDENT,
                active=not requires_approval, approved=not requires_approval, accountStatus=status,
                schoolId=school_id)
    db.add(user)
    db.flush()
    student = Student(userId=user.id, studentCode=student_code, fullName=full_name, gender=data.gender,
                      classId=data.classId, classArm=data.classArm, academicSession=data.academicSession,
                      schoolId=school_id)
    db.add(student)
    write_audit(db, "STUDENT_SELF_REGISTER", {"studentId": student.id, "classId": data.classId},
                ip=client_ip(request), school_id=school_id)
    db.commit()
    return {
        "status": status,
        "loginId": user.loginId,
        "message": "Registration submitted for administrator approval." if requires_approval else "Registration complete.",
    }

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

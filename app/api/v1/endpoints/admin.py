import csv
import io
import random
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session as DBSession, selectinload
from app.api.deps import require_roles, client_ip
from app.core.security import hash_password, random_temporary_password
from app.db.session import get_db
from app.models import (Role, User, Administrator, Teacher, SchoolClass, Student, Subject, Topic, Question,
    QuestionOption, Difficulty, QStatus, QType, Examination, ExaminationQuestion, ExaminationSession, ExamStatus,
    SessionStatus, ExaminationResult, Session as LoginSession, AuditLog, CompetitionRound, RoundType,
    CompetitionParticipant, ClassScore, Certificate, Announcement, SchoolSetting, Leaderboard, School)
from app.services.audit import write_audit
from app.core.time import utcnow
from app.services.serializers import class_payload, student_payload, exam_payload, question_admin_payload

router = APIRouter(prefix="/admin", tags=["Administration"])
Admin = Depends(require_roles(Role.SUPER_ADMIN, Role.ADMIN, Role.SCHOOL_ADMIN))
QuizAdmin = Depends(require_roles(Role.SUPER_ADMIN, Role.ADMIN, Role.SCHOOL_ADMIN, Role.QUIZ_MANAGER))
StudentAdmin = Depends(require_roles(Role.SUPER_ADMIN, Role.ADMIN, Role.SCHOOL_ADMIN, Role.STUDENT_MANAGER))
TeacherRegistrationAdmin = Depends(require_roles(Role.SCHOOL_ADMIN))

class InputModel(BaseModel):
    pass

class ClassCreate(InputModel):
    name: str = Field(min_length=2, max_length=20)
    category: Literal["JUNIOR", "SENIOR"]

class ClassPatch(InputModel):
    name: str | None = Field(default=None, min_length=2, max_length=20)
    category: Literal["JUNIOR", "SENIOR"] | None = None
    teacherId: str | None = None

class StudentCreate(InputModel):
    studentCode: str = Field(min_length=2, max_length=40)
    username: str | None = Field(default=None, min_length=2, max_length=60)
    fullName: str = Field(min_length=2, max_length=120)
    classId: str
    gender: Literal["M", "F"] | None = None
    password: str | None = Field(default=None, min_length=6, max_length=100)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=40)
    classArm: str | None = Field(default=None, max_length=40)
    academicSession: str | None = Field(default=None, max_length=32)

class StudentPatch(InputModel):
    fullName: str | None = Field(default=None, min_length=2, max_length=120)
    classId: str | None = None
    gender: Literal["M", "F"] | None = None
    active: bool | None = None
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=40)
    classArm: str | None = Field(default=None, max_length=40)
    academicSession: str | None = Field(default=None, max_length=32)

class AdminUserCreate(InputModel):
    loginId: str = Field(min_length=2, max_length=60)
    fullName: str = Field(min_length=2, max_length=160)
    role: Role
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=40)
    password: str | None = Field(default=None, min_length=8, max_length=100)

class AdminUserPatch(InputModel):
    fullName: str | None = Field(default=None, min_length=2, max_length=160)
    role: Role | None = None
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=40)
    active: bool | None = None

class OptionInput(InputModel):
    label: Literal["A", "B", "C", "D"]
    text: str = Field(min_length=1, max_length=1000)
    isCorrect: bool

class QuestionPatch(InputModel):
    text: str | None = Field(default=None, min_length=4, max_length=5000)
    difficulty: Difficulty | None = None
    marks: int | None = Field(default=None, ge=1, le=20)
    seconds: int | None = Field(default=None, ge=1, le=600)
    explanation: str | None = None
    imageUrl: str | None = Field(default=None, max_length=2048)
    status: QStatus | None = None

class QuestionCreate(InputModel):
    text: str = Field(min_length=4, max_length=5000)
    subjectId: str
    classId: str
    topic: str | None = None
    difficulty: Difficulty
    type: QType = QType.MCQ
    marks: int = Field(default=1, ge=1, le=20)
    seconds: int | None = Field(default=None, ge=1, le=600)
    explanation: str | None = None
    imageUrl: str | None = None
    options: list[OptionInput] = Field(min_length=2, max_length=4)

class ExamCreate(InputModel):
    title: str = Field(min_length=3, max_length=160)
    classId: str
    subjectId: str | None = None
    roundId: str | None = None
    durationMin: int = Field(ge=1, le=300)
    startsAt: datetime
    endsAt: datetime
    questionCount: int = Field(ge=1, le=200)
    negativeMarking: bool = False
    shuffleQuestions: bool = True
    shuffleOptions: bool = True

    @field_validator("startsAt", "endsAt")
    @classmethod
    def normalize_datetime(cls, value: datetime) -> datetime:
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

class ExamAction(InputModel):
    action: Literal["GO_LIVE", "PAUSE", "RESUME", "CLOSE", "PUBLISH_RESULTS", "CANCEL", "EXTEND"]
    minutes: int | None = Field(default=None, ge=1, le=300)

class TeacherCreate(InputModel):
    loginId: str = Field(min_length=2, max_length=60)
    fullName: str = Field(min_length=2, max_length=160)
    password: str | None = Field(default=None, min_length=8, max_length=100)

class RoundParticipantsInput(InputModel):
    studentIds: list[str] = Field(min_length=1, max_length=500)

class CertificateCreate(InputModel):
    studentId: str
    achievement: str = Field(min_length=2, max_length=240)

class RoundCreate(InputModel):
    name: str = Field(min_length=2, max_length=160)
    type: RoundType
    orderNo: int = Field(ge=1)
    advanceCount: int | None = Field(default=None, ge=1)
    tieBreakers: dict | list | None = None
    classAggregation: Literal["AVG_PERCENT"] = "AVG_PERCENT"


def conflict(message: str):
    raise HTTPException(409, message)

ADMIN_ACCOUNT_ROLES = {Role.SUPER_ADMIN, Role.ADMIN, Role.QUIZ_MANAGER, Role.STUDENT_MANAGER}


def user_account_payload(user: User):
    profile = user.admin or user.teacher or user.student
    student_payload = None
    if user.student:
        student_payload = {
            "studentCode": user.student.studentCode,
            "classId": user.student.classId,
            "classArm": user.student.classArm,
            "academicSession": user.student.academicSession,
            "className": user.student.schoolClass.name if user.student.schoolClass else None,
        }
    return {
        "id": user.id,
        "loginId": user.loginId,
        "fullName": profile.fullName if profile else user.loginId,
        "email": user.email,
        "phone": user.phone,
        "role": user.role.value,
        "active": user.active,
        "approved": user.approved,
        "accountStatus": user.accountStatus,
        "mustChangePw": user.mustChangePw,
        "createdAt": user.createdAt,
        "updatedAt": user.updatedAt,
        "student": student_payload,
    }


def active_super_admin_count(db: DBSession) -> int:
    return db.scalar(select(func.count(User.id)).where(
        User.role == Role.SUPER_ADMIN, User.active.is_(True), User.accountStatus == "ACTIVE"
    )) or 0


@router.get("/users")
def list_users(q: str = "", role: Role | None = None, status: str | None = None, page: int = 1,
               classId: str | None = None, classArm: str | None = None, academicSession: str | None = None,
               db: DBSession = Depends(get_db), admin=Admin):
    page = max(1, page)
    page_size = 50
    stmt = select(User).options(selectinload(User.admin), selectinload(User.teacher), selectinload(User.student))
    if admin.role == Role.SCHOOL_ADMIN:
        if not admin.schoolId:
            raise HTTPException(403, "School account is not assigned to a school")
        stmt = stmt.where(User.schoolId == admin.schoolId)
    if role:
        stmt = stmt.where(User.role == role)
    if status:
        if status not in {"ACTIVE", "PENDING", "SUSPENDED", "REJECTED"}:
            raise HTTPException(status_code=400, detail="Invalid account status")
        stmt = stmt.where(User.accountStatus == status)
    if classId or classArm or academicSession:
        stmt = stmt.join(Student, Student.userId == User.id)
        if classId:
            stmt = stmt.where(Student.classId == classId)
        if classArm:
            stmt = stmt.where(Student.classArm == classArm)
        if academicSession:
            stmt = stmt.where(Student.academicSession == academicSession)
    if q.strip():
        term = f"%{q.strip()}%"
        stmt = stmt.outerjoin(Administrator, Administrator.userId == User.id).outerjoin(
            Teacher, Teacher.userId == User.id
        ).outerjoin(Student, Student.userId == User.id).where(or_(
            User.loginId.ilike(term), User.email.ilike(term),
            Administrator.fullName.ilike(term), Teacher.fullName.ilike(term), Student.fullName.ilike(term),
        ))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(User.createdAt.desc()).offset((page - 1) * page_size).limit(page_size)).unique().all()
    return {"rows": [user_account_payload(user) for user in rows], "total": total, "page": page, "pageSize": page_size}


@router.get("/users/stats")
def user_stats(db: DBSession = Depends(get_db), _admin=Admin):
    return {
        "total": db.scalar(select(func.count(User.id))) or 0,
        "students": db.scalar(select(func.count(User.id)).where(User.role == Role.STUDENT)) or 0,
        "administrators": db.scalar(select(func.count(User.id)).where(User.role.in_(ADMIN_ACCOUNT_ROLES))) or 0,
        "teachers": db.scalar(select(func.count(User.id)).where(User.role == Role.TEACHER)) or 0,
        "pending": db.scalar(select(func.count(User.id)).where(User.accountStatus == "PENDING")) or 0,
        "suspended": db.scalar(select(func.count(User.id)).where(User.accountStatus == "SUSPENDED")) or 0,
        "active": db.scalar(select(func.count(User.id)).where(User.accountStatus == "ACTIVE")) or 0,
    }


@router.post("/users", status_code=201)
def create_admin_user(data: AdminUserCreate, request: Request, db: DBSession = Depends(get_db), admin=Admin):
    login_id = data.loginId.strip()
    email = data.email.strip().lower() if data.email else None
    if data.role not in ADMIN_ACCOUNT_ROLES:
        raise HTTPException(status_code=400, detail="Choose an administrator role")
    if data.role == Role.SUPER_ADMIN and admin.role != Role.SUPER_ADMIN:
        raise HTTPException(status_code=403, detail="Only a Super Admin can create another Super Admin")
    if db.scalar(select(User.id).where(User.loginId == login_id)):
        conflict("Login ID already exists")
    if email and db.scalar(select(User.id).where(func.lower(User.email) == email)):
        conflict("Email is already registered")
    password = data.password or random_temporary_password()
    user = User(loginId=login_id, email=email, phone=data.phone.strip() if data.phone else None,
                passwordHash=hash_password(password), role=data.role, mustChangePw=data.password is None)
    db.add(user)
    db.flush()
    db.add(Administrator(userId=user.id, fullName=data.fullName.strip()))
    write_audit(db, "ADMIN_USER_CREATE", {"userId": user.id, "role": data.role.value}, admin.id, client_ip(request))
    db.commit()
    return {"id": user.id, "loginId": user.loginId, "role": user.role.value,
            "temporaryPassword": password if data.password is None else None}


@router.patch("/users/{user_id}")
def update_admin_user(user_id: str, data: AdminUserPatch, request: Request,
                      db: DBSession = Depends(get_db), admin=Admin):
    user = db.scalar(select(User).options(selectinload(User.admin), selectinload(User.teacher),
                                           selectinload(User.student)).where(User.id == user_id))
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")
    changes = data.model_dump(exclude_unset=True)
    requested_role = changes.get("role")
    if requested_role is not None:
        if requested_role not in ADMIN_ACCOUNT_ROLES:
            raise HTTPException(status_code=400, detail="Choose an administrator role")
        if user.id == admin.id and requested_role != user.role:
            raise HTTPException(status_code=400, detail="You cannot change your own role")
        if (user.role == Role.SUPER_ADMIN or requested_role == Role.SUPER_ADMIN) and admin.role != Role.SUPER_ADMIN:
            raise HTTPException(status_code=403, detail="Only a Super Admin can manage Super Admin accounts")
        if user.role == Role.SUPER_ADMIN and requested_role != Role.SUPER_ADMIN and active_super_admin_count(db) <= 1:
            conflict("At least one active Super Admin must remain")
        user.role = requested_role
        if not user.admin:
            db.add(Administrator(userId=user.id, fullName=user.loginId))
    if "email" in changes:
        email = changes["email"].strip().lower() if changes["email"] else None
        if email and db.scalar(select(User.id).where(func.lower(User.email) == email, User.id != user.id)):
            conflict("Email is already registered")
        user.email = email
    if "phone" in changes:
        user.phone = changes["phone"].strip() if changes["phone"] else None
    if "fullName" in changes:
        name = changes["fullName"].strip()
        if user.admin:
            user.admin.fullName = name
        elif user.teacher:
            user.teacher.fullName = name
        elif user.student:
            user.student.fullName = name
    if "active" in changes:
        active = changes["active"]
        if not active and user.id == admin.id:
            raise HTTPException(status_code=400, detail="You cannot suspend your own account")
        if user.accountStatus == "PENDING" and active:
            raise HTTPException(status_code=400, detail="Approve pending registrations through the registration queue")
        if user.role == Role.SUPER_ADMIN and not active and active_super_admin_count(db) <= 1:
            conflict("At least one active Super Admin must remain")
        user.active = active
        user.approved = user.approved or active
        user.accountStatus = "ACTIVE" if active else "SUSPENDED"
    if requested_role is not None or "active" in changes:
        db.query(LoginSession).filter(LoginSession.userId == user.id).delete(synchronize_session=False)
    write_audit(db, "ADMIN_USER_UPDATE", {"userId": user.id, "changes": sorted(changes)}, admin.id, client_ip(request))
    db.commit()
    return user_account_payload(user)


@router.delete("/users/{user_id}")
def deactivate_admin_user(user_id: str, request: Request, db: DBSession = Depends(get_db), admin=Admin):
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="You cannot deactivate your own account")
    if user.role == Role.SUPER_ADMIN and active_super_admin_count(db) <= 1:
        conflict("At least one active Super Admin must remain")
    user.active = False
    user.accountStatus = "SUSPENDED"
    db.query(LoginSession).filter(LoginSession.userId == user.id).delete(synchronize_session=False)
    write_audit(db, "ADMIN_USER_DEACTIVATE", {"userId": user.id}, admin.id, client_ip(request))
    db.commit()
    return {"ok": True, "accountStatus": user.accountStatus}


@router.post("/users/{user_id}/reset-password")
def reset_account_password(user_id: str, request: Request, db: DBSession = Depends(get_db), admin=Admin):
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")
    if user.role == Role.SUPER_ADMIN and admin.role != Role.SUPER_ADMIN:
        raise HTTPException(status_code=403, detail="Only a Super Admin can reset another Super Admin password")
    password = random_temporary_password()
    user.passwordHash = hash_password(password)
    user.mustChangePw = True
    db.query(LoginSession).filter(LoginSession.userId == user.id).delete(synchronize_session=False)
    write_audit(db, "ADMIN_USER_PASSWORD_RESET", {"userId": user.id}, admin.id, client_ip(request))
    db.commit()
    return {"loginId": user.loginId, "temporaryPassword": password}

@router.patch("/users/{user_id}/status")
def update_account_status(user_id: str, data: dict, request: Request, db: DBSession = Depends(get_db), admin=Admin):
    status = str(data.get("status", "")).strip().upper()
    if status not in {"ACTIVE", "SUSPENDED"}:
        raise HTTPException(status_code=400, detail="Status must be ACTIVE or SUSPENDED")
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="You cannot change your own account status")
    if user.role == Role.SUPER_ADMIN and admin.role != Role.SUPER_ADMIN:
        raise HTTPException(status_code=403, detail="Only a Super Admin can manage Super Admin accounts")
    if user.role == Role.SUPER_ADMIN and status != "ACTIVE" and active_super_admin_count(db) <= 1:
        conflict("At least one active Super Admin must remain")
    user.active = status == "ACTIVE"
    user.approved = status == "ACTIVE" or user.approved
    user.accountStatus = status
    if status == "SUSPENDED":
        db.query(LoginSession).filter(LoginSession.userId == user.id).delete(synchronize_session=False)
    write_audit(db, "ADMIN_USER_STATUS_UPDATE", {"userId": user.id, "status": status}, admin.id, client_ip(request))
    db.commit()
    return user_account_payload(user)

@router.post("/users/bulk-import")
async def bulk_import_students(file: UploadFile = File(...), mode: str = Form("preview"),
                               request: Request = None, db: DBSession = Depends(get_db),
                               admin=StudentAdmin):
    school_id = admin.schoolId if admin.role == Role.SCHOOL_ADMIN else None
    if admin.role == Role.SCHOOL_ADMIN and not school_id:
        raise HTTPException(403, "School account is not assigned to a school")
    if mode not in {"preview", "import"}:
        raise HTTPException(400, "Mode must be preview or import")
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(400, "Upload a CSV file")
    raw = await file.read()
    if len(raw) > 2_000_000:
        raise HTTPException(400, "CSV file exceeds the 2 MB size limit")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "CSV file must be UTF-8 encoded")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames:
        raise HTTPException(400, "The CSV file has no header row")

    normalized_headers = {name.strip().lower(): name for name in reader.fieldnames if name}
    rows = []
    for row_number, row in enumerate(reader, start=2):
        normalized = {str(key).strip().lower(): str(value or "").strip() for key, value in row.items()}
        full_name = normalized.get("full_name") or normalized.get("fullname") or ""
        student_code = normalized.get("student_id") or normalized.get("studentcode") or ""
        username = normalized.get("username") or student_code
        email = (normalized.get("email") or "").lower() or None
        class_name = normalized.get("class") or ""
        class_arm = normalized.get("class_arm") or normalized.get("classarm") or None
        academic_session = normalized.get("academic_session") or normalized.get("academicsession") or None
        password = normalized.get("password") or ""
        supplied_password = bool(password)
        errors = []
        if len(full_name) < 2:
            errors.append("Missing or invalid full_name")
        if len(student_code) < 2:
            errors.append("Missing or invalid student_id")
        if len(username) < 2:
            errors.append("Missing or invalid username")
        if email and ("@" not in email or "." not in email.rsplit("@", 1)[-1]):
            errors.append("Invalid email")
        if not class_name:
            errors.append("Missing class")
        if password and len(password) < 8:
            errors.append("Password must contain at least 8 characters")
        if db.scalar(select(Student.id).where(Student.studentCode == student_code, Student.schoolId == school_id)):
            errors.append("Duplicate student ID")
        if db.scalar(select(User.id).where(User.loginId == username)):
            errors.append("Duplicate username")
        if email and db.scalar(select(User.id).where(func.lower(User.email) == email)):
            errors.append("Duplicate email")
        class_stmt = select(SchoolClass).where(or_(SchoolClass.name.ilike(class_name), SchoolClass.id == class_name))
        if admin.role == Role.SCHOOL_ADMIN:
            class_stmt = class_stmt.where(SchoolClass.schoolId == school_id)
        class_row = db.scalars(class_stmt).first()
        if not class_row:
            errors.append("Class not found")
        rows.append({
            "row": row_number,
            "fullName": full_name,
            "studentCode": student_code,
            "username": username,
            "email": email,
            "className": class_row.name if class_row else class_name,
            "classId": class_row.id if class_row else None,
            "classArm": class_arm,
            "academicSession": academic_session,
            "password": password,
            "suppliedPassword": supplied_password,
            "errors": errors,
        })

    seen_codes: set[str] = set()
    seen_usernames: set[str] = set()
    seen_emails: set[str] = set()
    for row in rows:
        code = row["studentCode"]
        username = row["username"]
        email = row["email"]
        if code in seen_codes:
            row["errors"].append("Duplicate student ID in uploaded file")
        if username in seen_usernames:
            row["errors"].append("Duplicate username in uploaded file")
        if email and email in seen_emails:
            row["errors"].append("Duplicate email in uploaded file")
        seen_codes.add(code)
        seen_usernames.add(username)
        if email:
            seen_emails.add(email)

    valid = [row for row in rows if not row["errors"]]
    if mode == "preview":
        preview_rows = []
        for row in rows:
            preview_rows.append({key: value for key, value in row.items()
                                 if key not in {"password", "suppliedPassword"}})
        return {
            "total": len(rows),
            "valid": len(valid),
            "invalid": len(rows) - len(valid),
            "rows": preview_rows,
        }

    created = []
    failed = []
    for row in valid:
        password = row["password"] or random_temporary_password()
        must_change = not bool(row["password"])
        user = User(loginId=row["username"], email=row["email"], schoolId=school_id,
                    passwordHash=hash_password(password), role=Role.STUDENT,
                    mustChangePw=must_change)
        db.add(user)
        db.flush()
        student = Student(userId=user.id, studentCode=row["studentCode"], fullName=row["fullName"],
                          classId=row["classId"], classArm=row["classArm"],
                          academicSession=row["academicSession"], schoolId=school_id)
        db.add(student)
        created.append({
            "studentId": student.id,
            "studentCode": row["studentCode"],
            "username": row["username"],
            "fullName": row["fullName"],
            "password": password if must_change else None,
        })
    failed = [{**row, "password": None} for row in rows if row["errors"]]
    write_audit(db, "STUDENT_BULK_IMPORT", {"created": len(created), "failed": len(failed)},
                admin.id, client_ip(request), school_id)
    db.commit()
    return {"successfullyImported": len(created), "failed": len(failed), "created": created, "failedRows": failed}


@router.get("/registrations")
def list_pending_registrations(db: DBSession = Depends(get_db), admin=StudentAdmin):
    stmt = select(Student).join(Student.user).options(
        selectinload(Student.user), selectinload(Student.schoolClass)
    ).where(User.accountStatus == "PENDING").order_by(User.createdAt)
    if admin.role == Role.SCHOOL_ADMIN:
        if not admin.schoolId:
            raise HTTPException(403, "School account is not assigned to a school")
        stmt = stmt.where(Student.schoolId == admin.schoolId)
    rows = db.scalars(stmt).all()
    return [{"id": row.id, "studentCode": row.studentCode, "fullName": row.fullName,
             "email": row.user.email, "phone": row.user.phone, "classId": row.classId,
             "className": row.schoolClass.name, "classArm": row.classArm,
             "academicSession": row.academicSession, "createdAt": row.user.createdAt} for row in rows]


@router.post("/registrations/{student_id}/approve")
def approve_registration(student_id: str, request: Request, db: DBSession = Depends(get_db), admin=StudentAdmin):
    student = db.scalar(select(Student).options(selectinload(Student.user)).where(Student.id == student_id))
    if not student:
        raise HTTPException(status_code=404, detail="Registration not found")
    if admin.role == Role.SCHOOL_ADMIN and student.schoolId != admin.schoolId:
        raise HTTPException(status_code=404, detail="Registration not found")
    user = student.user
    if user.accountStatus != "PENDING":
        conflict("Registration is no longer pending")
    user.active = True
    user.approved = True
    user.accountStatus = "ACTIVE"
    write_audit(db, "STUDENT_REGISTRATION_APPROVED", {"studentId": student.id}, admin.id, client_ip(request), student.schoolId)
    db.commit()
    return {"ok": True, "accountStatus": user.accountStatus}


@router.post("/registrations/{student_id}/reject")
def reject_registration(student_id: str, request: Request, db: DBSession = Depends(get_db), admin=StudentAdmin):
    student = db.scalar(select(Student).options(selectinload(Student.user)).where(Student.id == student_id))
    if not student:
        raise HTTPException(status_code=404, detail="Registration not found")
    if admin.role == Role.SCHOOL_ADMIN and student.schoolId != admin.schoolId:
        raise HTTPException(status_code=404, detail="Registration not found")
    user = student.user
    if user.accountStatus != "PENDING":
        conflict("Registration is no longer pending")
    user.active = False
    user.approved = False
    user.accountStatus = "REJECTED"
    write_audit(db, "STUDENT_REGISTRATION_REJECTED", {"studentId": student.id}, admin.id, client_ip(request), student.schoolId)
    db.commit()
    return {"ok": True, "accountStatus": user.accountStatus}

@router.get("/teacher-registrations")
def list_teacher_registrations(db: DBSession = Depends(get_db), admin=TeacherRegistrationAdmin):
    if not admin.schoolId:
        raise HTTPException(403, "School account is not assigned to a school")
    rows = db.scalars(select(Teacher).join(Teacher.user).options(selectinload(Teacher.user)).where(
        Teacher.schoolId == admin.schoolId, User.accountStatus == "PENDING"
    ).order_by(User.createdAt)).all()
    return [{
        "id": row.id, "fullName": row.fullName, "email": row.user.email, "phone": row.user.phone,
        "department": row.department, "subjects": row.subjects or [], "createdAt": row.user.createdAt,
    } for row in rows]

@router.post("/teacher-registrations/{teacher_id}/approve")
def approve_teacher_registration(teacher_id: str, request: Request, db: DBSession = Depends(get_db),
                                admin=TeacherRegistrationAdmin):
    teacher = db.scalar(select(Teacher).options(selectinload(Teacher.user)).where(
        Teacher.id == teacher_id, Teacher.schoolId == admin.schoolId
    ))
    if not teacher or teacher.user.accountStatus != "PENDING":
        raise HTTPException(404, "Registration not found")
    teacher.user.active = True
    teacher.user.approved = True
    teacher.user.accountStatus = "ACTIVE"
    write_audit(db, "TEACHER_REGISTRATION_APPROVED", {"teacherId": teacher.id}, admin.id,
                client_ip(request), teacher.schoolId)
    db.commit()
    return {"ok": True, "accountStatus": "ACTIVE"}

@router.post("/teacher-registrations/{teacher_id}/reject")
def reject_teacher_registration(teacher_id: str, request: Request, db: DBSession = Depends(get_db),
                                admin=TeacherRegistrationAdmin):
    teacher = db.scalar(select(Teacher).options(selectinload(Teacher.user)).where(
        Teacher.id == teacher_id, Teacher.schoolId == admin.schoolId
    ))
    if not teacher or teacher.user.accountStatus != "PENDING":
        raise HTTPException(404, "Registration not found")
    teacher.user.active = False
    teacher.user.approved = False
    teacher.user.accountStatus = "REJECTED"
    db.query(LoginSession).filter(LoginSession.userId == teacher.userId).delete(synchronize_session=False)
    write_audit(db, "TEACHER_REGISTRATION_REJECTED", {"teacherId": teacher.id}, admin.id,
                client_ip(request), teacher.schoolId)
    db.commit()
    return {"ok": True, "accountStatus": "REJECTED"}


@router.get("/teachers")
def list_teachers(db: DBSession = Depends(get_db), admin=Admin):
    stmt = select(Teacher).options(selectinload(Teacher.user), selectinload(Teacher.classes)).order_by(Teacher.fullName)
    if admin.role == Role.SCHOOL_ADMIN:
        if not admin.schoolId:
            raise HTTPException(403, "School account is not assigned to a school")
        stmt = stmt.where(Teacher.schoolId == admin.schoolId)
    rows = db.scalars(stmt).all()
    return [{"id": row.id, "userId": row.userId, "fullName": row.fullName, "loginId": row.user.loginId,
             "email": row.user.email, "active": row.user.active, "accountStatus": row.user.accountStatus,
             "department": row.department, "subjects": row.subjects or [],
             "classes": [{"id": c.id, "name": c.name} for c in row.classes]} for row in rows]

@router.post("/teachers", status_code=201)
def create_teacher(data: TeacherCreate, request: Request, db: DBSession = Depends(get_db), admin=Admin):
    login_id = data.loginId.strip(); full_name = data.fullName.strip()
    if len(login_id) < 2 or len(full_name) < 2: raise HTTPException(400, "Teacher login ID and full name are required")
    if db.scalar(select(User).where(User.loginId == login_id)): conflict("Login ID already exists")
    password = data.password or random_temporary_password()
    school_id = admin.schoolId if admin.role == Role.SCHOOL_ADMIN else None
    if admin.role == Role.SCHOOL_ADMIN and not school_id:
        raise HTTPException(403, "School account is not assigned to a school")
    user = User(loginId=login_id, passwordHash=hash_password(password), role=Role.TEACHER,
                schoolId=school_id, mustChangePw=data.password is None)
    db.add(user); db.flush()
    teacher = Teacher(userId=user.id, fullName=full_name, schoolId=school_id); db.add(teacher)
    write_audit(db, "TEACHER_CREATE", {"loginId": login_id}, admin.id, client_ip(request)); db.commit(); db.refresh(teacher)
    return {"id": teacher.id, "loginId": user.loginId, "fullName": teacher.fullName, "password": None if data.password else password}

@router.get("/topics")
def list_topics(subjectId: str | None = None, db: DBSession = Depends(get_db), _admin=QuizAdmin):
    stmt = select(Topic).options(selectinload(Topic.subject)).order_by(Topic.name)
    if subjectId: stmt = stmt.where(Topic.subjectId == subjectId)
    return [{"id": row.id, "name": row.name, "subjectId": row.subjectId, "subject": {"id": row.subject.id, "name": row.subject.name}} for row in db.scalars(stmt).all()]

@router.post("/topics", status_code=201)
def create_topic(data: dict, db: DBSession = Depends(get_db), admin=QuizAdmin):
    name = str(data.get("name", "")).strip(); subject_id = str(data.get("subjectId", ""))
    if not name or not subject_id: raise HTTPException(400, "Topic name and subject are required")
    if not db.get(Subject, subject_id): raise HTTPException(400, "Subject not found")
    existing = db.scalar(select(Topic).where(Topic.subjectId == subject_id, Topic.name == name))
    if existing: return {"id": existing.id, "name": existing.name, "subjectId": existing.subjectId}
    row = Topic(name=name, subjectId=subject_id); db.add(row); write_audit(db, "TOPIC_CREATE", {"name": name, "subjectId": subject_id}, admin.id); db.commit(); db.refresh(row)
    return {"id": row.id, "name": row.name, "subjectId": row.subjectId}

@router.patch("/questions/{question_id}")
def update_question(question_id: str, data: QuestionPatch, request: Request, db: DBSession = Depends(get_db), admin=QuizAdmin):
    row = db.get(Question, question_id)
    if not row: raise HTTPException(404, "Question not found")
    changes = data.model_dump(exclude_unset=True)
    for key in ("text", "difficulty", "marks", "status"):
        if key in changes and changes[key] is None: raise HTTPException(400, f"{key} cannot be null")
    if "text" in changes:
        changes["text"] = (changes["text"] or "").strip()
        if len(changes["text"]) < 4: raise HTTPException(400, "Question text is required")
    for key, value in changes.items(): setattr(row, key, value)
    write_audit(db, "QUESTION_UPDATE", {"questionId": question_id, **{k: (v.value if hasattr(v, "value") else v) for k, v in changes.items()}}, admin.id, client_ip(request)); db.commit()
    return {"id": row.id, "status": row.status.value}

@router.delete("/questions/{question_id}")
def delete_question(question_id: str, request: Request, db: DBSession = Depends(get_db), admin=QuizAdmin):
    row = db.get(Question, question_id)
    if not row:
        raise HTTPException(404, "Question not found")
    if db.scalar(select(ExaminationQuestion.id).where(ExaminationQuestion.questionId == question_id)):
        raise HTTPException(409, "Question is linked to an examination")
    db.delete(row)
    write_audit(db, "QUESTION_DELETE", {"questionId": question_id}, admin.id, client_ip(request))
    db.commit()
    return {"ok": True}

@router.get("/rounds/{round_id}/participants")
def list_round_participants(round_id: str, db: DBSession = Depends(get_db), _admin=QuizAdmin):
    if not db.get(CompetitionRound, round_id): raise HTTPException(404, "Competition round not found")
    rows = db.scalars(select(CompetitionParticipant).options(selectinload(CompetitionParticipant.student).selectinload(Student.schoolClass)).where(CompetitionParticipant.roundId == round_id).order_by(CompetitionParticipant.studentId)).all()
    return [{"id": row.id, "studentId": row.studentId, "qualified": row.qualified, "student": {"id": row.student.id, "studentCode": row.student.studentCode, "fullName": row.student.fullName, "class": row.student.schoolClass.name}} for row in rows]

@router.post("/rounds/{round_id}/participants", status_code=201)
def add_round_participants(round_id: str, data: RoundParticipantsInput, request: Request, db: DBSession = Depends(get_db), admin=QuizAdmin):
    if not db.get(CompetitionRound, round_id): raise HTTPException(404, "Competition round not found")
    added = 0
    for student_id in set(data.studentIds):
        if not db.get(Student, student_id): continue
        existing = db.scalar(select(CompetitionParticipant).where(CompetitionParticipant.roundId == round_id, CompetitionParticipant.studentId == student_id))
        if not existing: db.add(CompetitionParticipant(roundId=round_id, studentId=student_id)); added += 1
    write_audit(db, "ROUND_PARTICIPANTS_ADD", {"roundId": round_id, "added": added}, admin.id, client_ip(request)); db.commit()
    return {"added": added}

@router.patch("/rounds/{round_id}/participants/{student_id}")
def update_round_participant(round_id: str, student_id: str, data: dict, db: DBSession = Depends(get_db), admin=QuizAdmin):
    row = db.scalar(select(CompetitionParticipant).where(CompetitionParticipant.roundId == round_id, CompetitionParticipant.studentId == student_id))
    if not row: raise HTTPException(404, "Competition participant not found")
    row.qualified = bool(data.get("qualified")); db.commit()
    return {"roundId": round_id, "studentId": student_id, "qualified": row.qualified}

@router.post("/class-scores/recalculate")
def recalculate_class_scores(data: dict, db: DBSession = Depends(get_db), admin=QuizAdmin):
    round_id = data.get("roundId")
    if round_id:
        round_row = db.get(CompetitionRound, round_id)
        if not round_row: raise HTTPException(404, "Competition round not found")
        if round_row.classAggregation != "AVG_PERCENT": raise HTTPException(400, f"Class aggregation {round_row.classAggregation} is not implemented")
    stmt = select(ExaminationResult).join(ExaminationResult.exam).options(selectinload(ExaminationResult.student)).where(ExaminationResult.published.is_(True))
    if round_id:
        stmt = stmt.where(Examination.roundId == round_id)
        participant_ids = db.scalars(select(CompetitionParticipant.studentId).where(CompetitionParticipant.roundId == round_id)).all()
        if participant_ids:
            stmt = stmt.where(ExaminationResult.studentId.in_(participant_ids))
    results = db.scalars(stmt).all()
    grouped: dict[str, dict[str, list[float]]] = {}
    for result in results:
        grouped.setdefault(result.student.classId, {}).setdefault(result.studentId, []).append((result.score / result.total * 100) if result.total else 0.0)
    db.query(ClassScore).filter(ClassScore.roundId == round_id).delete(synchronize_session=False)
    summaries = []
    for class_id, student_scores in grouped.items():
        student_averages = [sum(scores) / len(scores) for scores in student_scores.values()]
        average = sum(student_averages) / len(student_averages) if student_averages else 0.0
        participants = len(student_averages)
        db.add(ClassScore(classId=class_id, roundId=round_id, avgPercent=average, participants=participants, points=average))
        summaries.append({"classId": class_id, "avgPercent": round(average, 2), "participants": participants, "points": round(average, 2)})
    write_audit(db, "CLASS_SCORES_RECALCULATE", {"roundId": round_id, "classes": len(summaries)}, admin.id); db.commit()
    return sorted(summaries, key=lambda row: (-row["points"], row["classId"]))

@router.get("/certificates")
def list_certificates(db: DBSession = Depends(get_db), _admin=StudentAdmin):
    rows = db.scalars(select(Certificate).options(selectinload(Certificate.student)).order_by(Certificate.issuedAt.desc())).all()
    return [{"id": row.id, "code": row.code, "studentId": row.studentId, "studentName": row.student.fullName, "studentCode": row.student.studentCode, "achievement": row.achievement, "issuedAt": row.issuedAt} for row in rows]

@router.post("/certificates", status_code=201)
def issue_certificate(data: CertificateCreate, request: Request, db: DBSession = Depends(get_db), admin=StudentAdmin):
    student = db.get(Student, data.studentId)
    if not student: raise HTTPException(404, "Student not found")
    code = uuid4().hex[:12].upper()
    row = Certificate(code=code, studentId=data.studentId, achievement=data.achievement)
    db.add(row); write_audit(db, "CERTIFICATE_ISSUE", {"studentId": data.studentId, "code": code}, admin.id, client_ip(request)); db.commit(); db.refresh(row)
    return {"id": row.id, "code": row.code, "studentId": row.studentId, "achievement": row.achievement, "issuedAt": row.issuedAt}

@router.get("/overview")
def overview(db: DBSession = Depends(get_db), _admin=Admin):
    return {
        "students": db.scalar(select(func.count()).select_from(Student)) or 0,
        "classes": db.scalar(select(func.count()).select_from(SchoolClass)) or 0,
        "examinations": db.scalar(select(func.count()).select_from(Examination)) or 0,
        "questions": db.scalar(select(func.count()).select_from(Question)) or 0,
        "activeExaminations": db.scalar(select(func.count()).select_from(Examination).where(Examination.status == ExamStatus.LIVE)) or 0,
        "publishedResults": db.scalar(select(func.count()).select_from(ExaminationResult).where(ExaminationResult.published.is_(True))) or 0,
    }

@router.get("/classes")
def list_classes(db: DBSession = Depends(get_db), admin=StudentAdmin):
    stmt = select(SchoolClass).options(selectinload(SchoolClass.teacher), selectinload(SchoolClass.students)).order_by(SchoolClass.name)
    if admin.role == Role.SCHOOL_ADMIN:
        stmt = stmt.where(SchoolClass.schoolId == admin.schoolId)
    rows = db.scalars(stmt).all()
    return [class_payload(row, len(row.students)) for row in rows]

@router.post("/classes", status_code=201)
def create_class(data: ClassCreate, request: Request, db: DBSession = Depends(get_db), admin=StudentAdmin):
    class_name = data.name.strip()
    if len(class_name) < 2: raise HTTPException(400, "Class name is required")
    school_id = admin.schoolId if admin.role == Role.SCHOOL_ADMIN else None
    existing_stmt = select(SchoolClass).where(SchoolClass.name == class_name)
    if school_id:
        existing_stmt = existing_stmt.where(SchoolClass.schoolId == school_id)
    if db.scalar(existing_stmt):
        conflict("A class with this name already exists")
    if admin.role == Role.SCHOOL_ADMIN and not school_id:
        raise HTTPException(403, "School account is not assigned to a school")
    row = SchoolClass(name=class_name, category=data.category, schoolId=school_id)
    db.add(row)
    write_audit(db, "CLASS_CREATE", data.model_dump(), admin.id, client_ip(request))
    db.commit(); db.refresh(row)
    return class_payload(row, 0)

@router.patch("/classes/{class_id}")
def update_class(class_id: str, data: ClassPatch, request: Request, db: DBSession = Depends(get_db), admin=StudentAdmin):
    row = db.get(SchoolClass, class_id)
    if not row: raise HTTPException(404, "Class not found")
    values = data.model_dump(exclude_unset=True)
    if "name" in values:
        values["name"] = (values["name"] or "").strip()
        if len(values["name"]) < 2: raise HTTPException(400, "Class name is required")
        if values["name"] != row.name and db.scalar(select(SchoolClass).where(SchoolClass.name == values["name"])):
            conflict("A class with this name already exists")
    if values.get("teacherId") and not db.get(Teacher, values["teacherId"]):
        raise HTTPException(400, "Teacher not found")
    for key, value in values.items(): setattr(row, key, value)
    write_audit(db, "CLASS_UPDATE", {"id": class_id, **values}, admin.id, client_ip(request))
    db.commit(); db.refresh(row)
    return class_payload(row)

@router.delete("/classes/{class_id}")
def delete_class(class_id: str, request: Request, db: DBSession = Depends(get_db), admin=StudentAdmin):
    row = db.get(SchoolClass, class_id)
    if not row: raise HTTPException(404, "Class not found")
    if row.students or row.exams: conflict("This class has students or exams. Move or remove them first.")
    db.delete(row); write_audit(db, "CLASS_DELETE", {"id": class_id}, admin.id, client_ip(request)); db.commit()
    return {"ok": True}

@router.get("/students")
def list_students(q: str = "", classId: str = "", sort: Literal["fullName", "studentCode", "class"] = "fullName", dir: Literal["asc", "desc"] = "asc", page: int = 1, db: DBSession = Depends(get_db), admin=StudentAdmin):
    page = max(1, page); page_size = 20
    stmt = select(Student).join(Student.user).join(Student.schoolClass).options(selectinload(Student.user), selectinload(Student.schoolClass))
    if admin.role == Role.SCHOOL_ADMIN:
        if not admin.schoolId:
            raise HTTPException(403, "School account is not assigned to a school")
        stmt = stmt.where(Student.schoolId == admin.schoolId)
    if classId: stmt = stmt.where(Student.classId == classId)
    if q.strip():
        term = f"%{q.strip()}%"
        stmt = stmt.where(or_(Student.fullName.ilike(term), Student.studentCode.ilike(term)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    order_col = SchoolClass.name if sort == "class" else getattr(Student, sort)
    stmt = stmt.order_by(order_col.desc() if dir == "desc" else order_col.asc()).offset((page - 1) * page_size).limit(page_size)
    rows = db.scalars(stmt).all()
    return {"rows": [{**student_payload(s), "classId": s.classId} for s in rows], "total": total, "page": page, "pageSize": page_size}

@router.post("/students", status_code=201)
def create_student(data: StudentCreate, request: Request, db: DBSession = Depends(get_db), admin=StudentAdmin):
    student_code = data.studentCode.strip(); full_name = data.fullName.strip()
    username = (data.username or "").strip() or student_code
    school_id = admin.schoolId if admin.role == Role.SCHOOL_ADMIN else None
    if admin.role == Role.SCHOOL_ADMIN and not school_id:
        raise HTTPException(403, "School account is not assigned to a school")
    if len(student_code) < 2 or len(full_name) < 2: raise HTTPException(400, "Student ID and full name are required")
    school_class = db.get(SchoolClass, data.classId)
    if not school_class or (admin.role == Role.SCHOOL_ADMIN and school_class.schoolId != school_id):
        raise HTTPException(400, "Selected class does not exist")
    if db.scalar(select(User).where(User.loginId == username)):
        conflict("Username already exists")
    if db.scalar(select(Student).where(Student.studentCode == student_code, Student.schoolId == school_id)):
        conflict("Student ID already exists")
    if data.email and db.scalar(select(User.id).where(func.lower(User.email) == data.email.strip().lower())):
        conflict("Email already exists")
    password = data.password or random_temporary_password()
    email = data.email.strip().lower() if data.email else None
    user = User(loginId=username, email=email, phone=data.phone, schoolId=school_id,
                passwordHash=hash_password(password), role=Role.STUDENT, mustChangePw=data.password is None)
    db.add(user); db.flush()
    student = Student(userId=user.id, studentCode=student_code, fullName=full_name, gender=data.gender,
                      classId=data.classId, classArm=data.classArm, academicSession=data.academicSession,
                      schoolId=school_id)
    db.add(student); db.flush()
    write_audit(db, "STUDENT_CREATE", {"studentCode": student_code, "classId": data.classId},
                admin.id, client_ip(request), school_id)
    db.commit()
    return {"id": student.id, "studentCode": student.studentCode, "password": None if data.password else password}

@router.patch("/students/{student_id}")
def update_student(student_id: str, data: StudentPatch, request: Request, db: DBSession = Depends(get_db), admin=StudentAdmin):
    row = db.scalar(select(Student).options(selectinload(Student.user)).where(Student.id == student_id))
    if not row: raise HTTPException(404, "Student not found")
    if admin.role == Role.SCHOOL_ADMIN and (not admin.schoolId or row.schoolId != admin.schoolId):
        raise HTTPException(404, "Student not found")
    values = data.model_dump(exclude_unset=True)
    active = values.pop("active", None)
    if values.get("classId"):
        school_class = db.get(SchoolClass, values["classId"])
        if not school_class or (admin.role == Role.SCHOOL_ADMIN and school_class.schoolId != admin.schoolId):
            raise HTTPException(400, "Selected class does not exist")
    if "fullName" in values:
        values["fullName"] = (values["fullName"] or "").strip()
        if len(values["fullName"]) < 2: raise HTTPException(400, "Full name is required")
    for key, value in values.items(): setattr(row, key, value)
    if active is not None:
        row.user.active = active
        if not active:
            db.query(LoginSession).filter(LoginSession.userId == row.userId).delete(synchronize_session=False)
    write_audit(db, "STUDENT_UPDATE", {"id": student_id, **values, "active": active},
                admin.id, client_ip(request), row.schoolId)
    db.commit()
    return {"id": row.id}

@router.post("/students/{student_id}/reset-password")
def reset_student_password(student_id: str, request: Request, db: DBSession = Depends(get_db), admin=StudentAdmin):
    row = db.scalar(select(Student).options(selectinload(Student.user)).where(Student.id == student_id))
    if not row: raise HTTPException(404, "Student not found")
    if admin.role == Role.SCHOOL_ADMIN and (not admin.schoolId or row.schoolId != admin.schoolId):
        raise HTTPException(404, "Student not found")
    password = random_temporary_password()
    row.user.passwordHash = hash_password(password); row.user.mustChangePw = True
    db.query(LoginSession).filter(LoginSession.userId == row.userId).delete(synchronize_session=False)
    write_audit(db, "STUDENT_PASSWORD_RESET", {"id": student_id, "studentCode": row.studentCode},
                admin.id, client_ip(request), row.schoolId)
    db.commit()
    return {"studentCode": row.studentCode, "password": password}

@router.post("/students/import")
def import_students(data: dict, request: Request, db: DBSession = Depends(get_db), admin=StudentAdmin):
    school_id = admin.schoolId if admin.role == Role.SCHOOL_ADMIN else None
    if admin.role == Role.SCHOOL_ADMIN and not school_id:
        raise HTTPException(403, "School account is not assigned to a school")
    csv_text = data.get("csv")
    if not isinstance(csv_text, str) or len(csv_text) > 1_000_000: raise HTTPException(400, "Invalid CSV upload")
    reader = csv.DictReader(io.StringIO(csv_text))
    if not reader.fieldnames: raise HTTPException(400, "The file has no header row")
    normalize = lambda value: "".join(ch for ch in (value or "").strip().lower() if ch.isalpha())
    rows = [{normalize(k): (v or "").strip() for k, v in row.items()} for row in reader]
    if not rows: raise HTTPException(400, "The file has no rows")
    if len(rows) > 300: raise HTTPException(400, "Import up to 300 students at a time")
    class_stmt = select(SchoolClass)
    if admin.role == Role.SCHOOL_ADMIN:
        class_stmt = class_stmt.where(SchoolClass.schoolId == school_id)
    classes = {c.name.upper(): c.id for c in db.scalars(class_stmt).all()}
    seen: set[str] = set(); created = []; skipped = []
    for idx, row in enumerate(rows, start=2):
        code, full_name, class_name = row.get("studentcode", ""), row.get("fullname", ""), row.get("class", "")
        gender, supplied_pw = row.get("gender", ""), row.get("password", "")
        reason = None
        if len(code) < 2 or len(code) > 40 or len(full_name) < 2 or len(full_name) > 120 or not class_name:
            reason = "Missing or invalid studentCode, fullName or class"
        elif gender not in ("", "M", "F"):
            reason = "Gender must be M or F"
        elif class_name.upper() not in classes:
            reason = f'Class "{class_name}" does not exist'
        elif code in seen or db.scalar(select(Student.id).where(
            Student.studentCode == code, Student.schoolId == school_id
        )) or db.scalar(select(User.id).where(User.loginId == code)):
            reason = "Student ID already exists"
        elif supplied_pw and len(supplied_pw) < 6:
            reason = "Password must contain at least 6 characters"
        if reason:
            skipped.append({"row": idx, "studentCode": code, "reason": reason}); continue
        seen.add(code); password = supplied_pw or random_temporary_password()
        user = User(loginId=code, passwordHash=hash_password(password), role=Role.STUDENT,
                    schoolId=school_id, mustChangePw=not bool(supplied_pw))
        db.add(user); db.flush()
        student = Student(userId=user.id, studentCode=code, fullName=full_name,
                          classId=classes[class_name.upper()], gender=gender or None, schoolId=school_id)
        db.add(student)
        created.append({"studentCode": code, "fullName": full_name, "class": class_name, "password": None if supplied_pw else password})
    write_audit(db, "STUDENT_IMPORT", {"created": len(created), "skipped": len(skipped)},
                admin.id, client_ip(request), school_id)
    db.commit()
    return {"created": created, "skipped": skipped}

@router.get("/students/export")
def export_students(request: Request, db: DBSession = Depends(get_db), admin=StudentAdmin):
    stmt = select(Student).join(Student.schoolClass).options(
        selectinload(Student.schoolClass), selectinload(Student.user)
    )
    if admin.role == Role.SCHOOL_ADMIN:
        if not admin.schoolId:
            raise HTTPException(403, "School account is not assigned to a school")
        stmt = stmt.where(Student.schoolId == admin.schoolId)
    rows = db.scalars(stmt.order_by(SchoolClass.name, Student.fullName)).all()
    out = io.StringIO(); writer = csv.DictWriter(out, fieldnames=["studentCode", "fullName", "class", "gender", "active"]); writer.writeheader()
    safe = lambda value: ("'" + value) if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")) else value
    for row in rows:
        writer.writerow({"studentCode": safe(row.studentCode), "fullName": safe(row.fullName), "class": safe(row.schoolClass.name), "gender": row.gender or "", "active": "yes" if row.user.active else "no"})
    write_audit(db, "STUDENT_EXPORT", {"count": len(rows)}, admin.id, client_ip(request)); db.commit()
    return Response(content=out.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=students.csv"})

@router.get("/subjects")
def list_subjects(db: DBSession = Depends(get_db), _admin=QuizAdmin):
    return [{"id": s.id, "name": s.name} for s in db.scalars(select(Subject).order_by(Subject.name)).all()]

@router.post("/subjects", status_code=201)
def create_subject(data: dict, db: DBSession = Depends(get_db), admin=QuizAdmin):
    name = str(data.get("name", "")).strip()
    if not 2 <= len(name) <= 160: raise HTTPException(400, "Subject name must contain 2 to 160 characters")
    if db.scalar(select(Subject).where(Subject.name == name)): conflict("Subject already exists")
    row = Subject(name=name); db.add(row); write_audit(db, "SUBJECT_CREATE", {"name": name}, admin.id); db.commit(); db.refresh(row)
    return {"id": row.id, "name": row.name}

@router.get("/questions")
def list_questions(status: str | None = None, db: DBSession = Depends(get_db), admin=QuizAdmin):
    stmt = select(Question).options(selectinload(Question.subject), selectinload(Question.topic), selectinload(Question.options)).order_by(Question.id.desc())
    if admin.role == Role.SCHOOL_ADMIN:
        stmt = stmt.where(Question.schoolId == admin.schoolId)
    if status in ("APPROVED", "DRAFT"): stmt = stmt.where(Question.status == QStatus(status))
    return [question_admin_payload(row) for row in db.scalars(stmt).all()]

QUESTION_IMPORT_COLUMNS = [
    "question_number", "class", "subject", "question_type", "question",
    "option_a", "option_b", "option_c", "option_d", "correct_answer",
    "difficulty", "status", "marks",
]


def _csv_question_preview(db: DBSession, raw: bytes, target_class_id: str | None = None,
                          target_subject_id: str | None = None, status_override: str | None = None,
                          selected_rows: set[int] | None = None):
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(400, "CSV file exceeds the 5 MB size limit")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "CSV file must be UTF-8 encoded")
    if "\x00" in text:
        raise HTTPException(400, "Malformed CSV file")

    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames:
        raise HTTPException(400, "The CSV file has no header row")
    fieldnames = [name.strip().lower() for name in reader.fieldnames]
    if len(fieldnames) != len(set(fieldnames)):
        raise HTTPException(400, "CSV contains duplicate column names")
    missing = [name for name in QUESTION_IMPORT_COLUMNS if name not in fieldnames]
    if missing:
        raise HTTPException(400, f"Missing required columns: {', '.join(missing)}")

    def class_key(value: str) -> str:
        return "".join(character for character in value.upper() if character.isalnum())

    classes = {class_key(row.name): row for row in db.scalars(select(SchoolClass)).all()}
    subjects = {row.name.strip().upper(): row for row in db.scalars(select(Subject)).all()}
    target_class = db.get(SchoolClass, target_class_id) if target_class_id else None
    target_subject = db.get(Subject, target_subject_id) if target_subject_id else None
    if target_class_id and not target_class:
        raise HTTPException(400, "Target class not found")
    if target_subject_id and not target_subject:
        raise HTTPException(400, "Target subject not found")

    existing = set()
    for question in db.scalars(select(Question).options(selectinload(Question.options), selectinload(Question.subject))).all():
        option_text = "|".join(sorted((option.text or "").strip().upper() for option in question.options))
        existing.add((question.classId, question.subjectId, question.text.strip().upper(), option_text))

    preview = []
    seen = set()
    valid_count = duplicate_count = 0
    reader.fieldnames = fieldnames
    for offset, source in enumerate(reader, start=2):
        row = {str(key).strip().lower(): (value or "").strip() for key, value in source.items() if key is not None}
        reasons = []
        school_class = target_class
        subject = target_subject

        if not row.get("question_number"):
            reasons.append("question_number is required")
        if not school_class:
            class_name = row.get("class", "")
            school_class = classes.get(class_key(class_name)) if class_name else None
            if not school_class:
                reasons.append(f'Class "{class_name}" does not exist')
        if not subject:
            subject_name = row.get("subject", "")
            subject = subjects.get(subject_name.upper()) if subject_name else None
            if not subject:
                reasons.append(f'Subject "{subject_name}" does not exist')

        text = row.get("question", "")
        if len(text) < 4:
            reasons.append("Question text is required")
        question_type = row.get("question_type", "").upper()
        if question_type not in {item.value for item in QType}:
            reasons.append("Unsupported question type")
        difficulty = row.get("difficulty", "").upper()
        if difficulty not in {item.value for item in Difficulty}:
            reasons.append("Difficulty must be EASY, MEDIUM, HARD, or EXPERT")
        csv_status = status_override.upper() if status_override else row.get("status", "").upper()
        if csv_status not in {item.value for item in QStatus}:
            reasons.append("Status must be DRAFT or APPROVED")

        try:
            marks = int(row.get("marks", ""))
            if marks <= 0 or marks > 20:
                reasons.append("Marks must be a positive number no greater than 20")
        except (TypeError, ValueError):
            marks = 0
            reasons.append("Marks must be a valid positive number")

        options = [
            {"label": "A", "text": row.get("option_a", "")},
            {"label": "B", "text": row.get("option_b", "")},
            {"label": "C", "text": row.get("option_c", "")},
            {"label": "D", "text": row.get("option_d", "")},
        ]
        correct = row.get("correct_answer", "").upper()
        if question_type == "MCQ":
            missing_options = [option["label"] for option in options if not option["text"]]
            if missing_options:
                reasons.append(f'Missing MCQ options: {", ".join(missing_options)}')
            if correct not in {"A", "B", "C", "D"}:
                reasons.append("Correct answer must be A, B, C, or D")
        elif correct not in ("", "A", "B", "C", "D"):
            reasons.append("Correct answer must be A, B, C, or D")

        duplicate = False
        if school_class and subject and text:
            key = (
                school_class.id, subject.id, text.upper(),
                "|".join(sorted(option["text"].strip().upper() for option in options)),
            )
            duplicate = key in existing or key in seen
            if duplicate:
                duplicate_count += 1
            else:
                seen.add(key)

        valid = not reasons
        if valid:
            valid_count += 1
        preview.append({
            "row": offset,
            "questionNumber": row.get("question_number", ""),
            "classId": school_class.id if school_class else None,
            "className": school_class.name if school_class else row.get("class", ""),
            "subjectId": subject.id if subject else None,
            "subjectName": subject.name if subject else row.get("subject", ""),
            "question": text,
            "questionType": question_type,
            "options": options,
            "correctAnswer": correct,
            "difficulty": difficulty,
            "status": csv_status,
            "marks": marks,
            "valid": valid,
            "duplicate": duplicate,
            "selected": selected_rows is None or offset in selected_rows,
            "reasons": reasons,
        })

    if len(preview) > 300:
        raise HTTPException(400, "Import up to 300 questions at a time")
    ready = sum(1 for row in preview if row["valid"] and not row["duplicate"] and row["selected"])
    return {
        "total": len(preview),
        "valid": valid_count,
        "invalid": len(preview) - valid_count,
        "duplicates": duplicate_count,
        "ready": ready,
        "rows": preview,
    }


@router.post("/questions/import-csv")
def import_questions_csv(
    file: UploadFile = File(...),
    mode: str = Form("preview"),
    targetClassId: str | None = Form(default=None),
    targetSubjectId: str | None = Form(default=None),
    statusOverride: str | None = Form(default=None),
    selectedRows: str = Form(""),
    request: Request = None,
    db: DBSession = Depends(get_db),
    admin=Admin,
):
    filename = (file.filename or "").lower()
    if not filename.endswith(".csv"):
        raise HTTPException(400, "Only .csv files are accepted")
    raw = file.file.read(5 * 1024 * 1024 + 1)
    if not raw:
        raise HTTPException(400, "The CSV file is empty")

    if mode not in {"preview", "import"}:
        raise HTTPException(400, "Invalid import mode")
    selected = set()
    if selectedRows:
        try:
            selected = {int(value) for value in selectedRows.split(",") if value.strip()}
        except ValueError:
            raise HTTPException(400, "Invalid selected row list")

    preview = _csv_question_preview(
        db, raw, targetClassId or None, targetSubjectId or None,
        statusOverride or None, selected if mode == "import" else None,
    )
    if mode == "preview":
        return preview

    imported = []
    skipped = []
    failed = []
    try:
        for row in preview["rows"]:
            if selected and row["row"] not in selected:
                skipped.append({"row": row["row"], "reason": "Not selected"})
                continue
            if not row["valid"]:
                failed.append({"row": row["row"], "reason": "; ".join(row["reasons"])})
                continue
            if row["duplicate"]:
                skipped.append({"row": row["row"], "reason": "Duplicate question"})
                continue
            school_class = db.get(SchoolClass, row["classId"]) if row["classId"] else None
            subject = db.get(Subject, row["subjectId"]) if row["subjectId"] else None
            if not school_class or not subject:
                failed.append({"row": row["row"], "reason": "Class or subject no longer exists"})
                continue
            question = Question(
                text=row["question"],
                type=QType(row["questionType"]),
                subjectId=subject.id,
                classId=school_class.id,
                difficulty=Difficulty(row["difficulty"]),
                marks=row["marks"],
                status=QStatus(row["status"]),
                options=[
                    QuestionOption(
                        label=option["label"],
                        text=option["text"],
                        isCorrect=option["label"] == row["correctAnswer"],
                    )
                    for option in row["options"]
                ],
            )
            db.add(question)
            imported.append({"row": row["row"], "question": row["question"]})

        write_audit(
            db, "QUESTION_CSV_IMPORT",
            {"imported": len(imported), "skipped": len(skipped), "failed": len(failed)},
            admin.id, client_ip(request),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(500, "The question import could not be completed")

    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=["row", "reason"])
    writer.writeheader()
    for item in skipped:
        if item["reason"] != "Not selected":
            writer.writerow(item)
    for item in failed:
        writer.writerow(item)
    return {
        "successfullyImported": len(imported),
        "skipped": len(skipped),
        "failed": len(failed),
        "duplicates": sum(1 for item in skipped if item["reason"] == "Duplicate question"),
        "errorReportCsv": out.getvalue(),
        "imported": imported,
        "skippedRows": skipped,
        "failedRows": failed,
    }

@router.post("/questions", status_code=201)
def create_question(data: QuestionCreate, request: Request, db: DBSession = Depends(get_db), admin=Admin):
    if len(data.options) != 4 or sum(1 for item in data.options if item.isCorrect) != 1:
        raise HTTPException(400, "Provide exactly four options and exactly one correct answer")
    if len({item.label for item in data.options}) != 4: raise HTTPException(400, "Option labels must be unique")
    if any(not item.text.strip() for item in data.options): raise HTTPException(400, "All option texts are required")
    if not db.get(Subject, data.subjectId): raise HTTPException(400, "Subject not found")
    school_class = db.get(SchoolClass, data.classId)
    if not school_class: raise HTTPException(400, "Class not found")
    if admin.role == Role.SCHOOL_ADMIN and school_class.schoolId != admin.schoolId:
        raise HTTPException(403, "Class belongs to another school")
    topic = None
    if data.topic and data.topic.strip():
        topic = db.scalar(select(Topic).where(Topic.subjectId == data.subjectId, Topic.name == data.topic.strip()))
        if not topic:
            topic = Topic(subjectId=data.subjectId, name=data.topic.strip()); db.add(topic); db.flush()
    school_id = admin.schoolId if admin.role == Role.SCHOOL_ADMIN else None
    clean_text = data.text.strip()
    if len(clean_text) < 4: raise HTTPException(400, "Question text is required")
    row = Question(text=clean_text, type=data.type, subjectId=data.subjectId, classId=data.classId,
                   schoolId=school_id,
                   topicId=topic.id if topic else None, difficulty=data.difficulty, marks=data.marks,
                   seconds=data.seconds, explanation=data.explanation, imageUrl=data.imageUrl or None,
                   status=QStatus.APPROVED, options=[QuestionOption(label=item.label, text=item.text.strip(), isCorrect=item.isCorrect) for item in data.options])
    db.add(row); db.flush()
    write_audit(db, "QUESTION_CREATE", {"questionId": row.id, "classId": row.classId, "subjectId": row.subjectId}, admin.id, client_ip(request))
    db.commit(); db.refresh(row)
    return question_admin_payload(row)

@router.get("/examinations")
def list_examinations(db: DBSession = Depends(get_db), admin=Admin):
    stmt = select(Examination).options(selectinload(Examination.schoolClass), selectinload(Examination.round), selectinload(Examination.questions), selectinload(Examination.sessions), selectinload(Examination.results)).order_by(Examination.startsAt.desc())
    if admin.role == Role.SCHOOL_ADMIN:
        stmt = stmt.where(Examination.schoolId == admin.schoolId)
    return [exam_payload(row, True) for row in db.scalars(stmt).all()]

@router.post("/examinations", status_code=201)
def create_examination(data: ExamCreate, request: Request, db: DBSession = Depends(get_db), admin=Admin):
    if data.endsAt <= data.startsAt: raise HTTPException(400, "Invalid examination schedule")
    school_class = db.get(SchoolClass, data.classId)
    if not school_class: raise HTTPException(400, "Class not found")
    if admin.role == Role.SCHOOL_ADMIN and school_class.schoolId != admin.schoolId:
        raise HTTPException(403, "Class belongs to another school")
    if data.subjectId:
        if not db.get(Subject, data.subjectId): raise HTTPException(400, "Subject not found")
    if data.roundId and not db.get(CompetitionRound, data.roundId): raise HTTPException(400, "Competition round not found")
    pool_query = select(Question).where(Question.classId == data.classId, Question.status == QStatus.APPROVED)
    if admin.role == Role.SCHOOL_ADMIN:
        pool_query = pool_query.where(Question.schoolId == admin.schoolId)
    if data.subjectId:
        pool_query = pool_query.where(Question.subjectId == data.subjectId)
    pool = db.scalars(pool_query).all()
    if len(pool) < data.questionCount:
        raise HTTPException(400, f"Only {len(pool)} approved questions exist for this class. Add more questions.")
    random.SystemRandom().shuffle(pool)
    chosen = pool[:data.questionCount]
    exam_title = data.title.strip()
    if len(exam_title) < 3: raise HTTPException(400, "Examination title is required")
    row = Examination(title=exam_title, classId=data.classId, subjectId=data.subjectId, roundId=data.roundId,
        schoolId=admin.schoolId if admin.role == Role.SCHOOL_ADMIN else None,
        durationMin=data.durationMin, startsAt=data.startsAt, endsAt=data.endsAt,
        status=ExamStatus.SCHEDULED, negativeMarking=data.negativeMarking,
        shuffleQuestions=data.shuffleQuestions, shuffleOptions=data.shuffleOptions,
        questions=[ExaminationQuestion(questionId=q.id, orderNo=i + 1) for i, q in enumerate(chosen)])
    db.add(row); db.flush()
    write_audit(db, "EXAM_CREATE", {"examId": row.id, "title": row.title, "classId": row.classId, "questionCount": len(chosen)}, admin.id, client_ip(request))
    db.commit(); db.refresh(row)
    row = db.scalar(select(Examination).options(selectinload(Examination.schoolClass), selectinload(Examination.round)).where(Examination.id == row.id))
    return exam_payload(row)

@router.patch("/examinations/{exam_id}")
def update_examination(exam_id: str, data: ExamAction, request: Request, db: DBSession = Depends(get_db), admin=Admin):
    exam = db.get(Examination, exam_id)
    if not exam: raise HTTPException(404, "Examination not found")
    if data.action == "EXTEND":
        if exam.status not in (ExamStatus.LIVE, ExamStatus.PAUSED):
            raise HTTPException(409, "Only a live or paused examination can be extended")
        if not data.minutes:
            raise HTTPException(400, "Minutes are required")
        extension = timedelta(minutes=data.minutes)
        exam.endsAt = exam.endsAt + extension
        active_sessions = db.scalars(select(ExaminationSession).where(
            ExaminationSession.examId == exam_id,
            ExaminationSession.status == SessionStatus.IN_PROGRESS,
        )).all()
        for active_session in active_sessions:
            active_session.deadlineAt = active_session.deadlineAt + extension
        action = "EXAM_TIME_EXTEND"; detail = {"examId": exam_id, "minutes": data.minutes}
    elif data.action == "PUBLISH_RESULTS":
        exam.resultsPublished = True
        for result in db.scalars(select(ExaminationResult).where(ExaminationResult.examId == exam_id)).all(): result.published = True
        action = "EXAM_RESULTS_PUBLISH"; detail = {"examId": exam_id}
    elif data.action == "PAUSE":
        if exam.status not in (ExamStatus.LIVE, ExamStatus.SCHEDULED): raise HTTPException(409, "Only a scheduled or live examination can be paused")
        exam.status = ExamStatus.PAUSED; exam.pausedAt = utcnow()
        action = "EXAM_STATUS_UPDATE"; detail = {"examId": exam_id, "status": exam.status.value}
    elif data.action == "RESUME":
        if exam.status != ExamStatus.PAUSED or not exam.pausedAt: raise HTTPException(409, "This examination is not paused")
        resumed_at = utcnow(); pause_duration = resumed_at - exam.pausedAt
        exam.endsAt = exam.endsAt + pause_duration
        active_sessions = db.scalars(select(ExaminationSession).where(ExaminationSession.examId == exam_id, ExaminationSession.status == SessionStatus.IN_PROGRESS)).all()
        for active_session in active_sessions:
            if active_session.deadlineAt > exam.pausedAt:
                active_session.deadlineAt = active_session.deadlineAt + pause_duration
                active_session.startedAt = active_session.startedAt + pause_duration
        exam.status = ExamStatus.LIVE; exam.pausedAt = None
        action = "EXAM_STATUS_UPDATE"; detail = {"examId": exam_id, "status": exam.status.value, "pausedSeconds": int(pause_duration.total_seconds())}
    else:
        if data.action == "GO_LIVE" and exam.status == ExamStatus.PAUSED:
            raise HTTPException(409, "Use RESUME to continue a paused examination")
        status_map = {"GO_LIVE": ExamStatus.LIVE, "CLOSE": ExamStatus.CLOSED, "CANCEL": ExamStatus.CANCELLED}
        if data.action == "GO_LIVE":
            if exam.status not in (ExamStatus.DRAFT, ExamStatus.SCHEDULED):
                raise HTTPException(409, "This examination cannot be started")
            if not exam.questions:
                raise HTTPException(409, "The examination has no questions")
            now = utcnow()
            exam.actualStartedAt = now
            exam.endsAt = now + timedelta(minutes=exam.durationMin)
        exam.status = status_map[data.action]
        if data.action in ("CLOSE", "CANCEL"): exam.pausedAt = None
        if data.action == "CLOSE":
            exam.endsAt = utcnow()
            for active_session in db.scalars(select(ExaminationSession).where(
                ExaminationSession.examId == exam_id,
                ExaminationSession.status == SessionStatus.IN_PROGRESS,
            )).all():
                from app.api.v1.endpoints.student import _submit_session
                _submit_session(db, active_session)
        action = "EXAM_STATUS_UPDATE"; detail = {"examId": exam_id, "status": exam.status.value}
    write_audit(db, action, detail, admin.id, client_ip(request)); db.commit()
    return {"ok": True, "status": exam.status.value, "resultsPublished": exam.resultsPublished}

@router.get("/rounds")
def list_rounds(db: DBSession = Depends(get_db), _admin=Admin):
    rows = db.scalars(select(CompetitionRound).order_by(CompetitionRound.orderNo)).all()
    return [{"id": r.id, "name": r.name, "type": r.type.value, "orderNo": r.orderNo, "advanceCount": r.advanceCount, "tieBreakers": r.tieBreakers, "classAggregation": r.classAggregation} for r in rows]

@router.post("/rounds", status_code=201)
def create_round(data: RoundCreate, db: DBSession = Depends(get_db), admin=Admin):
    round_name = data.name.strip()
    if len(round_name) < 2: raise HTTPException(400, "Round name is required")
    if db.scalar(select(CompetitionRound).where(CompetitionRound.orderNo == data.orderNo)): conflict("A round already uses this order number")
    row = CompetitionRound(name=round_name, type=data.type, orderNo=data.orderNo, advanceCount=data.advanceCount,
                           tieBreakers=data.tieBreakers, classAggregation=data.classAggregation)
    db.add(row); db.commit(); db.refresh(row)
    write_audit(db, "ROUND_CREATE", {"roundId": row.id, "name": row.name}, admin.id); db.commit()
    return {"id": row.id, "name": row.name, "type": row.type.value, "orderNo": row.orderNo}

@router.post("/rounds/{round_id}/leaderboard/generate")
def generate_round_leaderboards(round_id: str, db: DBSession = Depends(get_db), admin=Admin):
    if not db.get(CompetitionRound, round_id): raise HTTPException(404, "Competition round not found")
    from app.api.v1.endpoints.student import public_leaderboard
    snapshot = public_leaderboard(round_id, db)
    individual = Leaderboard(roundId=round_id, scope="INDIVIDUAL", data=snapshot["individual"])
    classes = Leaderboard(roundId=round_id, scope="CLASS", data=snapshot["classes"])
    db.add_all([individual, classes])
    write_audit(db, "ROUND_LEADERBOARD_GENERATE", {"roundId": round_id}, admin.id)
    db.commit()
    return {"roundId": round_id, "individualLeaderboardId": individual.id, "classLeaderboardId": classes.id, "generated": True}

@router.get("/leaderboards")
def list_leaderboard_snapshots(roundId: str | None = None, db: DBSession = Depends(get_db), _admin=Admin):
    stmt = select(Leaderboard).options(selectinload(Leaderboard.round)).order_by(Leaderboard.generatedAt.desc())
    if roundId: stmt = stmt.where(Leaderboard.roundId == roundId)
    return [{"id": row.id, "roundId": row.roundId, "roundName": row.round.name, "scope": row.scope, "data": row.data, "generatedAt": row.generatedAt} for row in db.scalars(stmt).all()]

@router.get("/results")
def list_results(examId: str | None = None, db: DBSession = Depends(get_db), _admin=Admin):
    stmt = select(ExaminationResult).options(selectinload(ExaminationResult.student).selectinload(Student.schoolClass), selectinload(ExaminationResult.exam)).order_by(ExaminationResult.score.desc(), ExaminationResult.timeSeconds.asc())
    if examId: stmt = stmt.where(ExaminationResult.examId == examId)
    return [{"id": r.id, "score": r.score, "total": r.total, "correct": r.correct, "incorrect": r.incorrect, "unanswered": r.unanswered, "timeSeconds": r.timeSeconds, "published": r.published, "student": {"id": r.student.id, "fullName": r.student.fullName, "studentCode": r.student.studentCode, "class": {"id": r.student.schoolClass.id, "name": r.student.schoolClass.name}}, "exam": {"id": r.exam.id, "title": r.exam.title}} for r in db.scalars(stmt).all()]

@router.get("/audit-logs")
def audit_logs(limit: int = 100, db: DBSession = Depends(get_db), _admin=Admin):
    limit = min(max(limit, 1), 500)
    rows = db.scalars(select(AuditLog).order_by(AuditLog.createdAt.desc()).limit(limit)).all()
    return [{"id": r.id, "actorId": r.actorId, "action": r.action, "detail": r.detail, "ip": r.ip, "createdAt": r.createdAt} for r in rows]

@router.get("/announcements")
def list_announcements(db: DBSession = Depends(get_db), _admin=Admin):
    return [{"id": a.id, "title": a.title, "body": a.body, "audience": a.audience, "createdAt": a.createdAt} for a in db.scalars(select(Announcement).order_by(Announcement.createdAt.desc())).all()]

@router.post("/announcements", status_code=201)
def create_announcement(data: dict, db: DBSession = Depends(get_db), admin=Admin):
    title, body, audience = str(data.get("title", "")).strip(), str(data.get("body", "")).strip(), str(data.get("audience", "ALL")).strip()
    if not title or not body: raise HTTPException(400, "Title and body are required")
    row = Announcement(title=title[:200], body=body, audience=audience[:40]); db.add(row); write_audit(db, "ANNOUNCEMENT_CREATE", {"title": title}, admin.id); db.commit(); db.refresh(row)
    return {"id": row.id, "title": row.title, "body": row.body, "audience": row.audience, "createdAt": row.createdAt}

@router.get("/school-settings")
def get_school_settings(db: DBSession = Depends(get_db), _admin=Admin):
    row = db.scalar(select(SchoolSetting).order_by(SchoolSetting.id).limit(1))
    if not row: return None
    return {"id": row.id, "schoolName": row.schoolName, "contactEmail": row.contactEmail, "phone": row.phone, "logoUrl": row.logoUrl, "settings": row.settings}

@router.put("/school-settings")
def put_school_settings(data: dict, db: DBSession = Depends(get_db), admin=Admin):
    name = str(data.get("schoolName", "")).strip()
    if not name: raise HTTPException(400, "School name is required")
    row = db.scalar(select(SchoolSetting).order_by(SchoolSetting.id).limit(1))
    if not row: row = SchoolSetting(schoolName=name); db.add(row)
    row.schoolName = name; row.contactEmail = data.get("contactEmail"); row.phone = data.get("phone"); row.logoUrl = data.get("logoUrl"); row.settings = data.get("settings")
    write_audit(db, "SCHOOL_SETTINGS_UPDATE", {"schoolName": name}, admin.id); db.commit(); db.refresh(row)
    return {"id": row.id, "schoolName": row.schoolName, "contactEmail": row.contactEmail, "phone": row.phone, "logoUrl": row.logoUrl, "settings": row.settings}

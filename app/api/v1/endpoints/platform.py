from datetime import datetime
from re import sub
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.orm import Session as DBSession

from app.api.deps import require_roles, client_ip
from app.core.security import hash_password, random_temporary_password
from app.db.session import get_db
from app.models import (
    Role, User, Administrator, School, Student, Teacher, SchoolClass,
    Examination, Question, LiveCompetition, ExaminationResult, AuditLog, Session as LoginSession,
)
from app.services.audit import write_audit
from app.core.time import utcnow

router = APIRouter(prefix="/platform", tags=["Platform SaaS"])
SuperAdmin = Depends(require_roles(Role.SUPER_ADMIN))
SchoolAdmin = Depends(require_roles(Role.SCHOOL_ADMIN))


class SchoolCreate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    abbreviation: str | None = Field(default=None, max_length=40)
    schoolType: str = "PRIVATE"
    country: str | None = Field(default=None, max_length=120)
    address: str | None = None
    state: str | None = None
    lga: str | None = None
    phone: str | None = Field(default=None, max_length=40)
    email: str | None = Field(default=None, max_length=254)
    website: str | None = Field(default=None, max_length=2048)
    logoUrl: str | None = Field(default=None, max_length=2048)
    motto: str | None = Field(default=None, max_length=240)
    accessStatus: str = "TRIAL"
    subscriptionPlan: str = "TRIAL"
    subscriptionExpiresAt: datetime | None = None
    studentLimit: int | None = Field(default=None, ge=0)
    teacherLimit: int | None = Field(default=None, ge=0)
    features: dict | None = None
    notes: str | None = None
    adminFullName: str = Field(min_length=2, max_length=160)
    adminUsername: str = Field(min_length=2, max_length=60)
    adminEmail: str | None = Field(default=None, max_length=254)
    adminPhone: str | None = Field(default=None, max_length=40)
    adminPassword: str | None = Field(default=None, min_length=8, max_length=100)


class SchoolPatch(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    abbreviation: str | None = None
    schoolType: str | None = None
    country: str | None = Field(default=None, max_length=120)
    address: str | None = None
    state: str | None = None
    lga: str | None = None
    phone: str | None = None
    email: str | None = None
    website: str | None = None
    logoUrl: str | None = None
    motto: str | None = None
    accessStatus: str | None = None
    subscriptionPlan: str | None = None
    subscriptionExpiresAt: datetime | None = None
    studentLimit: int | None = Field(default=None, ge=0)
    teacherLimit: int | None = Field(default=None, ge=0)
    features: dict | None = None
    notes: str | None = None


def slugify(value: str) -> str:
    slug = sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "school"


def school_payload(school: School):
    return {
        "id": school.id,
        "name": school.name,
        "abbreviation": school.abbreviation,
        "code": school.code,
        "slug": school.slug,
        "schoolType": school.schoolType,
        "country": school.country,
        "address": school.address,
        "state": school.state,
        "lga": school.lga,
        "phone": school.phone,
        "email": school.email,
        "website": school.website,
        "logoUrl": school.logoUrl,
        "motto": school.motto,
        "accessStatus": school.accessStatus,
        "subscriptionPlan": school.subscriptionPlan,
        "subscriptionStart": school.subscriptionStart,
        "subscriptionExpiresAt": school.subscriptionExpiresAt,
        "studentLimit": school.studentLimit,
        "teacherLimit": school.teacherLimit,
        "features": school.features,
        "notes": school.notes,
        "createdAt": school.createdAt,
        "updatedAt": school.updatedAt,
    }


@router.get("/dashboard")
def platform_dashboard(db: DBSession = Depends(get_db), _admin=SuperAdmin):
    return {
        "schools": db.scalar(select(func.count(School.id))) or 0,
        "pendingSchools": db.scalar(select(func.count(School.id)).where(School.accessStatus == "PENDING")) or 0,
        "activeSchools": db.scalar(select(func.count(School.id)).where(School.accessStatus == "ACTIVE")) or 0,
        "trialSchools": db.scalar(select(func.count(School.id)).where(School.accessStatus == "TRIAL")) or 0,
        "suspendedSchools": db.scalar(select(func.count(School.id)).where(School.accessStatus == "SUSPENDED")) or 0,
        "expiredSchools": db.scalar(select(func.count(School.id)).where(School.accessStatus == "EXPIRED")) or 0,
        "administrators": db.scalar(select(func.count(User.id)).where(User.role.in_([Role.SUPER_ADMIN, Role.ADMIN, Role.SCHOOL_ADMIN]))) or 0,
        "teachers": db.scalar(select(func.count(Teacher.id))) or 0,
        "students": db.scalar(select(func.count(Student.id))) or 0,
        "examinations": db.scalar(select(func.count(Examination.id))) or 0,
        "questions": db.scalar(select(func.count(Question.id))) or 0,
        "competitions": db.scalar(select(func.count(LiveCompetition.id))) or 0,
        "attempts": db.scalar(select(func.count(ExaminationResult.id))) or 0,
        "recentActivity": [],
    }


@router.get("/schools")
def list_schools(q: str = "", status: str | None = None, page: int = 1,
                 db: DBSession = Depends(get_db), _admin=SuperAdmin):
    page = max(1, page)
    page_size = 50
    stmt = select(School)
    if q.strip():
        term = f"%{q.strip()}%"
        stmt = stmt.where(School.name.ilike(term) | School.code.ilike(term) | School.slug.ilike(term))
    if status:
        if status not in {"PENDING", "ACTIVE", "TRIAL", "REJECTED", "SUSPENDED", "EXPIRED"}:
            raise HTTPException(400, "Invalid school status")
        stmt = stmt.where(School.accessStatus == status)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(School.createdAt.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    return {"rows": [school_payload(row) for row in rows], "total": total, "page": page, "pageSize": page_size}

@router.get("/registrations")
def list_school_registrations(q: str = "", db: DBSession = Depends(get_db), _admin=SuperAdmin):
    stmt = select(School).where(School.accessStatus == "PENDING")
    if q.strip():
        term = f"%{q.strip()}%"
        stmt = stmt.where(School.name.ilike(term) | School.code.ilike(term) | School.email.ilike(term))
    schools = db.scalars(stmt.order_by(School.createdAt.desc())).all()
    rows = []
    for school in schools:
        administrator = db.scalar(select(User).where(
            User.schoolId == school.id, User.role == Role.SCHOOL_ADMIN
        ).order_by(User.createdAt).limit(1))
        profile = db.scalar(select(Administrator).where(Administrator.userId == administrator.id)) if administrator else None
        rows.append({
            "school": school_payload(school),
            "administrator": {
                "fullName": profile.fullName if profile else None,
                "email": administrator.email if administrator else None,
                "phone": administrator.phone if administrator else None,
            } if administrator else None,
        })
    return {"rows": rows, "total": len(rows)}

@router.post("/registrations/{school_id}/approve")
def approve_school_registration(school_id: str, request: Request,
                                db: DBSession = Depends(get_db), admin=SuperAdmin):
    school = db.get(School, school_id)
    if not school:
        raise HTTPException(404, "School registration not found")
    if school.accessStatus != "PENDING":
        raise HTTPException(409, "School registration is no longer pending")
    school.accessStatus = "ACTIVE"
    school.lastStatusChange = utcnow()
    school.updatedBy = admin.id
    accounts = db.scalars(select(User).where(
        User.schoolId == school.id, User.role == Role.SCHOOL_ADMIN
    )).all()
    for user in accounts:
        user.active = True
        user.approved = True
        user.accountStatus = "ACTIVE"
    write_audit(db, "SCHOOL_REGISTRATION_APPROVED", {"schoolId": school.id},
                admin.id, client_ip(request), school.id)
    db.commit()
    return {"ok": True, "accessStatus": school.accessStatus}

@router.post("/registrations/{school_id}/reject")
def reject_school_registration(school_id: str, request: Request,
                               db: DBSession = Depends(get_db), admin=SuperAdmin):
    school = db.get(School, school_id)
    if not school:
        raise HTTPException(404, "School registration not found")
    if school.accessStatus != "PENDING":
        raise HTTPException(409, "School registration is no longer pending")
    school.accessStatus = "REJECTED"
    school.lastStatusChange = utcnow()
    school.updatedBy = admin.id
    accounts = db.scalars(select(User).where(
        User.schoolId == school.id, User.role == Role.SCHOOL_ADMIN
    )).all()
    for user in accounts:
        user.active = False
        user.approved = False
        user.accountStatus = "REJECTED"
        db.query(LoginSession).filter(LoginSession.userId == user.id).delete(synchronize_session=False)
    write_audit(db, "SCHOOL_REGISTRATION_REJECTED", {"schoolId": school.id},
                admin.id, client_ip(request), school.id)
    db.commit()
    return {"ok": True, "accessStatus": school.accessStatus}

@router.get("/audit")
def platform_audit(page: int = 1, db: DBSession = Depends(get_db), _admin=SuperAdmin):
    page = max(1, page)
    page_size = 100
    stmt = select(AuditLog).order_by(AuditLog.createdAt.desc()).offset((page - 1) * page_size).limit(page_size)
    rows = db.scalars(stmt).all()
    return {"rows": [{
        "id": row.id, "actorId": row.actorId, "schoolId": row.schoolId,
        "action": row.action, "detail": row.detail, "ip": row.ip, "createdAt": row.createdAt,
    } for row in rows], "page": page, "pageSize": page_size}


@router.post("/schools", status_code=201)
def create_school(data: SchoolCreate, request: Request, db: DBSession = Depends(get_db), admin=SuperAdmin):
    if data.accessStatus not in {"TRIAL", "ACTIVE", "SUSPENDED", "EXPIRED", "PENDING"}:
        raise HTTPException(400, "Invalid school access status")
    base_slug = slugify(data.name)
    slug = base_slug
    suffix = 2
    while db.scalar(select(School.id).where(School.slug == slug)):
        slug = f"{base_slug}-{suffix}"
        suffix += 1
    count = db.scalar(select(func.count(School.id))) or 0
    code = f"BB-SCH-{count + 1:04d}"
    while db.scalar(select(School.id).where(School.code == code)):
        count += 1
        code = f"BB-SCH-{count + 1:04d}"
    if db.scalar(select(User.id).where(User.loginId == data.adminUsername)):
        raise HTTPException(409, "School administrator username already exists")
    if data.adminEmail and db.scalar(select(User.id).where(func.lower(User.email) == data.adminEmail.lower())):
        raise HTTPException(409, "School administrator email already exists")
    school = School(
        name=data.name.strip(), abbreviation=data.abbreviation, code=code, slug=slug,
        schoolType=data.schoolType, country=data.country, address=data.address, state=data.state, lga=data.lga,
        phone=data.phone, email=data.email, website=data.website, logoUrl=data.logoUrl,
        motto=data.motto, accessStatus=data.accessStatus, subscriptionPlan=data.subscriptionPlan,
        subscriptionStart=None, subscriptionExpiresAt=data.subscriptionExpiresAt,
        studentLimit=data.studentLimit, teacherLimit=data.teacherLimit,
        features=data.features or {}, notes=data.notes,
        lastStatusChange=None, updatedBy=admin.id,
    )
    db.add(school)
    db.flush()
    password = data.adminPassword or random_temporary_password()
    user = User(
        loginId=data.adminUsername.strip(), email=data.adminEmail,
        phone=data.adminPhone, passwordHash=hash_password(password),
        role=Role.SCHOOL_ADMIN, schoolId=school.id,
        mustChangePw=data.adminPassword is None,
    )
    db.add(user)
    db.flush()
    db.add(Administrator(userId=user.id, fullName=data.adminFullName.strip()))
    write_audit(db, "SCHOOL_CREATED", {"schoolId": school.id, "code": school.code}, admin.id, client_ip(request), school.id)
    write_audit(db, "SCHOOL_ADMIN_CREATED", {"schoolId": school.id, "userId": user.id}, admin.id, client_ip(request), school.id)
    db.commit()
    db.refresh(school)
    return {"school": school_payload(school), "administrator": {
        "id": user.id, "loginId": user.loginId,
        "temporaryPassword": password if data.adminPassword is None else None,
    }}


@router.get("/schools/{school_id}")
def get_school(school_id: str, db: DBSession = Depends(get_db), _admin=SuperAdmin):
    school = db.get(School, school_id)
    if not school:
        raise HTTPException(404, "School not found")
    return school_payload(school)

@router.get("/school-dashboard")
def school_dashboard(db: DBSession = Depends(get_db), admin=SchoolAdmin):
    if not admin.schoolId:
        raise HTTPException(403, "School administration account is not assigned to a school")
    school = db.get(School, admin.schoolId)
    if not school:
        raise HTTPException(404, "School not found")
    return {
        "school": school_payload(school),
        "students": db.scalar(select(func.count(Student.id)).where(Student.schoolId == school.id)) or 0,
        "teachers": db.scalar(select(func.count(Teacher.id)).where(Teacher.schoolId == school.id)) or 0,
        "classes": db.scalar(select(func.count(SchoolClass.id)).where(SchoolClass.schoolId == school.id)) or 0,
        "examinations": db.scalar(select(func.count(Examination.id)).where(Examination.schoolId == school.id)) or 0,
        "questions": db.scalar(select(func.count(Question.id)).where(Question.schoolId == school.id)) or 0,
        "competitions": db.scalar(select(func.count(LiveCompetition.id)).where(LiveCompetition.schoolId == school.id)) or 0,
        "attempts": db.scalar(select(func.count(ExaminationResult.id)).join(Student, ExaminationResult.studentId == Student.id).where(Student.schoolId == school.id)) or 0,
    }


@router.patch("/schools/{school_id}")
def update_school(school_id: str, data: SchoolPatch, request: Request,
                  db: DBSession = Depends(get_db), admin=SuperAdmin):
    school = db.get(School, school_id)
    if not school:
        raise HTTPException(404, "School not found")
    values = data.model_dump(exclude_unset=True)
    if "accessStatus" in values and values["accessStatus"] not in {"TRIAL", "ACTIVE", "SUSPENDED", "EXPIRED", "PENDING", "REJECTED"}:
        raise HTTPException(400, "Invalid school access status")
    if "name" in values:
        values["name"] = values["name"].strip()
    previous_status = school.accessStatus
    for key, value in values.items():
        setattr(school, key, value)
    if "accessStatus" in values:
        school.lastStatusChange = utcnow()
        school.updatedBy = admin.id
        school_users = db.scalars(select(User).where(User.schoolId == school.id)).all()
        if values["accessStatus"] in {"ACTIVE", "TRIAL"} and previous_status == "PENDING":
            for user in school_users:
                if user.role == Role.SCHOOL_ADMIN and user.accountStatus == "PENDING":
                    user.active = True
                    user.approved = True
                    user.accountStatus = "ACTIVE"
        elif values["accessStatus"] == "REJECTED":
            for user in school_users:
                if user.role == Role.SCHOOL_ADMIN:
                    user.active = False
                    user.approved = False
                    user.accountStatus = "REJECTED"
        if values["accessStatus"] in {"SUSPENDED", "EXPIRED", "REJECTED"}:
            for user in school_users:
                db.query(LoginSession).filter(LoginSession.userId == user.id).delete(synchronize_session=False)
    write_audit(db, "SCHOOL_UPDATED", {"schoolId": school.id, "changes": sorted(values)}, admin.id, client_ip(request), school.id)
    db.commit()
    db.refresh(school)
    return school_payload(school)

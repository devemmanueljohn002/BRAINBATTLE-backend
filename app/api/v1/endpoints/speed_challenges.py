import hashlib
import random
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select, func
from sqlalchemy.orm import Session as DBSession, selectinload

from app.api.deps import client_ip, require_roles
from app.core.time import utcnow
from app.db.session import get_db
from app.models import (
    Question,
    QuestionOption,
    QStatus,
    QType,
    Role,
    SchoolClass,
    SpeedChallenge,
    SpeedChallengeAnswer,
    SpeedChallengeAttempt,
    Student,
    Subject,
    Topic,
    User,
)
from app.services.audit import write_audit

router = APIRouter(tags=["60-Second Speed Challenge"])
Admin = Depends(require_roles(Role.SUPER_ADMIN, Role.ADMIN, Role.SCHOOL_ADMIN))
StudentUser = Depends(require_roles(Role.STUDENT))


class ChallengeInput(BaseModel):
    name: str = Field(min_length=3, max_length=180)
    description: str = Field(default="", max_length=4000)
    classId: str
    subjectId: str
    topicIds: list[str] = Field(default_factory=list, max_length=100)
    questionCount: int = Field(default=0, ge=0, le=500)
    durationSeconds: int = Field(default=60, ge=5, le=3600)
    randomizeQuestions: bool = True
    randomizeOptions: bool = True
    allowMultipleAttempts: bool = True
    maxAttempts: int | None = Field(default=None, ge=1, le=1000)
    correctPoints: float = Field(default=1, ge=0, le=1000)
    negativeMarking: bool = False
    incorrectPoints: float = Field(default=0, ge=0, le=1000)
    status: Literal["DRAFT", "ACTIVE", "PAUSED", "CLOSED"] = "DRAFT"
    startsAt: datetime | None = None
    endsAt: datetime | None = None
    leaderboardVisible: bool = True
    allowReview: bool = True

    @field_validator("startsAt", "endsAt")
    @classmethod
    def normalize_datetime(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    @model_validator(mode="after")
    def validate_settings(self):
        if self.startsAt and self.endsAt and self.endsAt <= self.startsAt:
            raise ValueError("Challenge end date must be after its start date")
        if not self.allowMultipleAttempts and self.maxAttempts not in (None, 1):
            raise ValueError("Maximum attempts must be 1 when multiple attempts are disabled")
        return self


class ChallengePatch(BaseModel):
    name: str | None = Field(default=None, min_length=3, max_length=180)
    description: str | None = Field(default=None, max_length=4000)
    classId: str | None = None
    subjectId: str | None = None
    topicIds: list[str] | None = Field(default=None, max_length=100)
    questionCount: int | None = Field(default=None, ge=0, le=500)
    durationSeconds: int | None = Field(default=None, ge=5, le=3600)
    randomizeQuestions: bool | None = None
    randomizeOptions: bool | None = None
    allowMultipleAttempts: bool | None = None
    maxAttempts: int | None = Field(default=None, ge=1, le=1000)
    correctPoints: float | None = Field(default=None, ge=0, le=1000)
    negativeMarking: bool | None = None
    incorrectPoints: float | None = Field(default=None, ge=0, le=1000)
    status: Literal["DRAFT", "ACTIVE", "PAUSED", "CLOSED"] | None = None
    startsAt: datetime | None = None
    endsAt: datetime | None = None
    leaderboardVisible: bool | None = None
    allowReview: bool | None = None

    @field_validator("startsAt", "endsAt")
    @classmethod
    def normalize_datetime(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value


class AnswerInput(BaseModel):
    questionId: str
    optionId: str


def _student_for_user(db: DBSession, user: User) -> Student:
    student = db.scalar(select(Student).where(Student.userId == user.id))
    if not student:
        raise HTTPException(403, "Student profile is not linked to this account")
    return student


def _question_pool(db: DBSession, challenge: SpeedChallenge) -> list[Question]:
    statement = (
        select(Question)
        .options(selectinload(Question.options), selectinload(Question.topic))
        .where(
            Question.classId == challenge.classId,
            Question.subjectId == challenge.subjectId,
            Question.status == QStatus.APPROVED,
            Question.type.in_([QType.MCQ, QType.TRUE_FALSE]),
        )
        .order_by(Question.id)
    )
    topic_ids = challenge.topicIds or []
    if topic_ids:
        statement = statement.where(Question.topicId.in_(topic_ids))
    return [question for question in db.scalars(statement).all() if len(question.options) >= 2]


def _challenge_payload(db: DBSession, challenge: SpeedChallenge) -> dict:
    school_class = db.get(SchoolClass, challenge.classId)
    subject = db.get(Subject, challenge.subjectId)
    topics = db.scalars(select(Topic).where(Topic.id.in_(challenge.topicIds or [])).order_by(Topic.name)).all()
    return {
        "id": challenge.id,
        "name": challenge.name,
        "description": challenge.description,
        "classId": challenge.classId,
        "className": school_class.name if school_class else "",
        "subjectId": challenge.subjectId,
        "subjectName": subject.name if subject else "",
        "topicIds": challenge.topicIds or [],
        "topics": [{"id": topic.id, "name": topic.name} for topic in topics],
        "questionCount": challenge.questionCount,
        "durationSeconds": challenge.durationSeconds,
        "randomizeQuestions": challenge.randomizeQuestions,
        "randomizeOptions": challenge.randomizeOptions,
        "allowMultipleAttempts": challenge.allowMultipleAttempts,
        "maxAttempts": challenge.maxAttempts,
        "correctPoints": challenge.correctPoints,
        "negativeMarking": challenge.negativeMarking,
        "incorrectPoints": challenge.incorrectPoints,
        "status": challenge.status,
        "startsAt": challenge.startsAt,
        "endsAt": challenge.endsAt,
        "leaderboardVisible": challenge.leaderboardVisible,
        "allowReview": challenge.allowReview,
        "createdAt": challenge.createdAt,
        "updatedAt": challenge.updatedAt,
        "questionPoolSize": len(_question_pool(db, challenge)),
    }


def _admin_payload(db: DBSession, challenge: SpeedChallenge) -> dict:
    return _challenge_payload(db, challenge)


def _validate_references(db: DBSession, class_id: str, subject_id: str, topic_ids: list[str]) -> None:
    if not db.get(SchoolClass, class_id):
        raise HTTPException(400, "Class not found")
    if not db.get(Subject, subject_id):
        raise HTTPException(400, "Subject not found")
    if topic_ids:
        topics = db.scalars(select(Topic).where(Topic.id.in_(set(topic_ids)))).all()
        if len(topics) != len(set(topic_ids)) or any(topic.subjectId != subject_id for topic in topics):
            raise HTTPException(400, "Every selected category must belong to the selected subject")


def _serialize_question(question: Question, attempt: SpeedChallengeAttempt, index: int) -> dict:
    options = question.options
    if attempt.challenge.randomizeOptions:
        options = sorted(
            options,
            key=lambda option: hashlib.sha256(f"{attempt.id}:{question.id}:{option.id}".encode()).hexdigest(),
        )
    return {
        "id": question.id,
        "number": index + 1,
        "text": question.text,
        "type": question.type.value,
        "imageUrl": question.imageUrl,
        "topic": question.topic.name if question.topic else None,
        "options": [{"id": option.id, "label": option.label, "text": option.text} for option in options],
    }


def _load_attempt(db: DBSession, attempt_id: str) -> SpeedChallengeAttempt | None:
    return db.scalar(
        select(SpeedChallengeAttempt)
        .options(
            selectinload(SpeedChallengeAttempt.challenge),
            selectinload(SpeedChallengeAttempt.answers).selectinload(SpeedChallengeAnswer.question).selectinload(Question.options),
            selectinload(SpeedChallengeAttempt.answers).selectinload(SpeedChallengeAnswer.question).selectinload(Question.topic),
            selectinload(SpeedChallengeAttempt.answers).selectinload(SpeedChallengeAnswer.option),
        )
        .where(SpeedChallengeAttempt.id == attempt_id)
    )


def _finish_attempt(db: DBSession, attempt: SpeedChallengeAttempt, now: datetime) -> None:
    if attempt.completedAt is not None:
        return
    attempt.completedAt = now
    attempt.unanswered = max(0, len(attempt.questionOrder) - len(attempt.answers))
    db.commit()


def _attempt_payload(db: DBSession, attempt: SpeedChallengeAttempt, now: datetime) -> dict:
    if attempt.completedAt is None and attempt.deadlineAt <= now:
        _finish_attempt(db, attempt, now)
    if attempt.completedAt is None:
        answered_ids = {answer.questionId for answer in attempt.answers}
        index = len(answered_ids)
        current_question = None
        if index < len(attempt.questionOrder):
            question = db.scalar(
                select(Question)
                .options(selectinload(Question.options), selectinload(Question.topic))
                .where(Question.id == attempt.questionOrder[index])
            )
            if question:
                current_question = _serialize_question(question, attempt, index)
        return {
            "id": attempt.id,
            "attemptNumber": attempt.attemptNumber,
            "startedAt": attempt.startedAt,
            "deadlineAt": attempt.deadlineAt,
            "remainingSeconds": max(0, (attempt.deadlineAt - now).total_seconds()),
            "completed": False,
            "score": attempt.score,
            "correct": attempt.correct,
            "incorrect": attempt.incorrect,
            "answered": len(answered_ids),
            "questionTotal": len(attempt.questionOrder),
            "currentQuestion": current_question,
        }

    review = []
    if attempt.challenge.allowReview:
        by_question = {answer.questionId: answer for answer in attempt.answers}
        for index, question_id in enumerate(attempt.questionOrder):
            question = db.scalar(
                select(Question)
                .options(selectinload(Question.options), selectinload(Question.topic))
                .where(Question.id == question_id)
            )
            if not question:
                continue
            answer = by_question.get(question_id)
            review.append({
                **_serialize_question(question, attempt, index),
                "selectedOptionId": answer.optionId if answer else None,
                "correctOptionId": next((option.id for option in question.options if option.isCorrect), None),
                "isCorrect": answer.isCorrect if answer else None,
            })
    return {
        "id": attempt.id,
        "attemptNumber": attempt.attemptNumber,
        "startedAt": attempt.startedAt,
        "deadlineAt": attempt.deadlineAt,
        "completedAt": attempt.completedAt,
        "completed": True,
        "score": attempt.score,
        "correct": attempt.correct,
        "incorrect": attempt.incorrect,
        "unanswered": attempt.unanswered,
        "answered": len(attempt.answers),
        "questionTotal": len(attempt.questionOrder),
        "review": review if attempt.challenge.allowReview else None,
    }


def _leaderboard(db: DBSession, challenge: SpeedChallenge, limit: int = 10) -> list[dict]:
    rows = db.scalars(
        select(SpeedChallengeAttempt)
        .options(
            selectinload(SpeedChallengeAttempt.student).selectinload(Student.schoolClass),
        )
        .where(
            SpeedChallengeAttempt.challengeId == challenge.id,
            SpeedChallengeAttempt.completedAt.is_not(None),
        )
        .order_by(
            SpeedChallengeAttempt.score.desc(),
            SpeedChallengeAttempt.correct.desc(),
            SpeedChallengeAttempt.completedAt.asc(),
        )
        .limit(limit)
    ).all()
    return [
        {
            "rank": rank,
            "studentName": row.student.fullName,
            "className": row.student.schoolClass.name,
            "score": row.score,
            "correct": row.correct,
            "attemptNumber": row.attemptNumber,
        }
        for rank, row in enumerate(rows, start=1)
    ]


@router.get("/admin/speed-challenges")
def admin_list_challenges(db: DBSession = Depends(get_db), admin: User = Admin):
    stmt = select(SpeedChallenge).order_by(SpeedChallenge.updatedAt.desc())
    if admin.role == Role.SCHOOL_ADMIN:
        stmt = stmt.where(SpeedChallenge.schoolId == admin.schoolId)
    rows = db.scalars(stmt).all()
    return [_admin_payload(db, row) for row in rows]


@router.post("/admin/speed-challenges", status_code=201)
def admin_create_challenge(data: ChallengeInput, request: Request, db: DBSession = Depends(get_db), admin: User = Admin):
    _validate_references(db, data.classId, data.subjectId, data.topicIds)
    school_id = admin.schoolId if admin.role == Role.SCHOOL_ADMIN else None
    challenge = SpeedChallenge(**data.model_dump(), schoolId=school_id)
    db.add(challenge)
    db.flush()
    write_audit(db, "SPEED_CHALLENGE_CREATE", {"challengeId": challenge.id}, admin.id, client_ip(request))
    db.commit()
    db.refresh(challenge)
    return _admin_payload(db, challenge)


@router.patch("/admin/speed-challenges/{challenge_id}")
def admin_update_challenge(
    challenge_id: str,
    data: ChallengePatch,
    request: Request,
    db: DBSession = Depends(get_db),
    admin: User = Admin,
):
    challenge = db.get(SpeedChallenge, challenge_id)
    if not challenge:
        raise HTTPException(404, "Speed challenge not found")
    changes = data.model_dump(exclude_unset=True)
    if any(value is None for key, value in changes.items() if key not in {"maxAttempts", "startsAt", "endsAt"}):
        raise HTTPException(400, "Only attempt limits and availability dates may be cleared")
    candidate = {
        "classId": changes.get("classId", challenge.classId),
        "subjectId": changes.get("subjectId", challenge.subjectId),
        "topicIds": changes.get("topicIds", challenge.topicIds or []),
        "startsAt": changes.get("startsAt", challenge.startsAt),
        "endsAt": changes.get("endsAt", challenge.endsAt),
        "allowMultipleAttempts": changes.get("allowMultipleAttempts", challenge.allowMultipleAttempts),
        "maxAttempts": changes.get("maxAttempts", challenge.maxAttempts),
    }
    if candidate["startsAt"] and candidate["endsAt"] and candidate["endsAt"] <= candidate["startsAt"]:
        raise HTTPException(400, "Challenge end date must be after its start date")
    if not candidate["allowMultipleAttempts"] and candidate["maxAttempts"] not in (None, 1):
        raise HTTPException(400, "Maximum attempts must be 1 when multiple attempts are disabled")
    _validate_references(db, candidate["classId"], candidate["subjectId"], candidate["topicIds"] or [])
    for key, value in changes.items():
        setattr(challenge, key, value)
    write_audit(db, "SPEED_CHALLENGE_UPDATE", {"challengeId": challenge.id, "fields": sorted(changes)}, admin.id, client_ip(request))
    db.commit()
    db.refresh(challenge)
    return _admin_payload(db, challenge)


@router.get("/student/speed-challenges")
def student_list_challenges(db: DBSession = Depends(get_db), user: User = StudentUser):
    student = _student_for_user(db, user)
    now = utcnow()
    challenges = db.scalars(
        select(SpeedChallenge)
        .where(SpeedChallenge.classId == student.classId, SpeedChallenge.status == "ACTIVE",
               SpeedChallenge.schoolId == user.schoolId)
        .order_by(SpeedChallenge.name)
    ).all()
    result = []
    for challenge in challenges:
        if challenge.startsAt and challenge.startsAt > now:
            continue
        if challenge.endsAt and challenge.endsAt <= now:
            continue
        attempts = db.scalars(
            select(SpeedChallengeAttempt)
            .where(
                SpeedChallengeAttempt.challengeId == challenge.id,
                SpeedChallengeAttempt.studentId == student.id,
                SpeedChallengeAttempt.completedAt.is_not(None),
            )
            .order_by(SpeedChallengeAttempt.completedAt.desc())
        ).all()
        best = max(attempts, key=lambda row: (row.score, row.correct, -(row.completedAt.timestamp() if row.completedAt else 0)), default=None)
        leaderboard = _leaderboard(db, challenge) if challenge.leaderboardVisible else []
        result.append({
            **_challenge_payload(db, challenge),
            "bestScore": best.score if best else None,
            "highestCorrect": max((row.correct for row in attempts), default=0),
            "attemptsUsed": len(attempts),
            "attemptsRemaining": (
                None if challenge.allowMultipleAttempts and challenge.maxAttempts is None
                else max(0, (challenge.maxAttempts or 1) - len(attempts))
            ),
            "recentAttempts": [
                {"id": row.id, "score": row.score, "correct": row.correct, "completedAt": row.completedAt}
                for row in attempts[:5]
            ],
            "leaderboard": leaderboard,
        })
    return {"challenges": result}


@router.get("/student/speed-challenges/{challenge_id}")
def student_get_challenge(challenge_id: str, db: DBSession = Depends(get_db), user: User = StudentUser):
    student = _student_for_user(db, user)
    challenge = db.get(SpeedChallenge, challenge_id)
    if not challenge or challenge.classId != student.classId or challenge.schoolId != user.schoolId or challenge.status != "ACTIVE":
        raise HTTPException(404, "Speed challenge is unavailable")
    now = utcnow()
    if (challenge.startsAt and challenge.startsAt > now) or (challenge.endsAt and challenge.endsAt <= now):
        raise HTTPException(404, "Speed challenge is unavailable")
    attempts = db.scalars(
        select(SpeedChallengeAttempt)
        .where(
            SpeedChallengeAttempt.challengeId == challenge.id,
            SpeedChallengeAttempt.studentId == student.id,
            SpeedChallengeAttempt.completedAt.is_not(None),
        )
        .order_by(SpeedChallengeAttempt.completedAt.desc())
    ).all()
    return {
        **_challenge_payload(db, challenge),
        "bestScore": max((row.score for row in attempts), default=None),
        "highestCorrect": max((row.correct for row in attempts), default=0),
        "attemptsUsed": len(attempts),
        "attemptsRemaining": (
            None if challenge.allowMultipleAttempts and challenge.maxAttempts is None
            else max(0, (challenge.maxAttempts or 1) - len(attempts))
        ),
        "leaderboard": _leaderboard(db, challenge) if challenge.leaderboardVisible else [],
    }


@router.post("/student/speed-challenges/{challenge_id}/start", status_code=201)
def student_start_challenge(challenge_id: str, db: DBSession = Depends(get_db), user: User = StudentUser):
    student = _student_for_user(db, user)
    challenge = db.get(SpeedChallenge, challenge_id)
    now = utcnow()
    if not challenge or challenge.classId != student.classId or challenge.schoolId != user.schoolId or challenge.status != "ACTIVE":
        raise HTTPException(404, "Speed challenge is unavailable")
    if (challenge.startsAt and challenge.startsAt > now) or (challenge.endsAt and challenge.endsAt <= now):
        raise HTTPException(409, "Speed challenge is outside its availability window")

    active_attempt = db.scalar(
        select(SpeedChallengeAttempt)
        .where(
            SpeedChallengeAttempt.challengeId == challenge.id,
            SpeedChallengeAttempt.studentId == student.id,
            SpeedChallengeAttempt.completedAt.is_(None),
        )
        .order_by(SpeedChallengeAttempt.startedAt.desc())
    )
    if active_attempt:
        loaded = _load_attempt(db, active_attempt.id)
        if loaded:
            return _attempt_payload(db, loaded, now)

    prior_count = db.scalar(
        select(func.count(SpeedChallengeAttempt.id)).where(
            SpeedChallengeAttempt.challengeId == challenge.id,
            SpeedChallengeAttempt.studentId == student.id,
        )
    ) or 0
    maximum = challenge.maxAttempts if challenge.allowMultipleAttempts else 1
    if maximum is not None and prior_count >= maximum:
        raise HTTPException(409, "You have used all attempts for this challenge")

    questions = _question_pool(db, challenge)
    if challenge.randomizeQuestions:
        random.SystemRandom().shuffle(questions)
    if challenge.questionCount:
        questions = questions[:challenge.questionCount]
    if not questions:
        raise HTTPException(409, "This challenge does not have any eligible approved questions")

    attempt = SpeedChallengeAttempt(
        challengeId=challenge.id,
        studentId=student.id,
        attemptNumber=prior_count + 1,
        questionOrder=[question.id for question in questions],
        startedAt=now,
        deadlineAt=now + timedelta(seconds=challenge.durationSeconds),
    )
    db.add(attempt)
    db.commit()
    loaded = _load_attempt(db, attempt.id)
    if not loaded:
        raise HTTPException(500, "Could not load the new challenge attempt")
    return _attempt_payload(db, loaded, now)


@router.get("/student/speed-challenge-attempts/{attempt_id}")
def student_get_attempt(attempt_id: str, db: DBSession = Depends(get_db), user: User = StudentUser):
    student = _student_for_user(db, user)
    attempt = _load_attempt(db, attempt_id)
    if not attempt or attempt.studentId != student.id:
        raise HTTPException(404, "Challenge attempt not found")
    return _attempt_payload(db, attempt, utcnow())


@router.post("/student/speed-challenge-attempts/{attempt_id}/answer")
def student_answer(attempt_id: str, data: AnswerInput, db: DBSession = Depends(get_db), user: User = StudentUser):
    student = _student_for_user(db, user)
    attempt = _load_attempt(db, attempt_id)
    if not attempt or attempt.studentId != student.id:
        raise HTTPException(404, "Challenge attempt not found")
    now = utcnow()
    if attempt.completedAt is not None:
        raise HTTPException(409, "This challenge attempt has already ended")
    if attempt.deadlineAt <= now:
        _finish_attempt(db, attempt, now)
        return {"completed": True, "attempt": _attempt_payload(db, attempt, now)}
    index = len({answer.questionId for answer in attempt.answers})
    if index >= len(attempt.questionOrder) or attempt.questionOrder[index] != data.questionId:
        raise HTTPException(409, "Answer the current question before continuing")
    question = db.scalar(select(Question).options(selectinload(Question.options)).where(Question.id == data.questionId))
    option = db.get(QuestionOption, data.optionId)
    if not question or not option or option.questionId != question.id:
        raise HTTPException(400, "Invalid answer option")

    correct = option.isCorrect
    points = attempt.challenge.correctPoints if correct else (
        -attempt.challenge.incorrectPoints if attempt.challenge.negativeMarking else 0
    )
    answer = SpeedChallengeAnswer(
        attemptId=attempt.id,
        questionId=question.id,
        optionId=option.id,
        isCorrect=correct,
        pointsAwarded=points,
        answeredAt=now,
    )
    attempt.answers.append(answer)
    attempt.score += points
    if correct:
        attempt.correct += 1
    else:
        attempt.incorrect += 1
    completed = len(attempt.answers) >= len(attempt.questionOrder)
    if completed:
        _finish_attempt(db, attempt, now)
    else:
        db.commit()
    refreshed = _load_attempt(db, attempt.id)
    if not refreshed:
        raise HTTPException(500, "Could not load challenge progress")
    return {
        "completed": completed,
        "correct": correct,
        "pointsAwarded": points,
        "attempt": _attempt_payload(db, refreshed, now),
    }


@router.post("/student/speed-challenge-attempts/{attempt_id}/finish")
def student_finish_attempt(attempt_id: str, db: DBSession = Depends(get_db), user: User = StudentUser):
    student = _student_for_user(db, user)
    attempt = _load_attempt(db, attempt_id)
    if not attempt or attempt.studentId != student.id:
        raise HTTPException(404, "Challenge attempt not found")
    now = utcnow()
    if attempt.completedAt is None and attempt.deadlineAt > now:
        raise HTTPException(409, "The challenge timer has not expired")
    _finish_attempt(db, attempt, now)
    return _attempt_payload(db, _load_attempt(db, attempt.id) or attempt, now)

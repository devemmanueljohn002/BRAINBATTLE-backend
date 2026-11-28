from datetime import timedelta
import math
from typing import Literal
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, func, update
from sqlalchemy.orm import Session as DBSession, joinedload
from app.api.deps import get_current_user, require_roles, client_ip
from app.core.time import utcnow
from app.db.session import get_db
from app.models import (User, Role, Student, Question, QuestionOption, LiveCompetition, LiveRound,
    LiveContestant, LiveQuestion, BuzzerEvent, LiveAnswer, ScoreEvent, AuditLog, QStatus)
from app.services.audit import write_audit
from app.services.live_events import live_events

router = APIRouter(prefix="/competitions", tags=["Live Competitions"])
admin_only = require_roles(Role.SUPER_ADMIN, Role.ADMIN, Role.SCHOOL_ADMIN)

class CompetitionCreate(BaseModel):
    name: str = Field(min_length=3, max_length=180)
    description: str | None = None
    format: Literal["INDIVIDUAL", "INTER_CLASS", "HEAD_TO_HEAD", "MULTI_CONTESTANT"] = "INTER_CLASS"
    scheduledAt: str | None = None
    settings: dict = Field(default_factory=dict)

class RoundCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    orderNo: int = Field(default=1, ge=1)
    questionSeconds: int = Field(default=60, ge=5, le=600)
    correctPoints: int = Field(default=10, ge=0, le=1000)
    incorrectPoints: int = Field(default=0, ge=-1000, le=1000)
    noAnswerPoints: int = Field(default=0, ge=-1000, le=1000)
    advanceCount: int | None = Field(default=None, ge=1)

class ContestantAdd(BaseModel):
    studentId: str
    contestantNo: str = Field(min_length=1, max_length=20)
    teamName: str | None = Field(default=None, max_length=100)

class QuestionAdd(BaseModel):
    questionId: str
    orderNo: int = Field(default=1, ge=1)

class ManualScore(BaseModel):
    contestantId: str
    points: int = Field(ge=-10000, le=10000)
    reason: str = Field(min_length=3, max_length=200)

class AnswerSubmit(BaseModel):
    optionId: str


def admin_check(user: User):
    if user.role not in {Role.SUPER_ADMIN, Role.ADMIN, Role.SCHOOL_ADMIN}:
        raise HTTPException(403, "Administrator access required")


def timer_payload(comp: LiveCompetition):
    remaining = comp.timerRemainingSeconds
    if comp.timerStatus == "RUNNING" and comp.questionDeadlineAt:
        remaining = max(0, math.ceil((comp.questionDeadlineAt - utcnow()).total_seconds()))
        if remaining == 0:
            comp.timerStatus = "EXPIRED"
            comp.timerRemainingSeconds = 0
            comp.questionDeadlineAt = None
            comp.buzzerState = "DISABLED"
    elif comp.timerStatus not in {"RUNNING", "PAUSED", "STOPPED", "RESET", "EXPIRED"}:
        comp.timerStatus = "STOPPED"
    return {
        "timerStatus": comp.timerStatus,
        "timerDurationSeconds": comp.timerDurationSeconds,
        "timerRemainingSeconds": remaining,
        "timerDeadlineAt": comp.questionDeadlineAt.isoformat() if comp.questionDeadlineAt else None,
    }


def broadcast_state_payload(db: DBSession, comp: LiveCompetition):
    payload = competition_payload(db, comp)
    payload.update(timer_payload(comp))
    if comp.currentQuestionId:
        liveq = db.get(LiveQuestion, comp.currentQuestionId)
        if liveq:
            question = db.get(Question, liveq.questionId)
            payload["question"] = {"id": liveq.id, "text": question.text,
                "imageUrl": question.imageUrl,
                "options": [{"id": o.id, "label": o.label, "text": o.text} for o in question.options]}
            payload["questionNo"] = liveq.orderNo
    payload["totalQuestions"] = db.scalar(select(func.count(LiveQuestion.id)).join(LiveRound).where(LiveRound.competitionId == comp.id)) or 0
    return payload


def competition_payload(db: DBSession, comp: LiveCompetition):
    contestants = db.scalars(select(LiveContestant).options(joinedload(LiveContestant.student).joinedload(Student.schoolClass)).where(LiveContestant.competitionId == comp.id).order_by(LiveContestant.contestantNo)).unique().all()
    rounds = db.scalars(select(LiveRound).where(LiveRound.competitionId == comp.id).order_by(LiveRound.orderNo)).all()
    timer = timer_payload(comp)
    if timer["timerStatus"] == "EXPIRED":
        db.commit()
    return {"id": comp.id, "name": comp.name, "description": comp.description, "format": comp.format,
        "status": comp.status, "scheduledAt": comp.scheduledAt.isoformat() if comp.scheduledAt else None,
        "currentRoundId": comp.currentRoundId, "currentQuestionId": comp.currentQuestionId,
        **timer,
        "buzzerState": comp.buzzerState, "stateVersion": comp.stateVersion,
        "settings": comp.settings or {}, "rounds": [{"id": r.id, "name": r.name, "orderNo": r.orderNo,
        "questionSeconds": r.questionSeconds, "correctPoints": r.correctPoints, "incorrectPoints": r.incorrectPoints,
        "noAnswerPoints": r.noAnswerPoints, "advanceCount": r.advanceCount, "status": r.status,
        "questions": [{"id": q.id, "questionId": q.questionId, "orderNo": q.orderNo} for q in db.scalars(select(LiveQuestion).where(LiveQuestion.roundId == r.id).order_by(LiveQuestion.orderNo)).all()]} for r in rounds],
        "contestants": [{"id": c.id, "studentId": c.studentId, "name": c.student.fullName,
        "studentCode": c.student.studentCode, "className": c.student.schoolClass.name,
        "photoUrl": c.student.photoUrl, "contestantNo": c.contestantNo, "teamName": c.teamName,
        "score": c.totalScore, "active": c.active, "qualified": c.qualified} for c in contestants]}

@router.post("")
def create_competition(data: CompetitionCreate, request: Request, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp = LiveCompetition(name=data.name.strip(), description=data.description, format=data.format,
        status="DRAFT", scheduledAt=None, settings=data.settings, createdBy=user.id,
        schoolId=user.schoolId if user.role == Role.SCHOOL_ADMIN else None)
    if data.scheduledAt:
        from datetime import datetime
        try: comp.scheduledAt = datetime.fromisoformat(data.scheduledAt.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError: raise HTTPException(400, "scheduledAt must be an ISO date-time")
    db.add(comp); db.flush(); write_audit(db, "LIVE_COMPETITION_CREATED", {"competitionId": comp.id}, user.id, client_ip(request)); db.commit()
    return competition_payload(db, comp)

@router.get("")
def list_competitions(db: DBSession = Depends(get_db), user: User = Depends(get_current_user)):
    stmt=select(LiveCompetition).order_by(LiveCompetition.createdAt.desc())
    if user.role == Role.SCHOOL_ADMIN:
        stmt = stmt.where(LiveCompetition.schoolId == user.schoolId)
    if user.role == Role.STUDENT:
        student=db.scalar(select(Student).where(Student.userId==user.id))
        if not student: return []
        competition_ids=select(LiveContestant.competitionId).where(LiveContestant.studentId==student.id)
        stmt=stmt.where(LiveCompetition.id.in_(competition_ids))
    rows = db.scalars(stmt).all()
    return [{"id": x.id, "name": x.name, "format": x.format, "status": x.status, "scheduledAt": x.scheduledAt.isoformat() if x.scheduledAt else None, "contestantCount": db.scalar(select(func.count(LiveContestant.id)).where(LiveContestant.competitionId == x.id)) or 0} for x in rows]

@router.get("/{competition_id}")
def get_competition(competition_id: str, db: DBSession = Depends(get_db), user: User = Depends(get_current_user)):
    comp = db.get(LiveCompetition, competition_id)
    if not comp: raise HTTPException(404, "Competition not found")
    if user.role == Role.SCHOOL_ADMIN and comp.schoolId != user.schoolId:
        raise HTTPException(403, "Competition belongs to another school")
    if user.role == Role.STUDENT:
        student=db.scalar(select(Student).where(Student.userId==user.id))
        contestant=db.scalar(select(LiveContestant).where(LiveContestant.competitionId==comp.id,LiveContestant.studentId==(student.id if student else ""),LiveContestant.active.is_(True)))
        if not contestant: raise HTTPException(403,"You are not registered for this competition")
        return {"id":comp.id,"name":comp.name,"status":comp.status,"buzzerState":comp.buzzerState,"currentQuestionId":comp.currentQuestionId,"currentRoundId":comp.currentRoundId,"contestantId":contestant.id}
    return competition_payload(db, comp)

@router.post("/{competition_id}/rounds")
def add_round(competition_id: str, data: RoundCreate, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp = db.get(LiveCompetition, competition_id)
    if not comp or comp.status not in {"DRAFT", "SCHEDULED", "READY"}: raise HTTPException(409, "Rounds can only be changed before the competition goes live")
    row = LiveRound(competitionId=comp.id, **data.model_dump()); db.add(row); db.commit(); return {"id": row.id, "name": row.name, "orderNo": row.orderNo}

@router.post("/{competition_id}/contestants")
def add_contestant(competition_id: str, data: ContestantAdd, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp = db.get(LiveCompetition, competition_id)
    student = db.get(Student, data.studentId)
    if not comp or comp.status not in {"DRAFT", "SCHEDULED", "READY"}: raise HTTPException(409, "Contestants cannot be changed after the competition starts")
    if not student: raise HTTPException(404, "Student not found")
    if db.scalar(select(LiveContestant.id).where(LiveContestant.competitionId == comp.id, LiveContestant.studentId == student.id)): raise HTTPException(409, "Student is already registered")
    row = LiveContestant(competitionId=comp.id, studentId=student.id, contestantNo=data.contestantNo, teamName=data.teamName)
    db.add(row); db.commit(); return {"id": row.id, "contestantNo": row.contestantNo}

@router.post("/{competition_id}/rounds/{round_id}/questions")
def add_question(competition_id: str, round_id: str, data: QuestionAdd, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    rnd = db.get(LiveRound, round_id); question = db.get(Question, data.questionId)
    if not rnd or rnd.competitionId != competition_id: raise HTTPException(404, "Round not found")
    if not question or question.status != QStatus.APPROVED or not question.options: raise HTTPException(404, "Approved question not found or has no answer options")
    row = LiveQuestion(roundId=rnd.id, questionId=question.id, orderNo=data.orderNo); db.add(row); db.commit(); return {"id": row.id}

@router.post("/{competition_id}/prepare")
def prepare(competition_id: str, request: Request, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp = db.get(LiveCompetition, competition_id)
    if not comp: raise HTTPException(404, "Competition not found")
    if comp.status not in {"DRAFT", "SCHEDULED", "READY"}: raise HTTPException(409, "Competition cannot be prepared in its current state")
    if not db.scalar(select(LiveRound.id).where(LiveRound.competitionId == comp.id)): raise HTTPException(400, "Add at least one round")
    if not db.scalar(select(LiveContestant.id).where(LiveContestant.competitionId == comp.id)): raise HTTPException(400, "Add at least one contestant")
    comp.status="READY"; comp.stateVersion += 1; write_audit(db,"LIVE_COMPETITION_PREPARED",{"competitionId":comp.id},user.id,client_ip(request)); db.commit(); return {"status":comp.status,"stateVersion":comp.stateVersion}

@router.post("/{competition_id}/start")
def start(competition_id: str, request: Request, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp=db.get(LiveCompetition,competition_id)
    if not comp or comp.status not in {"READY","PAUSED"}: raise HTTPException(409,"Competition must be ready or paused")
    if comp.status=="PAUSED" and comp.pausedAt:
        paused_seconds=max(0,int((utcnow()-comp.pausedAt).total_seconds()))
        if comp.questionDeadlineAt: comp.questionDeadlineAt += timedelta(seconds=paused_seconds)
        comp.buzzerState=(comp.buzzerStateBeforePause or "DISABLED") if (not comp.questionDeadlineAt or comp.questionDeadlineAt > utcnow()) else "DISABLED"
        comp.pausedAt=None; comp.buzzerStateBeforePause=None
    comp.status="LIVE"; comp.stateVersion+=1; write_audit(db,"LIVE_COMPETITION_STARTED",{},user.id,client_ip(request)); db.commit(); background_tasks.add_task(live_events.broadcast, competition_id, {"type":"COMPETITION_STARTED","stateVersion":comp.stateVersion}); return {"status":comp.status,"stateVersion":comp.stateVersion}

@router.post("/{competition_id}/pause")
def pause(competition_id: str, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp=db.get(LiveCompetition,competition_id)
    if not comp or comp.status!="LIVE": raise HTTPException(409,"Only a live competition can be paused")
    comp.pausedAt=utcnow(); comp.buzzerStateBeforePause=comp.buzzerState; comp.status="PAUSED"; comp.buzzerState="DISABLED"; comp.stateVersion+=1; db.commit(); background_tasks.add_task(live_events.broadcast, competition_id, {"type":"COMPETITION_PAUSED","stateVersion":comp.stateVersion}); return {"status":comp.status}

@router.post("/{competition_id}/rounds/{round_id}/open-next-question")
def open_next_question(competition_id: str, round_id: str, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp=db.get(LiveCompetition,competition_id); rnd=db.get(LiveRound,round_id)
    if not comp or comp.status!="LIVE" or not rnd or rnd.competitionId!=comp.id: raise HTTPException(409,"Competition or round is not ready")
    previous = db.get(LiveQuestion, comp.currentQuestionId) if comp.currentQuestionId else None
    query=select(LiveQuestion).where(LiveQuestion.roundId==rnd.id)
    if previous and previous.roundId==rnd.id: query=query.where(LiveQuestion.orderNo>previous.orderNo)
    nxt=db.scalar(query.order_by(LiveQuestion.orderNo).limit(1))
    if not nxt:
        comp.status="COMPLETED"; comp.buzzerState="DISABLED"; comp.timerStatus="STOPPED"
        comp.timerRemainingSeconds=0; comp.questionDeadlineAt=None; comp.stateVersion+=1
        db.commit()
        background_tasks.add_task(live_events.broadcast, competition_id, {"type":"COMPETITION_COMPLETED","stateVersion":comp.stateVersion})
        return {"completed":True,"status":comp.status,"stateVersion":comp.stateVersion}
    comp.currentRoundId=rnd.id; comp.currentQuestionId=nxt.id; comp.questionOpenedAt=utcnow()
    duration=60
    comp.timerDurationSeconds=duration; comp.timerRemainingSeconds=duration
    comp.timerStartedAt=utcnow(); comp.questionDeadlineAt=comp.timerStartedAt+timedelta(seconds=duration)
    comp.timerStatus="RUNNING"; comp.buzzerState="ACTIVE"; comp.stateVersion+=1
    comp.settings={**(comp.settings or {}), "answerRevealed": False}; db.commit()
    q=db.get(Question,nxt.questionId)
    background_tasks.add_task(live_events.broadcast, competition_id, {"type":"QUESTION_OPENED","questionId":nxt.id,"stateVersion":comp.stateVersion})
    return {"question":{"id":nxt.id,"text":q.text,"type":q.type.value,"imageUrl":q.imageUrl,"options":[{"id":o.id,"label":o.label,"text":o.text} for o in q.options]},"questionNo":nxt.orderNo,"seconds":duration,"buzzerState":comp.buzzerState,"stateVersion":comp.stateVersion, **timer_payload(comp)}

@router.post("/{competition_id}/rounds/{round_id}/open-previous-question")
def open_previous_question(competition_id: str, round_id: str, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp = db.get(LiveCompetition, competition_id); rnd = db.get(LiveRound, round_id)
    if not comp or comp.status not in {"LIVE", "PAUSED"} or not rnd or rnd.competitionId != comp.id:
        raise HTTPException(409, "Competition or round is not ready")
    previous = db.get(LiveQuestion, comp.currentQuestionId) if comp.currentQuestionId else None
    query = select(LiveQuestion).where(LiveQuestion.roundId == rnd.id)
    if previous and previous.roundId == rnd.id:
        query = query.where(LiveQuestion.orderNo < previous.orderNo)
    else:
        query = query.where(LiveQuestion.orderNo <= 999999)
    target = db.scalar(query.order_by(LiveQuestion.orderNo.desc()).limit(1))
    if not target:
        raise HTTPException(404, "This is the first question")
    q = db.get(Question, target.questionId)
    comp.currentRoundId = rnd.id; comp.currentQuestionId = target.id; comp.questionOpenedAt = utcnow()
    comp.questionDeadlineAt = None; comp.timerStartedAt = None
    comp.timerDurationSeconds = 60; comp.timerRemainingSeconds = 60; comp.timerStatus = "PAUSED"
    comp.buzzerState = "DISABLED"; comp.stateVersion += 1
    comp.settings = {**(comp.settings or {}), "answerRevealed": False}
    db.commit()
    background_tasks.add_task(live_events.broadcast, competition_id, {"type": "QUESTION_OPENED", "questionId": target.id, "stateVersion": comp.stateVersion})
    return {"question": {"id": target.id, "text": q.text, "type": q.type.value, "imageUrl": q.imageUrl, "options": [{"id": o.id, "label": o.label, "text": o.text} for o in q.options]}, "questionNo": target.orderNo, "seconds": 60, "buzzerState": comp.buzzerState, "stateVersion": comp.stateVersion, **timer_payload(comp)}


@router.post("/{competition_id}/timer/start")
def start_timer(competition_id: str, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp = db.get(LiveCompetition, competition_id)
    if not comp or comp.status != "LIVE" or not comp.currentQuestionId:
        raise HTTPException(409, "A live question is required")
    comp.timerStatus = "RUNNING"; comp.timerDurationSeconds = 60
    comp.timerRemainingSeconds = 60 if comp.timerRemainingSeconds <= 0 else comp.timerRemainingSeconds
    comp.timerStartedAt = utcnow(); comp.questionDeadlineAt = comp.timerStartedAt + timedelta(seconds=comp.timerRemainingSeconds)
    comp.buzzerState = "ACTIVE"; comp.stateVersion += 1; db.commit()
    background_tasks.add_task(live_events.broadcast, competition_id, {"type": "TIMER_STARTED", "stateVersion": comp.stateVersion})
    return timer_payload(comp) | {"stateVersion": comp.stateVersion}


@router.post("/{competition_id}/timer/pause")
def pause_timer(competition_id: str, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp = db.get(LiveCompetition, competition_id)
    if not comp or comp.timerStatus != "RUNNING": raise HTTPException(409, "Timer is not running")
    comp.timerRemainingSeconds = max(0, math.ceil((comp.questionDeadlineAt - utcnow()).total_seconds())) if comp.questionDeadlineAt else comp.timerRemainingSeconds
    if comp.timerRemainingSeconds <= 0:
        comp.timerStatus = "EXPIRED"; comp.questionDeadlineAt = None
    else:
        comp.timerStatus = "PAUSED"; comp.questionDeadlineAt = None
    comp.buzzerState = "DISABLED"; comp.stateVersion += 1; db.commit()
    background_tasks.add_task(live_events.broadcast, competition_id, {"type": "TIMER_PAUSED", "stateVersion": comp.stateVersion})
    return timer_payload(comp) | {"stateVersion": comp.stateVersion}


@router.post("/{competition_id}/timer/resume")
def resume_timer(competition_id: str, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp = db.get(LiveCompetition, competition_id)
    if not comp or comp.status != "LIVE" or not comp.currentQuestionId or comp.timerStatus != "PAUSED":
        raise HTTPException(409, "Timer cannot be resumed")
    if comp.timerRemainingSeconds <= 0: raise HTTPException(409, "Timer has expired")
    comp.timerStatus = "RUNNING"; comp.timerStartedAt = utcnow()
    comp.questionDeadlineAt = comp.timerStartedAt + timedelta(seconds=comp.timerRemainingSeconds)
    comp.buzzerState = "ACTIVE"; comp.stateVersion += 1; db.commit()
    background_tasks.add_task(live_events.broadcast, competition_id, {"type": "TIMER_RESUMED", "stateVersion": comp.stateVersion})
    return timer_payload(comp) | {"stateVersion": comp.stateVersion}


@router.post("/{competition_id}/timer/stop")
def stop_timer(competition_id: str, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp = db.get(LiveCompetition, competition_id)
    if not comp: raise HTTPException(404, "Competition not found")
    if comp.timerStatus == "RUNNING" and comp.questionDeadlineAt:
        comp.timerRemainingSeconds = max(0, math.ceil((comp.questionDeadlineAt - utcnow()).total_seconds()))
    comp.timerStatus = "STOPPED"; comp.questionDeadlineAt = None; comp.buzzerState = "DISABLED"
    comp.stateVersion += 1; db.commit()
    background_tasks.add_task(live_events.broadcast, competition_id, {"type": "TIMER_STOPPED", "stateVersion": comp.stateVersion})
    return timer_payload(comp) | {"stateVersion": comp.stateVersion}


@router.post("/{competition_id}/timer/reset")
def reset_timer(competition_id: str, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp = db.get(LiveCompetition, competition_id)
    if not comp: raise HTTPException(404, "Competition not found")
    comp.timerStatus = "RESET"; comp.timerDurationSeconds = 60; comp.timerRemainingSeconds = 60
    comp.timerStartedAt = None; comp.questionDeadlineAt = None; comp.buzzerState = "DISABLED"
    comp.stateVersion += 1; db.commit()
    background_tasks.add_task(live_events.broadcast, competition_id, {"type": "TIMER_RESET", "stateVersion": comp.stateVersion})
    return timer_payload(comp) | {"stateVersion": comp.stateVersion}


@router.post("/{competition_id}/buzzer")
def buzz(competition_id: str, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role != Role.STUDENT: raise HTTPException(403,"Only registered contestants may buzz")
    student=db.scalar(select(Student).where(Student.userId==user.id))
    comp=db.get(LiveCompetition,competition_id)
    if not student or not comp or comp.status!="LIVE": raise HTTPException(403,"Not eligible to buzz")
    if not comp.questionDeadlineAt or utcnow() > comp.questionDeadlineAt: raise HTTPException(409,"Question buzzer window has closed")
    contestant=db.scalar(select(LiveContestant).where(LiveContestant.competitionId==comp.id,LiveContestant.studentId==student.id,LiveContestant.active.is_(True)))
    if not contestant: raise HTTPException(403,"You are not registered for this competition")
    # Conditional state update is the atomic winner election; only one concurrent request can win.
    changed=db.execute(update(LiveCompetition).where(LiveCompetition.id==comp.id,LiveCompetition.status=="LIVE",LiveCompetition.buzzerState=="ACTIVE").values(buzzerState="LOCKED",stateVersion=LiveCompetition.stateVersion+1))
    seq=(db.scalar(select(func.max(BuzzerEvent.sequenceNo)).where(BuzzerEvent.competitionId==comp.id)) or 0)+1
    accepted=changed.rowcount==1
    event=BuzzerEvent(competitionId=comp.id,roundId=comp.currentRoundId,questionId=comp.currentQuestionId,contestantId=contestant.id,accepted=accepted,sequenceNo=seq,reason=None if accepted else "Buzzer is not active or another contestant has buzzed")
    db.add(event); db.commit()
    if accepted: background_tasks.add_task(live_events.broadcast, competition_id, {"type":"BUZZER_WINNER","contestantId":contestant.id,"receivedAt":event.receivedAt.isoformat()})
    if accepted: return {"accepted":True,"message":"You buzzed first. Wait for the presenter.","contestantId":contestant.id,"receivedAt":event.receivedAt.isoformat()}
    return {"accepted":False,"message":event.reason}

@router.post("/{competition_id}/answer")
def submit_answer(competition_id: str, data: AnswerSubmit, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role != Role.STUDENT: raise HTTPException(403,"Student access required")
    student=db.scalar(select(Student).where(Student.userId==user.id)); comp=db.get(LiveCompetition,competition_id)
    if not student or not comp or comp.status!="LIVE" or not comp.currentQuestionId: raise HTTPException(409,"No active question")
    if not comp.questionDeadlineAt or utcnow() > comp.questionDeadlineAt: raise HTTPException(409,"Answer time has expired")
    contestant=db.scalar(select(LiveContestant).where(LiveContestant.competitionId==comp.id,LiveContestant.studentId==student.id,LiveContestant.active.is_(True)))
    if not contestant: raise HTTPException(403,"Not a contestant")
    win=db.scalar(select(BuzzerEvent).where(BuzzerEvent.competitionId==comp.id,BuzzerEvent.questionId==comp.currentQuestionId,BuzzerEvent.accepted.is_(True)))
    if not win or win.contestantId!=contestant.id: raise HTTPException(403,"Only the first contestant may answer")
    liveq=db.get(LiveQuestion,comp.currentQuestionId); option=db.get(QuestionOption,data.optionId)
    if not liveq or not option or option.questionId!=liveq.questionId: raise HTTPException(400,"Invalid answer option")
    if db.scalar(select(LiveAnswer.id).where(LiveAnswer.liveQuestionId==liveq.id,LiveAnswer.contestantId==contestant.id)): raise HTTPException(409,"Answer already submitted")
    rnd=db.get(LiveRound,liveq.roundId); correct=bool(option.isCorrect); points=rnd.correctPoints if correct else rnd.incorrectPoints
    db.add(LiveAnswer(competitionId=comp.id,liveQuestionId=liveq.id,contestantId=contestant.id,optionId=option.id,isCorrect=correct,pointsAwarded=points))
    contestant.totalScore+=points
    db.add(ScoreEvent(competitionId=comp.id,contestantId=contestant.id,roundId=rnd.id,points=points,reason="Correct answer" if correct else "Incorrect answer",actorId=None))
    comp.buzzerState="DISABLED"; comp.stateVersion+=1; db.commit()
    background_tasks.add_task(live_events.broadcast, competition_id, {"type":"ANSWER_SUBMITTED","contestantId":contestant.id,"correct":correct,"points":points})
    return {"submitted":True,"correct":correct,"pointsAwarded":points,"totalScore":contestant.totalScore}

@router.post("/{competition_id}/scores/adjust")
def adjust_score(competition_id: str, data: ManualScore, request: Request, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp=db.get(LiveCompetition,competition_id); contestant=db.get(LiveContestant,data.contestantId)
    if not comp or not contestant or contestant.competitionId!=comp.id: raise HTTPException(404,"Competition contestant not found")
    contestant.totalScore+=data.points; db.add(ScoreEvent(competitionId=comp.id,contestantId=contestant.id,roundId=comp.currentRoundId,points=data.points,reason=data.reason,actorId=user.id)); write_audit(db,"LIVE_SCORE_ADJUSTED",{"contestantId":contestant.id,"points":data.points,"reason":data.reason},user.id,client_ip(request)); db.commit(); background_tasks.add_task(live_events.broadcast, competition_id, {"type":"SCORE_UPDATED","contestantId":contestant.id,"totalScore":contestant.totalScore}); return {"totalScore":contestant.totalScore}

@router.get("/{competition_id}/leaderboard")
def leaderboard(competition_id: str, db: DBSession = Depends(get_db), user: User = Depends(get_current_user)):
    comp=db.get(LiveCompetition,competition_id)
    if not comp: raise HTTPException(404,"Competition not found")
    rows=db.scalars(select(LiveContestant).options(joinedload(LiveContestant.student).joinedload(Student.schoolClass)).where(LiveContestant.competitionId==comp.id,LiveContestant.active.is_(True)).order_by(LiveContestant.totalScore.desc(),LiveContestant.contestantNo)).unique().all()
    return [{"position":i+1,"contestantNo":x.contestantNo,"name":x.student.fullName,"className":x.student.schoolClass.name,"teamName":x.teamName,"score":x.totalScore} for i,x in enumerate(rows)]

@router.post("/{competition_id}/finish")
def finish(competition_id: str, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp=db.get(LiveCompetition,competition_id)
    if not comp or comp.status not in {"LIVE","PAUSED"}: raise HTTPException(409,"Competition cannot be completed")
    comp.status="COMPLETED"; comp.buzzerState="DISABLED"; comp.stateVersion+=1; db.commit()
    board=leaderboard(competition_id,db,user)
    background_tasks.add_task(live_events.broadcast, competition_id, {"type":"COMPETITION_COMPLETED","stateVersion":comp.stateVersion})
    return {"status":comp.status,"winner":board[0] if board else None,"leaderboard":board}

@router.post("/{competition_id}/display/reveal")
def reveal(competition_id: str, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp=db.get(LiveCompetition,competition_id)
    if not comp or not comp.currentQuestionId: raise HTTPException(409,"No current question")
    liveq=db.get(LiveQuestion,comp.currentQuestionId); question=db.get(Question,liveq.questionId)
    correct=next((o for o in question.options if o.isCorrect),None)
    comp.buzzerState="DISABLED"; comp.stateVersion+=1; comp.settings={**(comp.settings or {}), "answerRevealed": True}; db.commit()
    background_tasks.add_task(live_events.broadcast, competition_id, {"type":"ANSWER_REVEALED","stateVersion":comp.stateVersion})
    return {"revealed":True,"correctOption":{"id":correct.id,"label":correct.label,"text":correct.text} if correct else None,"explanation":question.explanation}

@router.get("/{competition_id}/current-question")
def current_question(competition_id: str, db: DBSession = Depends(get_db), user: User = Depends(get_current_user)):
    comp=db.get(LiveCompetition,competition_id)
    if not comp or not comp.currentQuestionId: raise HTTPException(404,"No active question")
    if user.role==Role.STUDENT:
        student=db.scalar(select(Student).where(Student.userId==user.id))
        if not student or not db.scalar(select(LiveContestant.id).where(LiveContestant.competitionId==comp.id,LiveContestant.studentId==student.id,LiveContestant.active.is_(True))): raise HTTPException(403,"Not a contestant")
    liveq=db.get(LiveQuestion,comp.currentQuestionId); question=db.get(Question,liveq.questionId)
    timer = timer_payload(comp)
    if timer["timerStatus"] == "EXPIRED":
        db.commit()
    revealed_answer = None
    if (comp.settings or {}).get("answerRevealed"):
        correct = next((option for option in question.options if option.isCorrect), None)
        if correct:
            revealed_answer = {"id": correct.id, "label": correct.label, "text": correct.text, "explanation": question.explanation}
    return {"id": liveq.id, "text": question.text, "imageUrl": question.imageUrl, "revealedAnswer": revealed_answer,
        "options": [{"id": o.id, "label": o.label, "text": o.text} for o in question.options],
        "buzzerState": comp.buzzerState, "deadlineAt": comp.questionDeadlineAt.isoformat() if comp.questionDeadlineAt else None,
        "secondsRemaining": timer["timerRemainingSeconds"], **timer}

@router.get("/{competition_id}/public-display")
def public_display(competition_id: str, db: DBSession = Depends(get_db)):
    comp=db.get(LiveCompetition,competition_id)
    if not comp: raise HTTPException(404,"Competition not found")
    question_data=None; reveal_data=None
    if comp.currentQuestionId:
        liveq=db.get(LiveQuestion,comp.currentQuestionId); question=db.get(Question,liveq.questionId)
        question_data={"text":question.text,"imageUrl":question.imageUrl,"options":[{"label":o.label,"text":o.text} for o in question.options]}
        if (comp.settings or {}).get("answerRevealed"):
            correct=next((o for o in question.options if o.isCorrect),None)
            reveal_data={"label":correct.label,"text":correct.text} if correct else None
    rows=db.scalars(select(LiveContestant).options(joinedload(LiveContestant.student).joinedload(Student.schoolClass)).where(LiveContestant.competitionId==comp.id,LiveContestant.active.is_(True)).order_by(LiveContestant.totalScore.desc(),LiveContestant.contestantNo)).unique().all()
    timer = timer_payload(comp)
    if timer["timerStatus"] == "EXPIRED":
        db.commit()
    rnd = db.get(LiveRound, comp.currentRoundId) if comp.currentRoundId else None
    liveq = db.get(LiveQuestion, comp.currentQuestionId) if comp.currentQuestionId else None
    total = db.scalar(select(func.count(LiveQuestion.id)).join(LiveRound).where(LiveRound.competitionId == comp.id)) or 0
    return {"id":comp.id,"name":comp.name,"status":comp.status,"buzzerState":comp.buzzerState,
        "deadlineAt":comp.questionDeadlineAt.isoformat() if comp.questionDeadlineAt else None,
        "roundName":rnd.name if rnd else None,"question":question_data,"revealedAnswer":reveal_data,
        "questionNo":liveq.orderNo if liveq else 0,"totalQuestions":total, **timer,
        "leaderboard":[{"position":i+1,"name":x.student.fullName,"className":x.student.schoolClass.name,"score":x.totalScore,"contestantNo":x.contestantNo} for i,x in enumerate(rows)]}

@router.post("/{competition_id}/rounds/{round_id}/advance")
def advance_round(competition_id: str, round_id: str, request: Request, background_tasks: BackgroundTasks, db: DBSession = Depends(get_db), user: User = Depends(admin_only)):
    comp=db.get(LiveCompetition,competition_id); rnd=db.get(LiveRound,round_id)
    if not comp or not rnd or rnd.competitionId!=comp.id: raise HTTPException(404,"Competition round not found")
    if comp.status not in {"LIVE","PAUSED"}: raise HTTPException(409,"Competition must be live or paused")
    contestants=db.scalars(select(LiveContestant).where(LiveContestant.competitionId==comp.id,LiveContestant.active.is_(True))).all()
    scores=[]
    for contestant in contestants:
        score=db.scalar(select(func.coalesce(func.sum(ScoreEvent.points),0)).where(ScoreEvent.competitionId==comp.id,ScoreEvent.contestantId==contestant.id,ScoreEvent.roundId==rnd.id)) or 0
        scores.append((score,contestant))
    scores.sort(key=lambda item:(-item[0],item[1].contestantNo))
    count=rnd.advanceCount if rnd.advanceCount is not None else len(scores)
    qualifiers={row.id for _,row in scores[:count]}
    for _,row in scores:
        row.qualified=row.id in qualifiers
        row.active=row.id in qualifiers
    rnd.status="COMPLETED"
    next_round=db.scalar(select(LiveRound).where(LiveRound.competitionId==comp.id,LiveRound.orderNo>rnd.orderNo).order_by(LiveRound.orderNo).limit(1))
    if next_round:
        next_round.status="READY"; comp.currentRoundId=next_round.id; comp.currentQuestionId=None; comp.questionOpenedAt=None; comp.questionDeadlineAt=None; comp.buzzerState="DISABLED"
    comp.stateVersion+=1
    write_audit(db,"LIVE_ROUND_ADVANCED",{"roundId":rnd.id,"qualifiedContestantIds":list(qualifiers),"nextRoundId":next_round.id if next_round else None},user.id,client_ip(request))
    db.commit()
    background_tasks.add_task(live_events.broadcast, competition_id, {"type":"ROUND_ADVANCED","roundId":rnd.id,"nextRoundId":next_round.id if next_round else None,"stateVersion":comp.stateVersion})
    return {"completedRound":rnd.name,"nextRoundId":next_round.id if next_round else None,"qualified":[{"contestantId":row.id,"studentId":row.studentId,"score":score} for score,row in scores if row.id in qualifiers]}

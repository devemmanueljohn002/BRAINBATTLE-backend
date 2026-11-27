def test_health_and_authentication_boundary(client):
    assert client.get("/").json()["status"] == "online"
    assert client.get("/health").json() == {"status": "healthy"}
    assert client.get("/health/db").json()["database"] == "connected"
    assert client.get("/healthz").status_code == 200
    response = client.get("/api/v1/admin/overview")
    assert response.status_code == 401
    invalid = client.post("/api/v1/auth/login", json={"loginId": "missing", "password": "wrong"})
    assert invalid.status_code == 401


def test_production_vercel_origin_is_allowed_for_login(client):
    response = client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": "https://brainbattle-beige.vercel.app",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://brainbattle-beige.vercel.app"


def test_admin_student_exam_workflow_and_answer_secrecy(client):
    login = client.post("/api/v1/auth/login", json={"loginId": "test-admin", "password": "Strong-Test-Password-123"})
    assert login.status_code == 200
    assert login.json()["role"] == "ADMIN"

    school_class = client.post("/api/v1/admin/classes", json={"name": "JSS1", "category": "JUNIOR"})
    assert school_class.status_code == 201, school_class.text
    class_id = school_class.json()["id"]

    subject = client.post("/api/v1/admin/subjects", json={"name": "Mathematics"})
    assert subject.status_code == 201, subject.text
    subject_id = subject.json()["id"]

    question = client.post("/api/v1/admin/questions", json={
        "text": "What is 1 + 1?", "subjectId": subject_id, "classId": class_id,
        "difficulty": "EASY", "marks": 2,
        "options": [
            {"label": "A", "text": "2", "isCorrect": True},
            {"label": "B", "text": "3", "isCorrect": False},
            {"label": "C", "text": "4", "isCorrect": False},
            {"label": "D", "text": "5", "isCorrect": False},
        ],
    })
    assert question.status_code == 201, question.text
    correct_option_id = next(option["id"] for option in question.json()["options"] if option["isCorrect"])

    student = client.post("/api/v1/admin/students", json={
        "studentCode": "STU-001", "fullName": "Sample Student", "classId": class_id,
        "password": "Student-Password-123",
    })
    assert student.status_code == 201, student.text
    student_id = student.json()["id"]
    round_response = client.post("/api/v1/admin/rounds", json={"name": "Preliminary", "type": "PRELIM", "orderNo": 1, "advanceCount": 1})
    assert round_response.status_code == 201, round_response.text
    round_id = round_response.json()["id"]
    participants = client.post(f"/api/v1/admin/rounds/{round_id}/participants", json={"studentIds": [student_id]})
    assert participants.status_code == 201, participants.text

    from datetime import datetime, timedelta, timezone
    now = datetime.now()
    exam = client.post("/api/v1/admin/examinations", json={
        "title": "Mathematics Test", "classId": class_id, "roundId": round_id, "durationMin": 20,
        "startsAt": (now - timedelta(minutes=2)).isoformat(),
        "endsAt": (now + timedelta(minutes=30)).isoformat(), "questionCount": 1,
    })
    assert exam.status_code == 201, exam.text
    exam_id = exam.json()["id"]
    assert client.patch(f"/api/v1/admin/examinations/{exam_id}", json={"action": "GO_LIVE"}).status_code == 200

    student_client = client.__class__(client.app)
    student_login = student_client.post("/api/v1/auth/login", json={"loginId": "STU-001", "password": "Student-Password-123"})
    assert student_login.status_code == 200

    before_start = student_client.get(f"/api/v1/student/exams/{exam_id}")
    assert before_start.status_code == 200
    assert before_start.json()["submitted"] is False
    assert before_start.json()["questions"] == []

    start = student_client.post(f"/api/v1/student/exams/{exam_id}", json={"action": "start"})
    assert start.status_code == 200, start.text
    active = student_client.get(f"/api/v1/student/exams/{exam_id}")
    assert active.status_code == 200
    paused = client.patch(f"/api/v1/admin/examinations/{exam_id}", json={"action": "PAUSE"})
    assert paused.status_code == 200
    paused_view = student_client.get(f"/api/v1/student/exams/{exam_id}")
    assert paused_view.json()["paused"] is True
    blocked_save = student_client.post(f"/api/v1/student/exams/{exam_id}", json={"action": "visibility"})
    assert blocked_save.status_code == 409
    resumed = client.patch(f"/api/v1/admin/examinations/{exam_id}", json={"action": "RESUME"})
    assert resumed.status_code == 200
    active = student_client.get(f"/api/v1/student/exams/{exam_id}")
    assert active.status_code == 200
    public_question = active.json()["questions"][0]
    assert "isCorrect" not in str(public_question)
    assert all("isCorrect" not in option for option in public_question["options"])

    save = student_client.post(f"/api/v1/student/exams/{exam_id}", json={
        "action": "save", "questionId": public_question["id"], "optionId": correct_option_id, "flagged": False,
    })
    assert save.status_code == 200, save.text
    submit = student_client.post(f"/api/v1/student/exams/{exam_id}", json={"action": "submit"})
    assert submit.status_code == 200, submit.text

    publish = client.patch(f"/api/v1/admin/examinations/{exam_id}", json={"action": "PUBLISH_RESULTS"})
    assert publish.status_code == 200
    result = student_client.get(f"/api/v1/student/exams/{exam_id}")
    assert result.json()["submitted"] is True
    assert result.json()["result"]["published"] is True
    assert result.json()["result"]["score"] == 2
    leaderboard = student_client.get(f"/api/v1/leaderboard?roundId={round_id}")
    assert leaderboard.status_code == 200
    assert leaderboard.json()["classes"][0]["className"] == "JSS1"
    assert leaderboard.json()["classes"][0]["avgPercent"] == 100.0
    scores = client.post("/api/v1/admin/class-scores/recalculate", json={"roundId": round_id})
    assert scores.status_code == 200, scores.text
    snapshot = client.post(f"/api/v1/admin/rounds/{round_id}/leaderboard/generate")
    assert snapshot.status_code == 200, snapshot.text
    saved = client.get(f"/api/v1/admin/leaderboards?roundId={round_id}")
    assert saved.status_code == 200
    assert len(saved.json()) == 2


def test_teacher_account_and_class_assignment(client):
    login = client.post("/api/v1/auth/login", json={"loginId": "test-admin", "password": "Strong-Test-Password-123"})
    assert login.status_code == 200
    school_class = client.post("/api/v1/admin/classes", json={"name": "SS1", "category": "SENIOR"})
    assert school_class.status_code == 201
    teacher = client.post("/api/v1/admin/teachers", json={
        "loginId": "teacher-01", "fullName": "Test Teacher", "password": "Teacher-Password-123",
    })
    assert teacher.status_code == 201, teacher.text
    assigned = client.patch(f"/api/v1/admin/classes/{school_class.json()['id']}", json={"teacherId": teacher.json()['id']})
    assert assigned.status_code == 200, assigned.text

    from fastapi.testclient import TestClient
    teacher_client = TestClient(client.app)
    teacher_login = teacher_client.post("/api/v1/auth/login", json={"loginId": "teacher-01", "password": "Teacher-Password-123"})
    assert teacher_login.status_code == 200
    dashboard = teacher_client.get("/api/v1/teacher/dashboard")
    assert dashboard.status_code == 200, dashboard.text
    assert dashboard.json()['teacher']['fullName'] == 'Test Teacher'
    assert dashboard.json()['classes'][0]['name'] == 'SS1'


def test_csv_question_preview_import_duplicate_and_validation(client):
    login = client.post("/api/v1/auth/login", json={"loginId": "test-admin", "password": "Strong-Test-Password-123"})
    assert login.status_code == 200

    csv_text = (
        "question_number,class,subject,question_type,question,option_a,option_b,option_c,option_d,"
        "correct_answer,difficulty,status,marks\r\n"
        "1,JSS 1,Mathematics,MCQ,What is 5 + 5?,8,9,10,11,C,EASY,APPROVED,1\r\n"
        "2,JSS 1,Mathematics,MCQ,What is 5 + 5?,8,9,10,11,C,EASY,APPROVED,1\r\n"
        "3,JSS 1,Mathematics,MCQ,,8,9,10,11,C,EASY,APPROVED,1\r\n"
    )

    preview = client.post(
        "/api/v1/admin/questions/import-csv",
        files={"file": ("questions.csv", csv_text.encode("utf-8-sig"), "text/csv")},
        data={"mode": "preview"},
    )
    assert preview.status_code == 200
    assert preview.json()["invalid"] == 3

    school_class = client.post("/api/v1/admin/classes", json={"name": "JSS 1", "category": "JUNIOR"})
    assert school_class.status_code == 201
    subject = client.post("/api/v1/admin/subjects", json={"name": "Mathematics"})
    assert subject.status_code == 201

    preview = client.post(
        "/api/v1/admin/questions/import-csv",
        files={"file": ("questions.csv", csv_text.encode("utf-8-sig"), "text/csv")},
        data={"mode": "preview"},
    )
    assert preview.status_code == 200, preview.text
    payload = preview.json()
    assert payload["total"] == 3
    assert payload["valid"] == 2
    assert payload["invalid"] == 1
    assert payload["duplicates"] == 1

    first_row = payload["rows"][0]["row"]
    imported = client.post(
        "/api/v1/admin/questions/import-csv",
        files={"file": ("questions.csv", csv_text.encode("utf-8-sig"), "text/csv")},
        data={"mode": "import", "selectedRows": str(first_row)},
    )
    assert imported.status_code == 200, imported.text
    result = imported.json()
    assert result["successfullyImported"] == 1
    assert result["duplicates"] == 0
    assert len(client.get("/api/v1/admin/questions").json()) == 1


def test_csv_question_import_rejects_unauthorized_and_non_csv(client):
    unauthorized = client.post(
        "/api/v1/admin/questions/import-csv",
        files={"file": ("questions.txt", b"not a csv", "text/plain")},
        data={"mode": "preview"},
    )
    assert unauthorized.status_code == 401

    login = client.post("/api/v1/auth/login", json={"loginId": "test-admin", "password": "Strong-Test-Password-123"})
    assert login.status_code == 200
    non_csv = client.post(
        "/api/v1/admin/questions/import-csv",
        files={"file": ("questions.txt", b"not a csv", "text/plain")},
        data={"mode": "preview"},
    )
    assert non_csv.status_code == 400

    malformed = client.post(
        "/api/v1/admin/questions/import-csv",
        files={"file": ("questions.csv", b"wrong,header\r\n1,x\r\n", "text/csv")},
        data={"mode": "preview"},
    )
    assert malformed.status_code == 400


def test_live_competition_buzzer_scoring_and_public_answer_secrecy(client):
    from fastapi.testclient import TestClient
    from datetime import datetime
    assert client.post("/api/v1/auth/login", json={"loginId": "test-admin", "password": "Strong-Test-Password-123"}).status_code == 200
    school_class = client.post("/api/v1/admin/classes", json={"name": "JSS2", "category": "JUNIOR"}).json()
    subject = client.post("/api/v1/admin/subjects", json={"name": "Basic Science"}).json()
    student = client.post("/api/v1/admin/students", json={"studentCode": "QUIZ-001", "fullName": "Quiz Contestant", "classId": school_class["id"], "password": "Student-Password-123"}).json()
    second_student = client.post("/api/v1/admin/students", json={"studentCode": "QUIZ-002", "fullName": "Second Contestant", "classId": school_class["id"], "password": "Student-Password-456"}).json()
    question = client.post("/api/v1/admin/questions", json={
        "text": "Which planet is known as the Red Planet?", "subjectId": subject["id"], "classId": school_class["id"], "difficulty": "EASY",
        "options": [{"label":"A","text":"Venus","isCorrect":False},{"label":"B","text":"Mars","isCorrect":True},{"label":"C","text":"Jupiter","isCorrect":False},{"label":"D","text":"Saturn","isCorrect":False}]
    })
    assert question.status_code == 201, question.text
    question = question.json()
    competition = client.post("/api/v1/competitions", json={"name":"JSS Inter-Class Challenge","format":"INTER_CLASS"})
    assert competition.status_code == 200, competition.text
    comp_id = competition.json()["id"]
    rnd = client.post(f"/api/v1/competitions/{comp_id}/rounds", json={"name":"Preliminary","orderNo":1,"questionSeconds":60,"correctPoints":10,"incorrectPoints":-2})
    assert rnd.status_code == 200, rnd.text
    round_id = rnd.json()["id"]
    assert client.post(f"/api/v1/competitions/{comp_id}/contestants", json={"studentId":student["id"],"contestantNo":"01"}).status_code == 200
    assert client.post(f"/api/v1/competitions/{comp_id}/contestants", json={"studentId":second_student["id"],"contestantNo":"02"}).status_code == 200
    assert client.post(f"/api/v1/competitions/{comp_id}/rounds/{round_id}/questions", json={"questionId":question["id"],"orderNo":1}).status_code == 200
    assert client.post(f"/api/v1/competitions/{comp_id}/prepare").status_code == 200
    assert client.post(f"/api/v1/competitions/{comp_id}/start").status_code == 200
    opened = client.post(f"/api/v1/competitions/{comp_id}/rounds/{round_id}/open-next-question")
    assert opened.status_code == 200, opened.text
    assert all("isCorrect" not in option for option in opened.json()["question"]["options"])
    student_client = TestClient(client.app)
    assert student_client.post("/api/v1/auth/login", json={"loginId":"QUIZ-001","password":"Student-Password-123"}).status_code == 200
    buzz = student_client.post(f"/api/v1/competitions/{comp_id}/buzzer")
    assert buzz.status_code == 200 and buzz.json()["accepted"] is True
    second_client = TestClient(client.app)
    assert second_client.post("/api/v1/auth/login", json={"loginId":"QUIZ-002","password":"Student-Password-456"}).status_code == 200
    second_buzz = second_client.post(f"/api/v1/competitions/{comp_id}/buzzer")
    assert second_buzz.status_code == 200 and second_buzz.json()["accepted"] is False
    options = opened.json()["question"]["options"]
    answer = student_client.post(f"/api/v1/competitions/{comp_id}/answer", json={"optionId":next(x["id"] for x in options if x["label"]=="B")})
    assert answer.status_code == 200, answer.text
    assert answer.json()["correct"] is True and answer.json()["totalScore"] == 10
    board = client.get(f"/api/v1/competitions/{comp_id}/leaderboard")
    assert board.status_code == 200 and board.json()[0]["score"] == 10
    public = client.get(f"/api/v1/competitions/{comp_id}/public-display")
    assert public.status_code == 200 and public.json()["revealedAnswer"] is None


def test_live_question_timer_controls_previous_next_and_reveal(client):
    assert client.post("/api/v1/auth/login", json={"loginId": "test-admin", "password": "Strong-Test-Password-123"}).status_code == 200
    school_class = client.post("/api/v1/admin/classes", json={"name": "Timer Class", "category": "SENIOR"}).json()
    subject = client.post("/api/v1/admin/subjects", json={"name": "Timer Subject"}).json()

    question_ids = []
    for index, text in enumerate(("Timer question one", "Timer question two"), start=1):
        created = client.post("/api/v1/admin/questions", json={
            "text": text,
            "subjectId": subject["id"],
            "classId": school_class["id"],
            "difficulty": "MEDIUM",
            "options": [
                {"label": "A", "text": "One", "isCorrect": True},
                {"label": "B", "text": "Two", "isCorrect": False},
                {"label": "C", "text": "Three", "isCorrect": False},
                {"label": "D", "text": "Four", "isCorrect": False},
            ],
        })
        assert created.status_code == 201, created.text
        question_ids.append(created.json()["id"])

    competition = client.post("/api/v1/competitions", json={"name": "Timer Test Championship", "format": "INDIVIDUAL"})
    assert competition.status_code == 200
    comp_id = competition.json()["id"]
    rnd = client.post(f"/api/v1/competitions/{comp_id}/rounds", json={"name": "Final", "orderNo": 1, "questionSeconds": 60})
    round_id = rnd.json()["id"]
    for index, question_id in enumerate(question_ids, start=1):
        assert client.post(f"/api/v1/competitions/{comp_id}/rounds/{round_id}/questions", json={"questionId": question_id, "orderNo": index}).status_code == 200

    student = client.post("/api/v1/admin/students", json={"studentCode": "TIMER-001", "fullName": "Timer Student", "classId": school_class["id"], "password": "Student-Password-123"}).json()
    assert client.post(f"/api/v1/competitions/{comp_id}/contestants", json={"studentId": student["id"], "contestantNo": "01"}).status_code == 200
    assert client.post(f"/api/v1/competitions/{comp_id}/prepare").status_code == 200
    assert client.post(f"/api/v1/competitions/{comp_id}/start").status_code == 200

    first = client.post(f"/api/v1/competitions/{comp_id}/rounds/{round_id}/open-next-question")
    assert first.status_code == 200, first.text
    assert first.json()["timerStatus"] == "RUNNING"
    assert first.json()["timerRemainingSeconds"] == 60

    paused = client.post(f"/api/v1/competitions/{comp_id}/timer/pause")
    assert paused.status_code == 200
    assert paused.json()["timerStatus"] == "PAUSED"
    paused_remaining = paused.json()["timerRemainingSeconds"]

    resumed = client.post(f"/api/v1/competitions/{comp_id}/timer/resume")
    assert resumed.status_code == 200
    assert resumed.json()["timerStatus"] == "RUNNING"
    assert resumed.json()["timerRemainingSeconds"] >= paused_remaining - 1

    stopped = client.post(f"/api/v1/competitions/{comp_id}/timer/stop")
    assert stopped.status_code == 200 and stopped.json()["timerStatus"] == "STOPPED"

    reset = client.post(f"/api/v1/competitions/{comp_id}/timer/reset")
    assert reset.status_code == 200
    assert reset.json()["timerStatus"] == "RESET"
    assert reset.json()["timerRemainingSeconds"] == 60

    second = client.post(f"/api/v1/competitions/{comp_id}/rounds/{round_id}/open-next-question")
    assert second.status_code == 200
    assert second.json()["questionNo"] == 2

    previous = client.post(f"/api/v1/competitions/{comp_id}/rounds/{round_id}/open-previous-question")
    assert previous.status_code == 200
    assert previous.json()["questionNo"] == 1
    assert previous.json()["timerStatus"] == "PAUSED"
    assert previous.json()["timerRemainingSeconds"] == 60

    revealed = client.post(f"/api/v1/competitions/{comp_id}/display/reveal")
    assert revealed.status_code == 200
    public = client.get(f"/api/v1/competitions/{comp_id}/public-display")
    assert public.status_code == 200
    assert public.json()["revealedAnswer"] is not None


def test_speed_challenge_student_flow_scoring_and_visibility(client):
    from fastapi.testclient import TestClient

    login = client.post("/api/v1/auth/login", json={"loginId": "test-admin", "password": "Strong-Test-Password-123"})
    assert login.status_code == 200
    school_class = client.post("/api/v1/admin/classes", json={"name": "JSS3", "category": "JUNIOR"}).json()
    subject = client.post("/api/v1/admin/subjects", json={"name": "Mathematics"}).json()
    question = client.post("/api/v1/admin/questions", json={
        "text": "What is 1 + 1?",
        "subjectId": subject["id"],
        "classId": school_class["id"],
        "difficulty": "EASY",
        "options": [
            {"label": "A", "text": "2", "isCorrect": True},
            {"label": "B", "text": "3", "isCorrect": False},
            {"label": "C", "text": "4", "isCorrect": False},
            {"label": "D", "text": "5", "isCorrect": False},
        ],
    })
    assert question.status_code == 201, question.text
    question = question.json()
    correct_option = next(option["id"] for option in question["options"] if option["isCorrect"])
    student = client.post("/api/v1/admin/students", json={
        "studentCode": "SPEED-001",
        "fullName": "Speed Student",
        "classId": school_class["id"],
        "password": "Student-Password-123",
    })
    assert student.status_code == 201, student.text

    challenge = client.post("/api/v1/admin/speed-challenges", json={
        "name": "JSS3 Math Sprint",
        "description": "Answer as many questions as you can.",
        "classId": school_class["id"],
        "subjectId": subject["id"],
        "durationSeconds": 60,
        "questionCount": 1,
        "status": "ACTIVE",
        "allowMultipleAttempts": True,
        "maxAttempts": 1,
        "leaderboardVisible": False,
        "allowReview": False,
    })
    assert challenge.status_code == 201, challenge.text
    challenge = challenge.json()
    assert challenge["questionPoolSize"] == 1
    assert challenge["durationSeconds"] == 60

    student_client = TestClient(client.app)
    student_login = student_client.post("/api/v1/auth/login", json={
        "loginId": "SPEED-001",
        "password": "Student-Password-123",
    })
    assert student_login.status_code == 200
    listed = student_client.get("/api/v1/student/speed-challenges")
    assert listed.status_code == 200, listed.text
    listed_challenge = listed.json()["challenges"][0]
    assert listed_challenge["attemptsRemaining"] == 1
    assert listed_challenge["leaderboard"] == []

    started = student_client.post(f"/api/v1/student/speed-challenges/{challenge['id']}/start")
    assert started.status_code == 201, started.text
    attempt = started.json()
    active_question = attempt["currentQuestion"]
    assert active_question["id"] == question["id"]
    assert "isCorrect" not in str(active_question)
    assert all("isCorrect" not in option for option in active_question["options"])

    answered = student_client.post(
        f"/api/v1/student/speed-challenge-attempts/{attempt['id']}/answer",
        json={"questionId": question["id"], "optionId": correct_option},
    )
    assert answered.status_code == 200, answered.text
    result = answered.json()["attempt"]
    assert result["completed"] is True
    assert result["score"] == 1
    assert result["correct"] == 1
    assert result["review"] is None

    retry = student_client.post(f"/api/v1/student/speed-challenges/{challenge['id']}/start")
    assert retry.status_code == 409


def test_speed_challenge_rejects_invalid_patch_and_hides_scheduled_challenge(client):
    from fastapi.testclient import TestClient
    from datetime import datetime, timedelta, timezone

    assert client.post("/api/v1/auth/login", json={"loginId": "test-admin", "password": "Strong-Test-Password-123"}).status_code == 200
    school_class = client.post("/api/v1/admin/classes", json={"name": "SS2", "category": "SENIOR"}).json()
    subject = client.post("/api/v1/admin/subjects", json={"name": "Physics"}).json()
    starts_at = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    challenge = client.post("/api/v1/admin/speed-challenges", json={
        "name": "Future Physics Sprint",
        "classId": school_class["id"],
        "subjectId": subject["id"],
        "status": "ACTIVE",
        "startsAt": starts_at,
    })
    assert challenge.status_code == 201, challenge.text
    challenge_id = challenge.json()["id"]

    invalid_patch = client.patch(f"/api/v1/admin/speed-challenges/{challenge_id}", json={"name": None})
    assert invalid_patch.status_code == 400

    student = client.post("/api/v1/admin/students", json={
        "studentCode": "SPEED-002",
        "fullName": "Scheduled Student",
        "classId": school_class["id"],
        "password": "Student-Password-456",
    })
    assert student.status_code == 201
    student_client = TestClient(client.app)
    assert student_client.post("/api/v1/auth/login", json={
        "loginId": "SPEED-002",
        "password": "Student-Password-456",
    }).status_code == 200
    listed = student_client.get("/api/v1/student/speed-challenges")
    assert listed.status_code == 200
    assert listed.json()["challenges"] == []
    unavailable = student_client.get(f"/api/v1/student/speed-challenges/{challenge_id}")
    assert unavailable.status_code == 404

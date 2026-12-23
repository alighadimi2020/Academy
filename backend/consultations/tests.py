from datetime import date, timedelta
from django.contrib.auth import get_user_model
from django.test import TestCase, Client
from consultations.models import ConsultantProfile, ConsultationRequest
from consultations.study_models import StudySession, StudyTimer, StudyReport
from consultations.management.commands.send_daily_study_reports import deliver_pending_daily_reports
from consultations.views import _tehran_today

User = get_user_model()

class StudyTimerAndReportsTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.consultant_user, _ = User.objects.get_or_create(
            phone="09121111111", defaults={"role": "consultant", "full_name": "مشاور اول"}
        )
        self.profile, _ = ConsultantProfile.objects.get_or_create(user=self.consultant_user)
        
        self.other_consultant_user, _ = User.objects.get_or_create(
            phone="09122222222", defaults={"role": "consultant", "full_name": "مشاور دوم"}
        )
        self.other_profile, _ = ConsultantProfile.objects.get_or_create(user=self.other_consultant_user)

        self.student_user, _ = User.objects.get_or_create(
            phone="09351111111", defaults={
                "role": "student", "full_name": "دانش آموز تجربی",
                "grade": "12", "major": "experimental"
            }
        )
        
        # Assign student to consultant
        self.req, _ = ConsultationRequest.objects.get_or_create(
            student=self.student_user,
            defaults={
                "plan": "standard",
                "status": ConsultationRequest.Status.APPROVED,
                "assigned_consultant": self.profile,
            }
        )

    def test_week_preview_matches_student_and_archive(self):
        self.client.force_login(self.consultant_user)
        base = "/api/consultations/study-sessions/"
        today = _tehran_today()
        saturday = today - timedelta(days=(today.weekday() + 2) % 7)
        student = self.student_user.pk
        payload = dict(student_id=student, weekday=6, subject="ریاضی", planned_minutes=120,
                       instructions="تمرین", mode="test", test_count=20, color="rose")
        future = (saturday + timedelta(days=7)).isoformat()
        created = self.client.post(base + "create/", dict(payload, week_start_date=future), content_type="application/json")
        self.assertEqual(created.status_code, 201)
        archive = self.client.get(base + "weeks/", {"student": student}).json()["results"]
        self.assertEqual([(w["week_start"], w["session_count"]) for w in archive[:2]],
                         [(saturday.isoformat(), 0), (future, 1)])
        response = self.client.post(base + "create/", payload, content_type="application/json")
        self.assertEqual(response.json()["week_start_date"], saturday.isoformat())
        preview = self.client.get(base, {"student": student, "week_start": saturday}).json()["results"]
        self.assertEqual(len(preview), 1)
        self.assertEqual({k: preview[0][k] for k in payload}, payload)
        self.client.force_login(self.student_user)
        self.assertEqual(self.client.get(base).json()["results"], preview)

    def test_reassigned_student_is_removed_from_planner(self):
        base = "/api/consultations/study-sessions/"
        self.client.force_login(self.consultant_user)
        student = self.student_user.pk
        payload = dict(student_id=student, weekday=3, subject="زیست")
        session = self.client.post(base + "create/", payload, content_type="application/json").json()["id"]
        self.req.assigned_consultant = self.other_profile
        self.req.save(update_fields=["assigned_consultant"])
        self.assertEqual(self.client.get("/api/consultations/requests/").json()["results"], [])
        self.assertEqual(self.client.get(base).json()["results"], [])
        for path in ("", "weeks/", "export-pdf/"):
            self.assertEqual(self.client.get(base + path, {"student": student}).status_code, 403)
        self.assertEqual(self.client.post(base + "create/", payload, content_type="application/json").status_code, 403)
        for action in ("update", "delete"):
            response = self.client.post(f"{base}{session}/{action}/", {"weekday": 5}, content_type="application/json")
            self.assertIn(response.status_code, (400, 403, 404))
        self.assertEqual(StudySession.objects.get(pk=session).weekday, 3)

    def test_timer_and_report_ranking(self):
        self.client.force_login(self.student_user)
        today = _tehran_today()
        timer = StudyTimer.objects.create(student=self.student_user, study_date=today)
        action = "/api/consultations/study-timers/action/"
        payload = {"timer_id": timer.pk, "action": "edit", "minutes": 90, "test_count": 12}
        self.assertEqual(self.client.post(action, payload, content_type="application/json").json()["test_count"], 12)
        self.assertEqual(self.client.get("/api/consultations/study-timers/today/").json()["results"][0]["test_count"], 12)
        for bad in (-1, 5001, 1.2, True):
            response = self.client.post(action, dict(payload, test_count=bad), content_type="application/json")
            self.assertEqual(response.status_code, 400)
        other = User.objects.create_user(phone="09123456000", role="student")
        StudyTimer.objects.create(student=other, study_date=today, elapsed_seconds=3600, test_count=50)
        StudyTimer.objects.create(student=self.student_user, study_date=today, is_deleted=True, test_count=99)
        StudyTimer.objects.create(student=self.student_user, study_date=today, test_count=2)
        StudyTimer.objects.create(student=self.student_user, study_date=today - timedelta(days=1))
        url = "/api/consultations/ranking/?metric="
        self.assertEqual(self.client.get(url + "hours").json()["my_stats"]["rank"], 1)
        stats = self.client.get(url + "tests").json()["my_stats"]
        self.assertEqual((stats["rank"], stats["score"], stats["total_hours"]), (2, 14, 1.5))
        StudyReport.objects.create(timer=timer, student=self.student_user, study_date=today,
                                   consultant=self.consultant_user, minutes=60, test_count=20)
        StudyReport.objects.create(student=self.student_user, study_date=today - timedelta(days=1),
                                   consultant=self.consultant_user, minutes=60, test_count=10)
        stats = self.client.get(url + "avg_tests").json()["my_stats"]
        self.assertEqual((stats["total_hours"], stats["total_tests"], stats["score"]), (2, 32, 16))

    def test_consultant_replies_with_browser_csrf_cookie(self):
        client = Client(enforce_csrf_checks=True)
        url = f"/api/consultations/requests/{self.req.pk}/messages/"
        for user, status in [(self.student_user, 201), (self.consultant_user, 201), (self.other_consultant_user, 403)]:
            client.force_login(user)
            client.get("/api/auth/csrf/")
            token = client.cookies["csrftoken"].value
            response = client.post(url, {"body": "سلام"}, HTTP_X_CSRFTOKEN=token)
            self.assertEqual(response.status_code, status)
        client.force_login(self.student_user)
        self.assertEqual(client.get(url).json()["results"][-1]["sender_id"], self.consultant_user.pk)

    def test_daily_submission_and_feedback_are_per_timer(self):
        today = _tehran_today()
        base = "/api/consultations/"
        self.client.force_login(self.consultant_user)
        for color in ("blue", "rose"):
            response = self.client.post(base + "study-sessions/create/", {
                "student_id": self.student_user.pk, "weekday": (today.weekday() + 2) % 7,
                "subject": "ریاضی", "mode": "written", "instructions": "تمرین صفحه ۱۲",
                "test_count": 35, "planned_minutes": 90, "color": color,
            }, content_type="application/json")
            self.assertEqual(response.status_code, 201)
        self.client.force_login(self.student_user)
        boxes = self.client.get(base + "study-timers/today/").json()["results"]
        self.assertCountEqual([t["color"] for t in boxes], ["blue", "rose"])
        self.assertTrue(all(t["planned_tests"] == 35 and not t["test_count"] for t in boxes))
        self.assertEqual(boxes[0]["instructions"], "تمرین صفحه ۱۲")
        StudyTimer.objects.filter(student=self.student_user).update(elapsed_seconds=2400)
        entries = [{"id": t["id"], "test_count": i + 12, "notes": f"تمرین {i}"} for i, t in enumerate(boxes)]
        for _ in range(2):
            res = self.client.post(base + "study-reports/submit/", {"entries": entries}, content_type="application/json")
            self.assertEqual(res.status_code, 200)
        stats = self.client.get(base + "ranking/?metric=tests").json()["my_stats"]
        self.assertEqual((stats["score"], stats["total_hours"]), (25, 1.33))
        self.client.force_login(self.consultant_user)
        reports = self.client.get(base + "study-reports/").json()["results"]
        self.assertEqual(len(reports), 2)
        self.assertEqual(sum(r["test_count"] for r in reports), 25)
        reply = {"report_id": reports[0]["id"], "student_id": self.student_user.pk,
                 "study_date": today.isoformat(), "feedback_text": "سؤال سوم را مرور کن"}
        endpoint = base + "study-feedbacks/"
        self.assertEqual(self.client.post(endpoint, dict(reply, study_date="2025-01-01")).status_code, 404)
        self.assertEqual(self.client.post(endpoint, reply).status_code, 200)
        rows = self.client.get(base + "study-reports/").json()["results"]
        self.assertEqual([len(r["feedbacks"]) for r in rows], [1, 0])
        self.client.force_login(self.other_consultant_user)
        self.assertEqual(self.client.post(endpoint, reply).status_code, 403)
        self.client.force_login(self.student_user)
        self.assertEqual(self.client.get(endpoint).json()["results"][0]["report_id"], reply["report_id"])
        StudyTimer.objects.update(study_date=today - timedelta(days=1))
        self.assertEqual(deliver_pending_daily_reports(), 2)
        self.assertEqual(deliver_pending_daily_reports(), 0)
        self.assertEqual(StudyReport.objects.count(), 2)
        self.assertEqual(StudyReport.objects.get(pk=reply["report_id"]).feedbacks.count(), 1)

    def test_submit_rejects_foreign_box_and_preserves_free_work(self):
        self.client.force_login(self.student_user)
        base = "/api/consultations/"
        result = self.client.post(base + "study-timers/create-box/", {
            "subject": "فیزیک", "notes": "تمرین ۴", "test_count": 15, "minutes": 45,
        }, content_type="application/json").json()
        self.assertEqual((result["test_count"], result["notes"]), (15, "تمرین ۴"))
        self.assertEqual(result["elapsed_seconds"], 2700)
        stranger = User.objects.create_user(phone="09123456009", role="student")
        foreign = StudyTimer.objects.create(student=stranger, study_date=_tehran_today())
        entries = [{"id": pk, "test_count": 20, "notes": ""} for pk in (result["id"], foreign.pk)]
        response = self.client.post(base + "study-reports/submit/", {"entries": entries}, content_type="application/json")
        self.assertEqual(response.status_code, 409)
        self.assertFalse(StudyReport.objects.exists())
        self.assertEqual(StudyTimer.objects.get(pk=result["id"]).test_count, 15)

    def test_dossier_recovers_legacy_reports_once(self):
        from django.utils import timezone
        today = _tehran_today()
        common = {"student": self.student_user, "subject": "شیمی", "study_date": today}
        now = timezone.now()
        StudyTimer.objects.create(**common, elapsed_seconds=22, finished_at=now, notes="تمرین اول")
        StudyTimer.objects.create(**common, elapsed_seconds=10, finished_at=now)
        StudyTimer.objects.create(**common, elapsed_seconds=7200)
        StudyTimer.objects.create(**common, elapsed_seconds=99, finished_at=now, is_deleted=True)
        StudyTimer.objects.create(**common, delivered_at=now)
        StudyTimer.objects.create(student=self.student_user, study_date=today - timedelta(days=2),
                                  elapsed_seconds=3600, delivered_at=now, subject="ریاضی")
        url = f"/api/consultations/study-reports/?student={self.student_user.pk}"
        self.client.force_login(self.other_consultant_user)
        self.assertEqual(self.client.get(url).json()["results"], [])
        self.client.force_login(self.consultant_user)
        for _ in range(2):
            rows = self.client.get(url).json()["results"]
            self.assertCountEqual([r["elapsed_seconds"] for r in rows], [10, 22, 3600])
            self.assertEqual(StudyReport.objects.count(), 3)
        self.client.force_login(self.student_user)
        self.assertEqual(self.client.get("/api/consultations/ranking/").json()["my_stats"]["total_hours"], 3.01)

    def test_midnight_retries_when_consultant_is_assigned_later(self):
        self.req.delete()
        t = StudyTimer.objects.create(student=self.student_user, study_date=_tehran_today() - timedelta(days=1),
                                      test_count=12, subject="ریاضی")
        self.assertEqual(deliver_pending_daily_reports(), 0)
        t.refresh_from_db()
        self.assertIsNone(t.delivered_at)
        ConsultationRequest.objects.create(student=self.student_user, status="approved", assigned_consultant=self.profile)
        self.assertEqual(deliver_pending_daily_reports(), 1)
        self.assertEqual(StudyReport.objects.get(timer=t).test_count, 12)

    def test_multi_box_and_30_limit(self):
        self.client.force_login(self.student_user)
        # Create boxes up to 30
        for i in range(30):
            res = self.client.post(
                "/api/consultations/study-timers/create-box/",
                data={"subject": f"درس شماره {i+1}"},
                content_type="application/json"
            )
            self.assertEqual(res.status_code, 201)
        
        # 31st box must fail with 429
        res = self.client.post(
            "/api/consultations/study-timers/create-box/",
            data={"subject": "درس سی و یکم"},
            content_type="application/json"
        )
        self.assertEqual(res.status_code, 429)

    def test_start_auto_pauses_other_timer(self):
        self.client.force_login(self.student_user)
        res1 = self.client.post("/api/consultations/study-timers/create-box/", data={"subject": "فیزیک"}, content_type="application/json")
        t1_id = res1.json()["id"]
        res2 = self.client.post("/api/consultations/study-timers/create-box/", data={"subject": "شیمی"}, content_type="application/json")
        t2_id = res2.json()["id"]

        # Start physics
        act1 = self.client.post("/api/consultations/study-timers/action/", data={"timer_id": t1_id, "action": "start"}, content_type="application/json")
        self.assertEqual(act1.status_code, 200)
        self.assertTrue(act1.json()["running"])

        # Start chemistry -> physics must auto-pause
        act2 = self.client.post("/api/consultations/study-timers/action/", data={"timer_id": t2_id, "action": "start"}, content_type="application/json")
        self.assertEqual(act2.status_code, 200)
        self.assertTrue(act2.json()["running"])

        t1 = StudyTimer.objects.get(pk=t1_id)
        self.assertIsNone(t1.running_since)

    def test_midnight_delivery_to_assigned_consultant(self):
        yesterday = _tehran_today() - timedelta(days=1)
        timer = StudyTimer.objects.create(
            student=self.student_user,
            subject="زیست‌شناسی",
            study_date=yesterday,
            elapsed_seconds=3600,
            notes="فصل ۱ خوانده شد"
        )
        sent = deliver_pending_daily_reports()
        self.assertEqual(sent, 1)

        timer.refresh_from_db()
        self.assertIsNotNone(timer.delivered_at)

        report = StudyReport.objects.filter(timer=timer).first()
        self.assertIsNotNone(report)
        self.assertEqual(report.consultant, self.consultant_user)
        self.assertEqual(report.minutes, 60)
        self.assertEqual(report.notes, "فصل ۱ خوانده شد")

    def test_consultant_data_isolation(self):
        # Create a report for consultant 1
        yesterday = _tehran_today() - timedelta(days=1)
        StudyReport.objects.create(
            student=self.student_user,
            consultant=self.consultant_user,
            study_date=yesterday,
            subject="ریاضی",
            minutes=90
        )
        
        # Consultant 2 must NOT see this report
        self.client.force_login(self.other_consultant_user)
        res = self.client.get("/api/consultations/study-reports/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.json()["results"]), 0)

        # Consultant 1 DOES see the report
        self.client.force_login(self.consultant_user)
        res = self.client.get("/api/consultations/study-reports/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.json()["results"]), 1)
        self.assertEqual(res.json()["results"][0]["student_name"], "دانش آموز تجربی")

    def test_resume_and_edit_before_midnight(self):
        self.client.force_login(self.student_user)
        res = self.client.post("/api/consultations/study-timers/create-box/", data={"subject": "دین و زندگی"}, content_type="application/json")
        t_id = res.json()["id"]

        # Finish timer
        res = self.client.post("/api/consultations/study-timers/action/", data={"timer_id": t_id, "action": "finish", "notes": "درس ۱"}, content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["finished"])

        # Resume before midnight
        res = self.client.post("/api/consultations/study-timers/action/", data={"timer_id": t_id, "action": "start"}, content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()["finished"])
        self.assertTrue(res.json()["running"])

        # Pause
        res = self.client.post("/api/consultations/study-timers/action/", data={"timer_id": t_id, "action": "pause"}, content_type="application/json")
        self.assertEqual(res.status_code, 200)

        # Edit notes only (no quota consumed)
        res = self.client.post("/api/consultations/study-timers/action/", data={"timer_id": t_id, "action": "edit", "notes": "یادداشت جدید"}, content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["manual_edits"], 0)

        # Edit minutes (consumes 1 quota)
        res = self.client.post("/api/consultations/study-timers/action/", data={"timer_id": t_id, "action": "edit", "minutes": 40}, content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["manual_edits"], 1)
        self.assertEqual(res.json()["elapsed_seconds"], 2400)

    def test_delete_study_timer(self):
        self.client.force_login(self.student_user)
        res = self.client.post("/api/consultations/study-timers/create-box/", data={"subject": "شیمی ۱", "topic": "فصل ۱"}, content_type="application/json")
        self.assertEqual(res.status_code, 201)
        t_id = res.json()["id"]

        # Verify today timers contains this box
        today_res = self.client.get("/api/consultations/study-timers/today/")
        self.assertTrue(any(t["id"] == t_id for t in today_res.json()["results"]))

        # Delete the timer box
        del_res = self.client.post("/api/consultations/study-timers/action/", data={"timer_id": t_id, "action": "delete"}, content_type="application/json")
        self.assertEqual(del_res.status_code, 200)
        self.assertTrue(del_res.json()["deleted"])

        # Verify today timers no longer returns the box
        today_res2 = self.client.get("/api/consultations/study-timers/today/")
        self.assertFalse(any(t["id"] == t_id for t in today_res2.json()["results"]))

    def test_delete_study_report(self):
        self.client.force_login(self.student_user)
        report = StudyReport.objects.create(
            student=self.student_user,
            consultant=self.consultant_user,
            study_date=_tehran_today(),
            subject="زیست‌شناسی",
            topic="فصل ۲",
            minutes=75
        )
        res = self.client.post(f"/api/consultations/study-reports/{report.id}/delete/")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["ok"])
        self.assertFalse(StudyReport.objects.filter(pk=report.id).exists())



class ManagerAssignmentFlowTests(TestCase):
    def test_assignment_visibility_planning_chat_and_reassignment(self):
        manager = User.objects.create_user(phone="09120000001", password="pass", role="manager")
        student = User.objects.create_user(phone="09120000002", password="pass", role="student", full_name="دانش آموز")
        consultant = User.objects.create_user(phone="09120000003", password="pass", role="consultant", full_name="مشاور اول")
        other = User.objects.create_user(phone="09120000004", password="pass", role="consultant", full_name="مشاور دوم")
        client = Client(enforce_csrf_checks=True)
        client.force_login(manager)
        token = client.get('/api/auth/csrf/').json()['csrfToken']
        assign_url = f'/api/manager/students/{student.pk}/assign/'
        response = client.post(assign_url, {'consultant_id': consultant.pk}, content_type='application/json', HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200, response.content)
        request_id = response.json()['assignment']['assigned_request_id']
        client.force_login(consultant)
        self.assertEqual(client.get('/api/consultations/requests/').json()['results'][0]['student_id'], student.pk)
        token = client.get('/api/auth/csrf/').json()['csrfToken']
        response = client.post('/api/consultations/study-sessions/create/', {'student_id': student.pk, 'weekday': 0, 'subject': 'ریاضی', 'planned_minutes': 60}, content_type='application/json', HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 201, response.content)
        chat_url = f'/api/consultations/requests/{request_id}/messages/'
        self.assertEqual(client.post(chat_url, {'body': 'سلام'}, content_type='application/json', HTTP_X_CSRFTOKEN=token).status_code, 201)
        client.force_login(student)
        self.assertEqual(client.get('/api/consultations/requests/').json()['results'][0]['assigned_consultant_id'], consultant.pk)
        self.assertEqual(client.get('/api/consultations/study-sessions/').json()['results'][0]['subject'], 'ریاضی')
        self.assertEqual(client.get(chat_url).json()['results'][0]['body'], 'سلام')
        client.force_login(manager)
        token = client.get('/api/auth/csrf/').json()['csrfToken']
        self.assertEqual(client.post(assign_url, {'consultant_id': other.pk}, content_type='application/json', HTTP_X_CSRFTOKEN=token).status_code, 200)
        client.force_login(consultant)
        self.assertEqual(client.get('/api/consultations/requests/').json()['results'], [])
        self.assertEqual(client.get(chat_url).status_code, 403)
        client.force_login(other)
        self.assertEqual(client.get('/api/consultations/requests/').json()['results'][0]['student_id'], student.pk)


class WeeklyPlanPdfExportTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.consultant = User.objects.create_user(
            phone="09123330001", password="pass", role="consultant", full_name="مشاور رادمهر"
        )
        self.consultant_profile, _ = ConsultantProfile.objects.get_or_create(user=self.consultant)
        self.other_consultant = User.objects.create_user(
            phone="09123330002", password="pass", role="consultant", full_name="مشاور دیگر"
        )
        ConsultantProfile.objects.get_or_create(user=self.other_consultant)
        self.student = User.objects.create_user(
            phone="09353330001",
            password="pass",
            role="student",
            full_name="سارا محمدی",
            grade="12",
            major="experimental",
        )
        self.other_student = User.objects.create_user(
            phone="09353330002",
            password="pass",
            role="student",
            full_name="علی حسینی",
        )
        ConsultationRequest.objects.create(
            student=self.student,
            plan="vip",
            status=ConsultationRequest.Status.APPROVED,
            assigned_consultant=self.consultant_profile,
        )

        today = _tehran_today()
        self.this_sat = today - timedelta(days=(today.weekday() + 2) % 7)
        self.next_sat = self.this_sat + timedelta(days=7)

        colors_list = ("mint", "blue", "peach", "lavender", "rose", "yellow")
        for idx, color in enumerate(colors_list):
            StudySession.objects.create(
                student=self.student,
                consultant=self.consultant,
                weekday=idx,
                planned_minutes=90 + idx * 15,
                subject=f"زیست‌شناسی {idx + 1} · فصل مولکولی",
                mode="test" if idx % 2 == 0 else "written",
                test_count=30 + idx * 5,
                instructions="مرور درس‌نامه و حل تمرین‌های ۳ تا ۸ صفحه ۴۲ کتاب درسی همراه با تست‌های نشان‌دار.",
                color=color,
                week_start_date=self.this_sat,
            )

        # Next week session to test week_start filtering
        StudySession.objects.create(
            student=self.student,
            consultant=self.consultant,
            weekday=6,
            planned_minutes=150,
            subject="فیزیک دوازدهم · نوسان و موج",
            mode="study",
            test_count=20,
            instructions="فصل سوم بخش موج‌های مکانیکی",
            color="blue",
            week_start_date=self.next_sat,
        )

    def test_student_and_consultant_can_export_weekly_pdf_and_rbac_enforced(self):
        url = "/api/consultations/study-sessions/export-pdf/"

        # Unauthenticated rejected
        self.assertEqual(self.client.get(url).status_code, 401)

        # Student exports own current week PDF
        self.client.force_login(self.student)
        res_stu = self.client.get(url)
        self.assertEqual(res_stu.status_code, 200)
        self.assertEqual(res_stu["Content-Type"], "application/pdf")
        self.assertIn("attachment;", res_stu["Content-Disposition"])
        self.assertTrue(res_stu.content.startswith(b"%PDF-"))
        self.assertGreater(len(res_stu.content), 5000)

        # Student cannot request another student's PDF
        res_idor_stu = self.client.get(f"{url}?student={self.other_student.id}")
        self.assertEqual(res_idor_stu.status_code, 403)

        # Assigned consultant exports student's PDF for current & next week
        self.client.force_login(self.consultant)
        res_con = self.client.get(f"{url}?student={self.student.id}&week_start={self.this_sat.isoformat()}")
        self.assertEqual(res_con.status_code, 200)
        self.assertEqual(res_con["Content-Type"], "application/pdf")
        self.assertTrue(res_con.content.startswith(b"%PDF-"))

        res_con_next = self.client.get(f"{url}?student={self.student.id}&week_start={self.next_sat.isoformat()}")
        self.assertEqual(res_con_next.status_code, 200)
        self.assertTrue(res_con_next.content.startswith(b"%PDF-"))

        # Unrelated consultant is blocked
        self.client.force_login(self.other_consultant)
        self.assertEqual(self.client.get(f"{url}?student={self.student.id}").status_code, 403)

    def test_dense_week_overflow_generates_multipage_pdf(self):
        for i in range(10):
            StudySession.objects.create(
                student=self.student,
                consultant=self.consultant,
                weekday=0,
                planned_minutes=60,
                subject=f"آزمون و تمرین شیمی {i + 1}",
                mode="test",
                test_count=25,
                instructions="خط اول توضیح تکلیف دانش‌آموز\nخط دوم مرور نکات مهم فصل",
                color="lavender",
                week_start_date=self.this_sat,
            )
        self.client.force_login(self.student)
        res = self.client.get("/api/consultations/study-sessions/export-pdf/")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.content.startswith(b"%PDF-"))
        self.assertGreater(res.content.count(b"/Type /Page\n") + res.content.count(b"/Type /Page "), 1)


class TelegramConsultantBotTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        from .study_models import StudyReport, StudyReportFeedback, StudySession
        from .telegram_service import _saturday_of, _tehran_today

        cache.clear()
        self.today = _tehran_today()
        self.this_sat = _saturday_of(self.today)

        self.consultant = User.objects.create_user(
            phone="09120001010", password="ConsPass!2026", full_name="دکتر مریم احمدی", role="consultant"
        )
        self.other_consultant = User.objects.create_user(
            phone="09120001011", password="OtherPass!2026", full_name="دکتر حسین کریمی", role="consultant"
        )
        self.student = User.objects.create_user(
            phone="09120002020", password="StuPass!2026", full_name="سارا مرادی", role="student", grade="12", major="experimental"
        )
        self.other_student = User.objects.create_user(
            phone="09120002021", password="StuPass!2026", full_name="نیما جلالی", role="student", grade="11", major="math"
        )
        self.cons_profile, _ = ConsultantProfile.objects.get_or_create(user=self.consultant)
        self.other_profile, _ = ConsultantProfile.objects.get_or_create(user=self.other_consultant)

        ConsultationRequest.objects.create(
            student=self.student,
            plan="vip",
            status=ConsultationRequest.Status.APPROVED,
            assigned_consultant=self.cons_profile,
        )
        ConsultationRequest.objects.create(
            student=self.other_student,
            plan="vip",
            status=ConsultationRequest.Status.APPROVED,
            assigned_consultant=self.other_profile,
        )
        StudySession.objects.create(
            student=self.student,
            consultant=self.consultant,
            weekday=0,
            subject="زیست‌شناسی - فصل ۳",
            mode="test",
            test_count=40,
            planned_minutes=120,
            instructions="مرور نکات و تست‌های نشان‌دار",
            color="mint",
            week_start_date=self.this_sat,
        )
        StudyReport.objects.create(
            student=self.student,
            consultant=self.consultant,
            study_date=self.today,
            subject="شیمی دوازدهم",
            topic="اسید و باز",
            minutes=95,
            test_count=35,
            notes="تسلط خوب روی محاسبات pH",
        )
        StudyReportFeedback.objects.create(
            student=self.student,
            consultant=self.consultant,
            study_date=self.today,
            feedback_text="عالی پیش رفتی، فردا تست‌های ترکیبی اضافه کن.",
            source="panel",
        )

    def _msg_update(self, chat_id, text, msg_id=1, **extra):
        msg = {"message_id": msg_id, "chat": {"id": chat_id}, "from": {"id": chat_id}, "text": text}
        msg.update(extra)
        return {"message": msg}

    def _cb_update(self, chat_id, data, msg_id=10, cq_id="cq1"):
        return {
            "callback_query": {
                "id": cq_id,
                "from": {"id": chat_id},
                "data": data,
                "message": {"message_id": msg_id, "chat": {"id": chat_id}},
            }
        }

    def test_unauthenticated_blocked_and_prompted(self):
        from unittest.mock import patch
        from .telegram_service import process_telegram_update

        with patch("consultations.telegram_service.call_telegram_api", return_value={"ok": True, "result": {"message_id": 1}}):
            res = process_telegram_update(self._cb_update(555001, f"plan_pdf:{self.student.id}:{self.this_sat.isoformat()}"))
            self.assertEqual(res["status"], "unauthorized_callback")

            res2 = process_telegram_update(self._msg_update(555001, "/start"))
            self.assertEqual(res2["status"], "welcome_only")

    def test_login_with_persian_phone_deletes_password_and_links_chat(self):
        from unittest.mock import patch
        from .telegram_service import process_telegram_update

        sent_calls = []

        def fake_api(method, payload=None, timeout=25):
            sent_calls.append((method, payload))
            return {"ok": True, "result": {"message_id": 100 + len(sent_calls)}}

        with patch("consultations.telegram_service.call_telegram_api", side_effect=fake_api):
            self.assertEqual(process_telegram_update(self._cb_update(777001, "start_login"))["status"], "await_username")
            # Persian digits +98 normalized
            self.assertEqual(process_telegram_update(self._msg_update(777001, "۰۹۱۲۰۰۰۱۰۱۰", msg_id=2))["status"], "await_password")
            res = process_telegram_update(self._msg_update(777001, "ConsPass!2026", msg_id=3))
            self.assertEqual(res["status"], "login_success")

        self.cons_profile.refresh_from_db()
        self.assertEqual(self.cons_profile.telegram_chat_id, 777001)
        # Ensure password message (msg_id=3) was immediately deleted
        self.assertTrue(any(m == "deleteMessage" and p.get("message_id") == 3 for m, p in sent_calls))

    def test_login_lockout_and_student_role_rejected(self):
        from unittest.mock import patch
        from .telegram_service import BOT_LOGIN_MAX_FAILS, process_telegram_update

        with patch("consultations.telegram_service.call_telegram_api", return_value={"ok": True, "result": {"message_id": 1}}):
            # Student cannot log in to consultant bot
            process_telegram_update(self._msg_update(777002, "/login"))
            process_telegram_update(self._msg_update(777002, self.student.phone))
            self.assertEqual(process_telegram_update(self._msg_update(777002, "StuPass!2026", msg_id=9))["status"], "login_failed")

            # Brute-force lockout after MAX_FAILS
            for i in range(BOT_LOGIN_MAX_FAILS - 1):
                process_telegram_update(self._msg_update(777002, "/login"))
                process_telegram_update(self._msg_update(777002, self.consultant.phone))
                process_telegram_update(self._msg_update(777002, f"wrong{i}", msg_id=20 + i))

            res_locked = process_telegram_update(self._msg_update(777002, "/login"))
            self.assertEqual(res_locked["status"], "login_locked")

    def test_consultant_receives_report_pdf_and_schedule_pdf_and_idor_blocked(self):
        from unittest.mock import patch
        from .study_models import StudyReportFeedback, TelegramReportLog
        from .telegram_service import process_telegram_update

        self.cons_profile.telegram_chat_id = 888001
        self.cons_profile.save(update_fields=("telegram_chat_id",))

        uploaded_docs = []
        msg_counter = {"n": 500}

        def fake_api(method, payload=None, timeout=25):
            msg_counter["n"] += 1
            return {"ok": True, "result": {"message_id": msg_counter["n"]}}

        def fake_multipart(method, fields, files, timeout=40):
            uploaded_docs.append((method, fields, files))
            msg_counter["n"] += 1
            return {"ok": True, "result": {"message_id": msg_counter["n"]}}

        with patch("consultations.telegram_service.call_telegram_api", side_effect=fake_api), patch(
            "consultations.telegram_service.call_telegram_multipart", side_effect=fake_multipart
        ):
            # Cross-consultant IDOR blocked
            self.assertEqual(
                process_telegram_update(self._cb_update(888001, f"stu:{self.other_student.id}"))["status"],
                "forbidden_student",
            )
            self.assertEqual(
                process_telegram_update(self._cb_update(888001, f"rep_last:{self.other_student.id}"))["status"],
                "forbidden_student",
            )
            self.assertEqual(
                process_telegram_update(self._cb_update(888001, f"plan_pdf:{self.other_student.id}:{self.this_sat.isoformat()}"))["status"],
                "forbidden_student",
            )

            # Authorized consultant requests last day study report + PDF
            res_rep = process_telegram_update(self._cb_update(888001, f"rep_last:{self.student.id}"))
            self.assertEqual(res_rep["status"], "report_last_sent")
            self.assertEqual(len(uploaded_docs), 1)
            rep_fname, rep_bytes, rep_ctype = uploaded_docs[0][2]["document"]
            self.assertEqual(rep_ctype, "application/pdf")
            self.assertTrue(rep_bytes.startswith(b"%PDF-"))
            self.assertIn("study-report-", rep_fname)

            # Authorized consultant requests weekly plan PDF -> asks exam first if unset
            res_ask = process_telegram_update(self._cb_update(888001, f"plan_pdf:{self.student.id}:{self.this_sat.isoformat()}"))
            self.assertEqual(res_ask["status"], "exam_asked")

            # Selecting exam saves target_exam and immediately sends multi-page PDF
            res_plan = process_telegram_update(self._cb_update(888001, f"set_exam:{self.student.id}:{self.this_sat.isoformat()}:kanoon"))
            self.assertEqual(res_plan["status"], "plan_pdf_sent")
            self.student.refresh_from_db()
            self.assertEqual(self.student.target_exam, "kanoon")
            self.assertEqual(len(uploaded_docs), 2)
            plan_fname, plan_bytes, _ = uploaded_docs[1][2]["document"]
            self.assertTrue(plan_bytes.startswith(b"%PDF-"))
            self.assertIn("weekly-plan-", plan_fname)

            # Unauthorized chat cannot reply feedback to consultant's report
            log_entry = TelegramReportLog.objects.filter(consultant=self.consultant, student=self.student).first()
            self.assertIsNotNone(log_entry)
            res_spoof = process_telegram_update(
                self._msg_update(999999, "فیدبک جعلی", msg_id=900, reply_to_message={"message_id": log_entry.telegram_message_id})
            )
            self.assertEqual(res_spoof["status"], "feedback_unauthorized")

            # Authorized consultant reply records feedback
            res_fb = process_telegram_update(
                self._msg_update(888001, "آفرین ادامه بده", msg_id=901, reply_to_message={"message_id": log_entry.telegram_message_id})
            )
            self.assertEqual(res_fb["status"], "feedback_saved")
            self.assertTrue(StudyReportFeedback.objects.filter(telegram_message_id=901, student=self.student).exists())

            # Spoofed contact rejected
            res_contact = process_telegram_update(
                self._msg_update(999888, "", msg_id=902, contact={"phone_number": self.consultant.phone, "user_id": 12345})
            )
            self.assertEqual(res_contact["status"], "contact_spoof_rejected")

            # Logout disconnects
            self.assertEqual(process_telegram_update(self._cb_update(888001, "logout_do"))["status"], "logged_out")
            self.cons_profile.refresh_from_db()
            self.assertIsNone(self.cons_profile.telegram_chat_id)

    def test_webhook_secret_timing_safe_and_multipage_report_pdf(self):
        from django.test import override_settings
        from .pdf_export import generate_study_report_pdf
        from .study_models import StudyReport

        with override_settings(TELEGRAM_WEBHOOK_SECRET="top-secret-123"):
            r_bad = self.client.post(
                "/api/consultations/telegram/webhook/",
                data="{}",
                content_type="application/json",
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="wrong",
            )
            self.assertEqual(r_bad.status_code, 403)
            r_ok = self.client.post(
                "/api/consultations/telegram/webhook/",
                data="{}",
                content_type="application/json",
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="top-secret-123",
            )
            self.assertEqual(r_ok.status_code, 200)

        # Generate multi-page study report PDF
        many_reports = []
        for i in range(18):
            many_reports.append(
                StudyReport.objects.create(
                    student=self.student,
                    consultant=self.consultant,
                    study_date=self.today - timedelta(days=i % 5),
                    subject=f"فیزیک و ریاضی مبحث {i + 1}",
                    topic="حرکت‌شناسی و دینامیک",
                    minutes=75,
                    test_count=25,
                    notes="توضیح خط اول درباره مطالعه\nخط دوم جمع‌بندی نکات مهم",
                    manual_edits=1 if i % 4 == 0 else 0,
                )
            )
        pdf_bytes = generate_study_report_pdf(
            student=self.student,
            consultant_name=self.consultant.full_name,
            reports=many_reports,
            period_label="۳۰ روز اخیر",
        )
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertGreater(pdf_bytes.count(b"/Type /Page\n") + pdf_bytes.count(b"/Type /Page "), 1)


class WeeklyPlanAnalyticsAndExamTests(TestCase):
    def setUp(self):
        from .telegram_service import _saturday_of, _tehran_today
        self.today = _tehran_today()
        self.this_sat = _saturday_of(self.today)
        self.consultant = User.objects.create_user(
            phone="09123331010", password="ConsPass!2026", full_name="دکتر امیر صادقی", role="consultant"
        )
        self.student = User.objects.create_user(
            phone="09123332020", password="StuPass!2026", full_name="زهرا نادری", role="student", grade="12", major="experimental"
        )
        self.other_student = User.objects.create_user(
            phone="09123332021", password="StuPass!2026", full_name="علی اکبری", role="student", grade="11", major="math"
        )
        self.profile, _ = ConsultantProfile.objects.get_or_create(user=self.consultant)
        ConsultationRequest.objects.create(
            student=self.student,
            plan="vip",
            status=ConsultationRequest.Status.APPROVED,
            assigned_consultant=self.profile,
        )

    def test_video_mode_and_written_count_api_and_analytics(self):
        import json
        from .study_models import StudySession
        from .pdf_export import compute_weekly_analytics
        from .exam_plans import lookup_konkoor_timing

        self.client.force_login(self.consultant)
        res_create = self.client.post(
            "/api/consultations/study-sessions/create/",
            data=json.dumps({
                "student_id": self.student.id,
                "weekday": 0,
                "planned_minutes": 90,
                "subject": "زیست‌شناسی دوازدهم - فصل ۳",
                "mode": "video",
                "test_count": 0,
                "written_count": 0,
                "color": "lavender",
                "week_start_date": self.this_sat.isoformat(),
            }),
            content_type="application/json",
        )
        self.assertEqual(res_create.status_code, 201)

        res_create2 = self.client.post(
            "/api/consultations/study-sessions/create/",
            data=json.dumps({
                "student_id": self.student.id,
                "weekday": 1,
                "planned_minutes": 60,
                "subject": "فیزیک دوازدهم - حرکت‌شناسی",
                "mode": "test",
                "test_count": 30,
                "written_count": 10,
                "color": "blue",
                "week_start_date": self.this_sat.isoformat(),
            }),
            content_type="application/json",
        )
        self.assertEqual(res_create2.status_code, 201)

        res_list = self.client.get(f"/api/consultations/study-sessions/?student={self.student.id}&week_start={self.this_sat.isoformat()}")
        self.assertEqual(res_list.status_code, 200)
        items = res_list.json()["results"]
        self.assertEqual(len(items), 2)
        self.assertTrue(any(i["mode"] == "video" for i in items))
        self.assertTrue(any(i["written_count"] == 10 for i in items))

        sessions = list(StudySession.objects.filter(student=self.student))
        stats = compute_weekly_analytics(sessions, self.student)
        self.assertEqual(stats["total_minutes"], 150)
        self.assertEqual(stats["video_minutes"], 90)
        self.assertAlmostEqual(stats["video_pct"], 60.0, places=1)
        self.assertEqual(stats["non_video_minutes"], 60)
        self.assertEqual(stats["total_tests"], 30)
        self.assertEqual(stats["total_written"], 10)
        # 60 mins / (30 + 10 = 40 questions) = 90 seconds per question
        self.assertAlmostEqual(stats["avg_sec_per_q"], 90.0, places=1)

        bio_k = lookup_konkoor_timing("زیست‌شناسی دوازدهم", "experimental")
        phys_k = lookup_konkoor_timing("فیزیک دوازدهم", "experimental")
        math_k = lookup_konkoor_timing("حسابان", "math")
        self.assertIsNotNone(bio_k)
        self.assertEqual(bio_k["seconds_per_q"], 60)
        self.assertEqual(phys_k["seconds_per_q"], 80)
        self.assertEqual(math_k["seconds_per_q"], 105)

    def test_exam_plan_preview_rbac_and_pdf_export_saves_exam(self):
        from .study_models import StudySession

        StudySession.objects.create(
            student=self.student,
            consultant=self.consultant,
            weekday=0,
            planned_minutes=120,
            subject="شیمی دوازدهم - اسید و باز",
            mode="test",
            test_count=40,
            written_count=5,
            color="mint",
            week_start_date=self.this_sat,
        )
        StudySession.objects.create(
            student=self.student,
            consultant=self.consultant,
            weekday=2,
            planned_minutes=90,
            subject="ریاضی دوازدهم - فیلم آموزشی",
            mode="video",
            color="peach",
            week_start_date=self.this_sat,
        )

        # Unauthenticated blocked
        self.assertEqual(self.client.get(f"/api/consultations/exam-plan/?student={self.student.id}").status_code, 401)

        # Assigned consultant allowed
        self.client.force_login(self.consultant)
        r_prev = self.client.get(f"/api/consultations/exam-plan/?student={self.student.id}&exam=maze&week_start={self.this_sat.isoformat()}")
        self.assertEqual(r_prev.status_code, 200)
        plan = r_prev.json()["plan"]
        self.assertEqual(plan["exam_code"], "maze")
        self.assertIn("biomaze.ir", plan["source_short"])

        # Unassigned student blocked
        r_idor = self.client.get(f"/api/consultations/exam-plan/?student={self.other_student.id}")
        self.assertEqual(r_idor.status_code, 403)

        # Export PDF saves target_exam and returns >= 2 pages
        r_pdf = self.client.get(
            f"/api/consultations/study-sessions/export-pdf/?student={self.student.id}&week_start={self.this_sat.isoformat()}&exam=kanoon&exam_note=فصل+اول+و+دوم"
        )
        self.assertEqual(r_pdf.status_code, 200)
        self.assertEqual(r_pdf["Content-Type"], "application/pdf")
        self.assertTrue(r_pdf.content.startswith(b"%PDF-"))
        page_count = r_pdf.content.count(b"/Type /Page\n") + r_pdf.content.count(b"/Type /Page ")
        self.assertGreaterEqual(page_count, 2)
        self.student.refresh_from_db()
        self.assertEqual(self.student.target_exam, "kanoon")

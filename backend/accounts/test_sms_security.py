from datetime import datetime, timedelta
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connections
from django.test import Client, RequestFactory, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from accounts.audit import record_event
from accounts.models import AuditEvent, LoginAttemptLog, PasswordResetOTP, SignupOTP, SignupSMSLog
from accounts.sms import (
    SMSDeliveryError,
    get_client_ip,
    normalize_iranian_mobile,
    send_melipayamak_otp,
)

User = get_user_model()


class FakeHTTPResponse:
    def __init__(self, payload_bytes):
        self._payload = payload_bytes

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _shared_settings(**overrides):
    base = {
        "MELIPAYAMAK_SHARED_TOKEN": "test-melipayamak-token",
        "MELIPAYAMAK_OTP_BODY_ID": 607324,
        "SIGNUP_OTP_COOLDOWN_SECONDS": 120,
        "SIGNUP_OTP_EXPIRY_SECONDS": 300,
        "SIGNUP_OTP_MAX_IP_PER_DAY": 20,
        "SIGNUP_OTP_MAX_PHONE_PER_DAY": 10,
        "SIGNUP_OTP_MAX_VERIFY_ATTEMPTS": 10,
        "SIGNUP_OTP_GLOBAL_PER_10MIN": 15,
        "SIGNUP_OTP_GLOBAL_PER_HOUR": 40,
        "SIGNUP_OTP_GLOBAL_PER_DAY": 120,
        "SIGNUP_OTP_MIN_FORM_SECONDS": 0,
        "LOGIN_MAX_ATTEMPTS": 8,
        "LOGIN_ATTEMPT_WINDOW_SECONDS": 120,
        "LOGIN_LOCKOUT_SECONDS": 600,
    }
    base.update(overrides)
    return base


@override_settings(**_shared_settings())
class MelipayamakOTPSecurityTests(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR="198.51.100.10")

    def _get_guard(self, client=None, extra_headers=None):
        c = client or self.client
        res = c.get("/api/auth/register/guard/", **(extra_headers or {}))
        self.assertEqual(res.status_code, 200)
        return res.json()["guard"]

    def _post_json(self, url, payload, client=None, extra_headers=None):
        c = client or self.client
        return c.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
            **(extra_headers or {}),
        )

    def _post_register_start(self, client=None, phone="09123456789", guard=None, extra_headers=None, **overrides):
        c = client or self.client
        if guard is None:
            guard = self._get_guard(client=c, extra_headers=extra_headers)
        payload = {
            "full_name": "سارا احمدی",
            "phone": phone,
            "password": "Strong@Password2026",
            "password_confirm": "Strong@Password2026",
            "signup_guard": guard,
            "website": "",
        }
        payload.update(overrides)
        return self._post_json("/api/auth/register/", payload, client=c, extra_headers=extra_headers)

    def test_melipayamak_client_sends_expected_shared_payload_and_parses_recid(self):
        with patch("accounts.sms.urllib.request.urlopen") as mock_open:
            mock_open.return_value = FakeHTTPResponse(
                json.dumps({"recId": 3741437414, "status": "ارسال موفق"}).encode("utf-8")
            )
            rec_id = send_melipayamak_otp("09123456789", "482910")

        self.assertEqual(rec_id, "3741437414")
        req = mock_open.call_args[0][0]
        self.assertEqual(req.full_url, "https://console.melipayamak.com/api/send/shared/test-melipayamak-token")
        self.assertEqual(req.get_method(), "POST")
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body, {"bodyId": 607324, "to": "09123456789", "args": ["482910"]})
        self.assertIsNotNone(mock_open.call_args.kwargs.get("context"))

        with patch("accounts.sms.urllib.request.urlopen") as mock_fail:
            mock_fail.return_value = FakeHTTPResponse(
                json.dumps({"recId": 0, "status": "خطای احراز هویت"}).encode("utf-8")
            )
            with self.assertRaises(SMSDeliveryError):
                send_melipayamak_otp("09123456789", "482910")

    def test_phone_normalization_and_invalid_formats(self):
        self.assertEqual(normalize_iranian_mobile("۰۹۱۲-۳۴۵ ۶۷۸۹"), "09123456789")
        self.assertEqual(normalize_iranian_mobile("+989123456789"), "09123456789")
        self.assertEqual(normalize_iranian_mobile("00989123456789"), "09123456789")
        self.assertEqual(normalize_iranian_mobile("9123456789"), "09123456789")
        for bad in ("1234", "02188888888", "0912", "0912+3456789"):
            with self.assertRaises(ValueError):
                normalize_iranian_mobile(bad)

    def test_get_client_ip_ignores_spoofed_cdn_headers_and_resists_xff_spoofing(self):
        rf = RequestFactory()
        req_spoofed_cdn = rf.get(
            "/",
            REMOTE_ADDR="127.0.0.1",
            HTTP_AR_REAL_IP="1.2.3.4",
            HTTP_CF_CONNECTING_IP="5.6.7.8",
            HTTP_TRUE_CLIENT_IP="9.9.9.9",
            HTTP_X_REAL_IP="84.17.42.173",
            HTTP_X_FORWARDED_FOR="4.4.4.4, 66.93.9.234, 84.17.42.173",
        )
        self.assertEqual(get_client_ip(req_spoofed_cdn), "66.93.9.234")

        req_direct = rf.get("/", REMOTE_ADDR="127.0.0.1", HTTP_X_REAL_IP="198.51.100.77")
        self.assertEqual(get_client_ip(req_direct), "198.51.100.77")

    def test_spoofed_cdn_headers_cannot_bypass_rate_limit(self):
        with patch("accounts.sms.urllib.request.urlopen") as mock_open:
            mock_open.return_value = FakeHTTPResponse(b'{"recId": 7001, "status": ""}')
            for idx in range(5):
                c = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR="127.0.0.1")
                headers = {
                    "HTTP_AR_REAL_IP": f"203.0.113.{10 + idx}",
                    "HTTP_CF_CONNECTING_IP": f"198.51.100.{50 + idx}",
                    "HTTP_TRUE_CLIENT_IP": f"192.0.2.{10 + idx}",
                    "HTTP_X_REAL_IP": "84.17.42.173",
                    "HTTP_X_FORWARDED_FOR": f"192.0.2.{80 + idx}, 66.93.9.234, 84.17.42.173",
                }
                res = self._post_register_start(client=c, phone=f"0912777000{idx}", extra_headers=headers)
                if idx == 0:
                    self.assertEqual(res.status_code, 200)
                else:
                    self.assertEqual(res.status_code, 429)
            self.assertEqual(mock_open.call_count, 1)

    @override_settings(SIGNUP_OTP_MIN_FORM_SECONDS=2)
    def test_bot_honeypot_instant_submit_and_guard_replay_blocked(self):
        with patch("accounts.sms.urllib.request.urlopen") as mock_open:
            mock_open.return_value = FakeHTTPResponse(b'{"recId": 8001, "status": ""}')

            # 1) Honeypot filled -> 400, 0 SMS
            r_hp = self._post_register_start(phone="09126660000", website="https://spam.example")
            self.assertEqual(r_hp.status_code, 400)

            # 2) Missing signup_guard -> 400, 0 SMS
            r_missing = self._post_register_start(phone="09126660001", guard="")
            self.assertEqual(r_missing.status_code, 400)

            # 3) Forged signup_guard -> 400, 0 SMS
            r_forged = self._post_register_start(phone="09126660002", guard="1700000000:abc:invalid")
            self.assertEqual(r_forged.status_code, 400)

            # 4) Instant bot submit (< 2s) -> 400, 0 SMS
            r_fast = self._post_register_start(phone="09126660003")
            self.assertEqual(r_fast.status_code, 400)
            self.assertIn("سریع", r_fast.json()["detail"])
            mock_open.assert_not_called()

            # 5) Backdated guard (> 2s) succeeds once; replaying same guard in another session is rejected
            t0 = timezone.now() - timedelta(seconds=5)
            with patch("accounts.views.timezone.now", return_value=t0), patch("accounts.sms.timezone.now", return_value=t0):
                guard = self._get_guard()
            r_ok = self._post_register_start(phone="09126660004", guard=guard)
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(mock_open.call_count, 1)

            c2 = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR="198.51.100.11")
            r_replay = self._post_register_start(client=c2, phone="09126660005", guard=guard)
            self.assertEqual(r_replay.status_code, 400)
            self.assertEqual(mock_open.call_count, 1)

    def test_global_circuit_breaker_stops_distributed_botnet(self):
        with patch("accounts.sms.urllib.request.urlopen") as mock_open:
            mock_open.return_value = FakeHTTPResponse(b'{"recId": 9001, "status": ""}')
            for idx in range(18):
                c = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR=f"203.0.113.{idx + 1}")
                res = self._post_register_start(client=c, phone=f"091255500{idx:02d}")
                if idx < 15:
                    self.assertEqual(res.status_code, 200)
                else:
                    self.assertEqual(res.status_code, 429)
                    self.assertIn("ترافیک ثبت‌نام در حال حاضر بالاست", res.json()["detail"])
            self.assertEqual(mock_open.call_count, 15)

    @override_settings(SIGNUP_OTP_GLOBAL_PER_10MIN=50, SIGNUP_OTP_GLOBAL_PER_HOUR=50)
    def test_distributed_attack_against_single_victim_phone_blocked_and_resets_tehran_midnight(self):
        victim = "09125556677"
        tehran = ZoneInfo("Asia/Tehran")
        day1 = datetime(2026, 11, 28, 14, 0, 0, tzinfo=tehran)
        day2 = datetime(2026, 11, 29, 0, 1, 0, tzinfo=tehran)
        fake_now = [day1]

        with patch("django.utils.timezone.now", side_effect=lambda: fake_now[0]), patch(
            "accounts.views.timezone.now", side_effect=lambda: fake_now[0]
        ), patch("accounts.sms.urllib.request.urlopen") as mock_open:
            mock_open.return_value = FakeHTTPResponse(b'{"recId": 9501, "status": ""}')

            c1 = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR="198.51.100.21")
            self.assertEqual(self._post_register_start(client=c1, phone=victim).status_code, 200)

            # Different IP within 2 minutes -> blocked 429
            c2 = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR="198.51.100.22")
            self.assertEqual(self._post_register_start(client=c2, phone=victim).status_code, 429)
            self.assertEqual(mock_open.call_count, 1)

            # 9 more spaced across distinct IPs same calendar day -> total 10
            for idx in range(9):
                fake_now[0] = fake_now[0] + timedelta(seconds=130)
                cn = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR=f"198.51.100.{30 + idx}")
                self.assertEqual(self._post_register_start(client=cn, phone=victim).status_code, 200)

            # 11th request hits daily phone cap (10/day)
            fake_now[0] = fake_now[0] + timedelta(seconds=130)
            c11 = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR="198.51.100.99")
            r_cap = self._post_register_start(client=c11, phone=victim)
            self.assertEqual(r_cap.status_code, 429)
            self.assertIn("سقف ۱۰ درخواست کد تایید امروز برای این شماره موبایل پر شده است", r_cap.json()["detail"])
            self.assertEqual(mock_open.call_count, 10)

            # Resets next Tehran day at 00:01
            fake_now[0] = day2
            c_next = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR="198.51.100.100")
            self.assertEqual(self._post_register_start(client=c_next, phone=victim).status_code, 200)
            self.assertEqual(mock_open.call_count, 11)

    @override_settings(SIGNUP_OTP_GLOBAL_PER_10MIN=50, SIGNUP_OTP_GLOBAL_PER_HOUR=50, SIGNUP_OTP_MAX_IP_PER_DAY=3)
    def test_single_ip_spraying_different_phones_hits_daily_ip_cap(self):
        fake_now = [timezone.now()]
        with patch("django.utils.timezone.now", side_effect=lambda: fake_now[0]), patch(
            "accounts.views.timezone.now", side_effect=lambda: fake_now[0]
        ), patch("accounts.sms.urllib.request.urlopen") as mock_open:
            mock_open.return_value = FakeHTTPResponse(b'{"recId": 9601, "status": ""}')
            for idx in range(4):
                res = self._post_register_start(phone=f"0912888000{idx}")
                if idx < 3:
                    self.assertEqual(res.status_code, 200)
                    fake_now[0] = fake_now[0] + timedelta(seconds=130)
                else:
                    self.assertEqual(res.status_code, 429)
                    self.assertIn("آی‌پی شما پر شده است", res.json()["detail"])
            self.assertEqual(mock_open.call_count, 3)

    def test_signup_otp_happy_path_resend_lock_and_no_account_takeover(self):
        # Create an existing student to verify old account-takeover bypass is completely gone
        existing = User.objects.create_user(
            phone="09129991122",
            password="ExistingStrongPassword!1",
            full_name="کاربر موجود",
            role="student",
        )
        takeover_res = self._post_json(
            "/api/auth/register/verify/",
            {"phone": existing.phone, "code": "123456"},
        )
        self.assertEqual(takeover_res.status_code, 404)
        self.assertNotIn("_auth_user_id", self.client.session)

        # Registering with an existing phone -> 409 and 0 SMS
        with patch("accounts.sms.urllib.request.urlopen") as mock_open:
            r_dup = self._post_register_start(phone=existing.phone)
            self.assertEqual(r_dup.status_code, 409)
            mock_open.assert_not_called()

        # Full OTP happy path
        with patch("accounts.sms.urllib.request.urlopen") as mock_open, patch(
            "accounts.sms.secrets.randbelow", return_value=234567
        ):
            mock_open.return_value = FakeHTTPResponse(b'{"recId": 990011, "status": ""}')
            r_start = self._post_register_start(phone="۰۹۱۲۱۱۱۲۲۳۳")
            self.assertEqual(r_start.status_code, 200)
            self.assertEqual(mock_open.call_count, 1)

            # Resend within cooldown -> 429 and 0 extra SMS
            r_resend_early = self._post_json("/api/auth/register/resend/", {})
            self.assertEqual(r_resend_early.status_code, 429)
            self.assertEqual(mock_open.call_count, 1)

            # Wrong code -> 400
            r_bad = self._post_json("/api/auth/register/verify/", {"phone": "09121112233", "code": "999999"})
            self.assertEqual(r_bad.status_code, 400)

            # Correct code (randbelow(900000)+100000 = 334567) -> 201 and logged in
            r_ok = self._post_json("/api/auth/register/verify/", {"phone": "09121112233", "code": "334567"})
            self.assertEqual(r_ok.status_code, 201)
            new_user = User.objects.get(phone="09121112233")
            self.assertEqual(int(self.client.session["_auth_user_id"]), new_user.pk)

            # Replaying verified OTP in a fresh session -> rejected
            c2 = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR="198.51.100.55")
            r_replay = self._post_json("/api/auth/register/verify/", {"phone": "09121112233", "code": "334567"}, client=c2)
            self.assertEqual(r_replay.status_code, 404)

    def test_verify_otp_attempt_limit_locks_after_10_wrong_tries(self):
        with patch("accounts.sms.urllib.request.urlopen") as mock_open, patch(
            "accounts.sms.secrets.randbelow", return_value=111111
        ):
            mock_open.return_value = FakeHTTPResponse(b'{"recId": 771122, "status": ""}')
            self.assertEqual(self._post_register_start(phone="09124445566").status_code, 200)

        for idx in range(9):
            res = self._post_json("/api/auth/register/verify/", {"phone": "09124445566", "code": f"{idx:06d}"})
            self.assertEqual(res.status_code, 400)

        # 10th wrong attempt locks OTP (429)
        r_10 = self._post_json("/api/auth/register/verify/", {"phone": "09124445566", "code": "000009"})
        self.assertEqual(r_10.status_code, 429)

        # Even the real code (211111) is rejected once locked
        r_real = self._post_json("/api/auth/register/verify/", {"phone": "09124445566", "code": "211111"})
        self.assertEqual(r_real.status_code, 429)

    def test_login_lockout_and_sms_password_reset_blocks_managers_and_clears_lockout(self):
        student = User.objects.create_user(
            phone="09127778899",
            password="InitialPassword!2026",
            full_name="دانش‌آموز رمز",
            role="student",
        )
        manager = User.objects.create_user(
            phone="09120001122",
            password="ManagerPassword!2026",
            full_name="مدیر امنیت",
            role="manager",
        )

        # 7 failures -> 401; 8th failure -> 429 lockout
        for idx in range(7):
            r = self._post_json("/api/auth/login/", {"phone": student.phone, "password": f"wrong{idx}"})
            self.assertEqual(r.status_code, 401)
        r8 = self._post_json("/api/auth/login/", {"phone": student.phone, "password": "wrong7"})
        self.assertEqual(r8.status_code, 429)
        self.assertTrue(r8.json().get("locked"))

        # Even valid password stays locked for 10 min until reset or timeout
        r_valid_while_locked = self._post_json(
            "/api/auth/login/", {"phone": student.phone, "password": "InitialPassword!2026"}
        )
        self.assertEqual(r_valid_while_locked.status_code, 429)

        # Manager/staff SMS password reset MUST be blocked with 403 & 0 SMS
        with patch("accounts.sms.urllib.request.urlopen") as mock_open:
            guard = self._get_guard()
            r_mgr = self._post_json(
                "/api/auth/password-reset/start/",
                {"phone": manager.phone, "signup_guard": guard, "website": ""},
            )
            self.assertEqual(r_mgr.status_code, 403)
            mock_open.assert_not_called()

        # Student SMS password reset succeeds and clears login lockout
        with patch("accounts.sms.urllib.request.urlopen") as mock_open, patch(
            "accounts.sms.secrets.randbelow", return_value=555555
        ):
            mock_open.return_value = FakeHTTPResponse(b'{"recId": 332211, "status": ""}')
            guard = self._get_guard()
            r_reset = self._post_json(
                "/api/auth/password-reset/start/",
                {"phone": student.phone, "signup_guard": guard, "website": ""},
            )
            self.assertEqual(r_reset.status_code, 200)
            self.assertEqual(mock_open.call_count, 1)

        r_ver = self._post_json("/api/auth/password-reset/verify/", {"code": "655555"})
        self.assertEqual(r_ver.status_code, 200)

        r_conf = self._post_json(
            "/api/auth/password-reset/confirm/",
            {"new_password": "FreshStrongPassword!2026", "new_password_confirm": "FreshStrongPassword!2026"},
        )
        self.assertEqual(r_conf.status_code, 200)

        # Login with new password succeeds immediately (lockout cleared)
        r_login = self._post_json(
            "/api/auth/login/", {"phone": student.phone, "password": "FreshStrongPassword!2026"}
        )
        self.assertEqual(r_login.status_code, 200)

    def test_csrf_enforced_on_otp_endpoints(self):
        csrf_client = Client(enforce_csrf_checks=True, HTTP_HOST="127.0.0.1", REMOTE_ADDR="198.51.100.77")
        res = self._post_json("/api/auth/register/", {"phone": "09121110000"}, client=csrf_client)
        self.assertEqual(res.status_code, 403)


@override_settings(**_shared_settings(SIGNUP_OTP_MIN_FORM_SECONDS=0))
class ConcurrentSMSBombingTests(TransactionTestCase):
    def test_concurrent_burst_requests_only_send_one_sms(self):
        workers = 6
        prepared = []
        for idx in range(workers):
            c = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR="198.51.100.88")
            guard_res = c.get("/api/auth/register/guard/")
            self.assertEqual(guard_res.status_code, 200)
            prepared.append((idx, c, guard_res.json()["guard"]))

        barrier = threading.Barrier(workers)
        statuses = []
        status_lock = threading.Lock()

        def worker(item):
            idx, c, guard = item
            try:
                barrier.wait(timeout=10)
                res = c.post(
                    "/api/auth/register/",
                    data=json.dumps({
                        "full_name": f"تست همزمان {idx}",
                        "phone": "09123339988",
                        "password": "Strong@Password2026",
                        "password_confirm": "Strong@Password2026",
                        "signup_guard": guard,
                        "website": "",
                    }),
                    content_type="application/json",
                )
                with status_lock:
                    statuses.append((res.status_code, res.content.decode("utf-8", errors="replace")))
            finally:
                connections.close_all()

        def slow_send(*args, **kwargs):
            time.sleep(0.15)
            return FakeHTTPResponse(b'{"recId": 445566, "status": ""}')

        with patch("accounts.sms.urllib.request.urlopen", side_effect=slow_send) as mock_open:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(worker, prepared))

            codes = [code for code, _ in statuses]
            self.assertEqual(codes.count(200), 1, f"Expected exactly 1 success, got {statuses}")
            self.assertEqual(codes.count(429), 5, f"Expected 5 rate-limited 429s, got {statuses}")
            self.assertEqual(mock_open.call_count, 1)
            self.assertEqual(SignupSMSLog.objects.filter(succeeded=True).count(), 1)


@override_settings(**_shared_settings(SIGNUP_OTP_MIN_FORM_SECONDS=0))
class RegistrationStatusAdminAuditXSSSecurityTests(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR="198.51.100.120")

    def _get_guard(self, client=None):
        c = client or self.client
        res = c.get("/api/auth/register/guard/")
        self.assertEqual(res.status_code, 200)
        return res.json()["guard"]

    def _post_json(self, path, payload, client=None):
        c = client or self.client
        return c.post(path, data=json.dumps(payload), content_type="application/json")

    def test_password_reset_requires_registered_user_and_enforces_limits(self):
        with patch("accounts.sms.urllib.request.urlopen") as mock_open:
            guard = self._get_guard()
            res_missing = self._post_json(
                "/api/auth/password-reset/start/",
                {"phone": "09120009999", "signup_guard": guard, "website": ""},
            )
            self.assertEqual(res_missing.status_code, 404)
            self.assertIn("ثبت‌نام", res_missing.json()["detail"])
            mock_open.assert_not_called()
            self.assertTrue(AuditEvent.objects.filter(action="auth.password_reset.unregistered_phone").exists())

        student = User.objects.create_user(
            phone="09128887766",
            password="StrongResetPass!2026",
            full_name="دانش‌آموز بازیابی",
            role="student",
        )
        with patch("accounts.sms.urllib.request.urlopen") as mock_open:
            mock_open.return_value = FakeHTTPResponse(b'{"recId": 778899, "status": ""}')
            guard2 = self._get_guard()
            res_ok = self._post_json(
                "/api/auth/password-reset/start/",
                {"phone": student.phone, "signup_guard": guard2, "website": ""},
            )
            self.assertEqual(res_ok.status_code, 200)
            self.assertEqual(mock_open.call_count, 1)

            # Immediate resend is blocked by 2-minute cooldown (HTTP 429)
            res_cooldown = self._post_json("/api/auth/password-reset/resend/", {})
            self.assertEqual(res_cooldown.status_code, 429)
            self.assertEqual(mock_open.call_count, 1)

        # Simulate daily phone cap reached -> 429
        SignupSMSLog.objects.filter(phone=student.phone).delete()
        now = timezone.now()
        for idx in range(10):
            SignupSMSLog.objects.create(
                purpose=SignupSMSLog.Purpose.PASSWORD_RESET,
                phone=student.phone,
                ip_hash=f"ip{idx}",
                phone_hash=SignupSMSLog.objects.first().phone_hash if SignupSMSLog.objects.exists() else "h",
                succeeded=True,
            )
        from accounts.sms import hash_identifier
        SignupSMSLog.objects.all().update(
            phone_hash=hash_identifier("phone", student.phone),
            created_at=now - timedelta(minutes=3),
        )
        with patch("accounts.sms.urllib.request.urlopen") as mock_open:
            guard3 = self._get_guard()
            res_daily = self._post_json(
                "/api/auth/password-reset/start/",
                {"phone": student.phone, "signup_guard": guard3, "website": ""},
            )
            self.assertEqual(res_daily.status_code, 429)
            self.assertTrue(res_daily.json().get("is_daily_limit"))
            mock_open.assert_not_called()

    def test_manager_user_list_shows_profile_completeness_and_unverified_signups(self):
        manager = User.objects.create_user(phone="09121112200", password="MgrPass!2026", full_name="مدیر", role="manager")
        User.objects.create_user(
            phone="09121110001",
            password="StuPass!2026",
            full_name="دانش‌آموز کامل",
            role="student",
            grade="12",
            major="math",
            gender="male",
            parent_phone="09121119999",
            national_id="1234567890",
            email="complete@example.com",
        )
        User.objects.create_user(
            phone="09121110002",
            password="StuPass!2026",
            full_name="دانش‌آموز ناقص",
            role="student",
            grade="10",
        )
        now = timezone.now()
        SignupOTP.objects.create(
            phone="09121110003",
            code_hash="hash",
            full_name="کاربر بدون تایید پیامکی",
            password_hash="hash",
            ip_hash="iphash",
            last_sent_at=now,
            expires_at=now + timedelta(minutes=5),
        )

        self.client.force_login(manager)
        res_all = self.client.get("/api/manager/users/?role=student")
        self.assertEqual(res_all.status_code, 200)
        body = res_all.json()
        self.assertEqual(body["summary"]["total_registered"], 2)
        self.assertEqual(body["summary"]["complete_count"], 1)
        self.assertEqual(body["summary"]["incomplete_profile_count"], 1)
        self.assertEqual(body["summary"]["unverified_otp_count"], 1)
        self.assertEqual(body["summary"]["total_incomplete_count"], 2)

        by_phone = {item["phone"]: item for item in body["results"]}
        self.assertEqual(by_phone["09121110001"]["registration_status"], "complete")
        self.assertEqual(by_phone["09121110001"]["completion_percent"], 100)
        self.assertEqual(by_phone["09121110001"]["missing_fields"], [])

        incomplete_item = by_phone["09121110002"]
        self.assertEqual(incomplete_item["registration_status"], "incomplete_profile")
        missing_keys = {m["key"] for m in incomplete_item["missing_fields"]}
        self.assertEqual(missing_keys, {"major", "gender", "parent_phone", "national_id", "email"})

        self.assertEqual(len(body["unverified_signups"]), 1)
        lead = body["unverified_signups"][0]
        self.assertEqual(lead["phone"], "09121110003")
        self.assertEqual(lead["registration_status"], "unverified_otp")
        self.assertIn("otp_verified", {m["key"] for m in lead["missing_fields"]})

        # Verify backend ?status filters
        res_inc = self.client.get("/api/manager/users/?role=student&status=incomplete").json()
        self.assertEqual(len(res_inc["results"]), 1)
        self.assertEqual(len(res_inc["unverified_signups"]), 1)

        res_comp = self.client.get("/api/manager/users/?role=student&status=complete").json()
        self.assertEqual(len(res_comp["results"]), 1)
        self.assertEqual(res_comp["unverified_signups"], [])

    def test_verbatim_audit_logging_redacts_secrets_and_retains_30_days(self):
        manager = User.objects.create_user(phone="09121113300", password="MgrPass!2026", full_name="مدیر لاگ", role="manager")
        self.client.force_login(manager)
        self.client.get("/api/manager/users/?role=student&status=incomplete")
        self.client.get("/signup.html")

        api_ev = AuditEvent.objects.filter(action="api.get", actor=manager).order_by("-id").first()
        self.assertIsNotNone(api_ev)
        self.assertEqual(api_ev.details.get("path"), "/api/manager/users/")
        self.assertIn("status=incomplete", api_ev.details.get("query", ""))
        self.assertEqual(api_ev.details.get("actor_phone"), manager.phone)

        nav_ev = AuditEvent.objects.filter(category="navigation", action="page.view", actor=manager).order_by("-id").first()
        self.assertIsNotNone(nav_ev)
        self.assertEqual(nav_ev.details.get("path"), "/signup.html")

        # Sensitive keys redacted
        req = RequestFactory().get("/signup.html")
        req.user = manager
        record_event(req, "test.secret_redaction", "security", "success", details={
            "password": "MySecretPassword",
            "otp_code": "123456",
            "nested": {"token": "tok123", "safe": "ok"},
        })
        sec_ev = AuditEvent.objects.get(action="test.secret_redaction")
        self.assertEqual(sec_ev.details["password"], "[REDACTED]")
        self.assertEqual(sec_ev.details["otp_code"], "[REDACTED]")
        self.assertEqual(sec_ev.details["nested"]["token"], "[REDACTED]")
        self.assertEqual(sec_ev.details["nested"]["safe"], "ok")

        # 30-day rolling prune deletes 31-day-old logs but preserves 29-day-old logs
        now = timezone.now()
        old_ev = AuditEvent.objects.create(category="auth", action="old.event", outcome="success")
        fresh_ev = AuditEvent.objects.create(category="auth", action="fresh.event", outcome="success")
        old_login = LoginAttemptLog.objects.create(identifier="0912", identifier_hash="h", ip_hash="ih", succeeded=False)
        old_sms = SignupSMSLog.objects.create(phone="0912", ip_hash="ih", phone_hash="ph", succeeded=True)
        AuditEvent.objects.filter(pk=old_ev.pk).update(created_at=now - timedelta(days=31))
        AuditEvent.objects.filter(pk=fresh_ev.pk).update(created_at=now - timedelta(days=29))
        LoginAttemptLog.objects.filter(pk=old_login.pk).update(created_at=now - timedelta(days=31))
        SignupSMSLog.objects.filter(pk=old_sms.pk).update(created_at=now - timedelta(days=31))

        call_command("prune_user_logs", "--days=30")
        self.assertFalse(AuditEvent.objects.filter(pk=old_ev.pk).exists())
        self.assertTrue(AuditEvent.objects.filter(pk=fresh_ev.pk).exists())
        self.assertFalse(LoginAttemptLog.objects.filter(pk=old_login.pk).exists())
        self.assertFalse(SignupSMSLog.objects.filter(pk=old_sms.pk).exists())

    def test_xss_payloads_rejected_in_registration_and_profile(self):
        guard = self._get_guard()
        res_reg = self._post_json("/api/auth/register/", {
            "full_name": "<script>alert(1)</script>",
            "phone": "09127770011",
            "password": "Strong@Password2026",
            "password_confirm": "Strong@Password2026",
            "signup_guard": guard,
            "website": "",
        })
        self.assertEqual(res_reg.status_code, 400)

        student = User.objects.create_user(phone="09127770022", password="Strong@Password2026", full_name="دانش‌آموز امن", role="student")
        self.client.force_login(student)
        res_prof = self._post_json("/api/auth/profile/update/", {"full_name": '<img src=x onerror=alert(1)>'})
        self.assertEqual(res_prof.status_code, 400)

        manager = User.objects.create_user(phone="09127770033", password="Strong@Password2026", full_name="مدیر امن", role="manager")
        self.client.force_login(manager)
        res_mgr_stu = self._post_json("/api/manager/students/create/", {"full_name": "javascript:alert(1)", "phone": "09127770044"})
        self.assertEqual(res_mgr_stu.status_code, 400)
        res_mgr_con = self._post_json("/api/manager/consultants/create/", {"full_name": "<b>hack</b>", "phone": "09127770055"})
        self.assertEqual(res_mgr_con.status_code, 400)

    def test_manager_django_admin_readonly_logs_and_incomplete_filter(self):
        staff_manager = User.objects.create_user(
            phone="09129990000",
            password="StaffMgrPass!2026",
            full_name="مدیر پنل ادمین",
            role="manager",
            is_staff=True,
            is_superuser=False,
        )
        ev = AuditEvent.objects.create(category="auth", action="admin.view.test", outcome="success", actor=staff_manager)
        self.client.force_login(staff_manager)

        self.assertEqual(self.client.get("/admin/accounts/auditevent/").status_code, 200)
        self.assertEqual(self.client.get("/admin/accounts/signupotp/?lead_status=unverified_lead").status_code, 200)
        self.assertEqual(self.client.get("/admin/accounts/user/?registration_status=incomplete").status_code, 200)

        # Read-only log protection: managers cannot delete AuditEvent rows
        res_del = self.client.post(f"/admin/accounts/auditevent/{ev.pk}/delete/", {"post": "yes"})
        self.assertEqual(res_del.status_code, 403)
        self.assertTrue(AuditEvent.objects.filter(pk=ev.pk).exists())

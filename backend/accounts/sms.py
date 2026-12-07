"""MeliPayamak shared-pattern SMS OTP delivery, anti-SMS-bombing, and brute-force lockout."""
from datetime import datetime, time as dt_time, timedelta
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import secrets
import ssl
import threading
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from .models import LoginAttemptLog, SignupSMSLog

logger = logging.getLogger(__name__)

MELIPAYAMAK_SHARED_URL_TEMPLATE = "https://console.melipayamak.com/api/send/shared/{token}"
TEHRAN_TZ = ZoneInfo("Asia/Tehran")
_LOCAL_SMS_LOCK = threading.Lock()
_LOCAL_LOGIN_LOCK = threading.Lock()


class SMSDeliveryError(Exception):
    """Raised when the upstream SMS gateway rejects or fails to deliver an OTP."""


def normalize_persian_numbers(value: str) -> str:
    translation = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return str(value or "").translate(translation)


def normalize_iranian_mobile(raw: str) -> str:
    """Normalize Persian/Arabic digits and +98/0098 prefixes into 11-digit 09XXXXXXXXX."""
    text = normalize_persian_numbers(raw or "")
    for ch in (" ", "\t", "\n", "\r", "-", "(", ")", "\u200c", "\u200d", "\u200e", "\u200f"):
        text = text.replace(ch, "")
    text = text.strip()
    if text.startswith("+98"):
        digits = "0" + text[3:]
    elif text.startswith("0098"):
        digits = "0" + text[4:]
    elif text.startswith("98") and len(text) == 12:
        digits = "0" + text[2:]
    elif text.startswith("9") and len(text) == 10:
        digits = "0" + text
    else:
        digits = text

    if len(digits) != 11 or not digits.isdigit() or not digits.startswith("09"):
        raise ValueError("شماره موبایل را با فرمت صحیح ۱۱ رقمی (مثل 09123456789) وارد کنید.")
    return digits


def valid_ip(value: str):
    if not value:
        return None
    candidate = value.strip()
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def get_client_ip(request) -> str:
    """
    Resolve client IP safely from Nginx-set headers only (never client-spoofable CDN headers).

    WCDN passes arbitrary client headers like Ar-Real-Ip / CF-Connecting-IP untouched,
    whereas Nginx sets X-Real-IP from the edge socket and appends that same edge IP to
    the end of X-Forwarded-For right after the true visitor IP.
    """
    x_real_ip = valid_ip(request.META.get("HTTP_X_REAL_IP", ""))
    xff_raw = request.META.get("HTTP_X_FORWARDED_FOR", "")
    xff_ips = [ip for part in xff_raw.split(",") if (ip := valid_ip(part))]

    if x_real_ip:
        if len(xff_ips) >= 2 and xff_ips[-1] == x_real_ip:
            return xff_ips[-2]
        return x_real_ip

    if xff_ips:
        return xff_ips[-1]

    return valid_ip(request.META.get("REMOTE_ADDR", "")) or "unknown"


def hash_identifier(purpose: str, value: str) -> str:
    """Compute a stable HMAC-SHA256 digest scoped to a purpose string."""
    payload = f"{purpose}:{value}".encode("utf-8")
    return hmac.new(settings.SECRET_KEY.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def generate_otp_code() -> str:
    """Generate a cryptographically random 6-digit numeric OTP code."""
    return f"{secrets.randbelow(900000) + 100000:06d}"


def hash_otp_code(token, phone: str, code: str) -> str:
    """Hash a 6-digit OTP code bound to its token and phone number."""
    return hash_identifier("otp", f"{token}:{phone}:{code}")


def verify_otp_code(token, phone: str, code: str, expected_hash: str) -> bool:
    """Verify a submitted OTP code in constant time."""
    if not code or not expected_hash:
        return False
    candidate = hash_otp_code(token, phone, code)
    return hmac.compare_digest(candidate, expected_hash)


def _persian_num(value: int) -> str:
    return str(value).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def issue_signup_guard(request, now=None) -> str:
    """Issue a signed, session-bound single-use anti-bot token with creation timestamp."""
    now = now or timezone.now()
    ts = int(now.timestamp())
    nonce = secrets.token_urlsafe(16)
    sig = hash_identifier("signup_guard", f"{ts}:{nonce}")

    nonces = request.session.get("signup_guard_nonces")
    if not isinstance(nonces, dict):
        nonces = {}
    nonces[nonce] = ts
    if len(nonces) > 5:
        for old_key in list(nonces.keys())[:-5]:
            nonces.pop(old_key, None)
    request.session["signup_guard_nonces"] = nonces
    request.session.modified = True
    return f"{ts}:{nonce}:{sig}"


def verify_and_consume_signup_guard(request, raw_token: str, now=None):
    """Verify HMAC signature, single-use session nonce, and minimum form interaction delay."""
    now = now or timezone.now()
    parts = (raw_token or "").strip().split(":", 2)
    if len(parts) != 3:
        return False, "نشست فرم معتبر نیست. لطفاً صفحه را تازه کنید و دوباره تلاش کنید."

    raw_ts, nonce, provided_sig = parts
    try:
        ts = int(raw_ts)
    except ValueError:
        return False, "نشست فرم نامعتبر است. لطفاً دوباره تلاش کنید."

    expected_sig = hash_identifier("signup_guard", f"{ts}:{nonce}")
    if not hmac.compare_digest(provided_sig, expected_sig):
        return False, "توکن امنیتی فرم معتبر نیست. لطفاً دوباره تلاش کنید."

    nonces = request.session.get("signup_guard_nonces")
    if not isinstance(nonces, dict) or nonce not in nonces:
        return False, "این فرم قبلاً ارسال شده یا منقضی شده است. لطفاً دوباره تلاش کنید."

    issued_ts = nonces.pop(nonce)
    request.session["signup_guard_nonces"] = nonces
    request.session.modified = True

    elapsed = now.timestamp() - issued_ts
    if elapsed < 0 or elapsed > 3600:
        return False, "زمان تکمیل فرم به پایان رسیده است. لطفاً دوباره تلاش کنید."

    min_seconds = float(getattr(settings, "SIGNUP_OTP_MIN_FORM_SECONDS", 2) or 0)
    if min_seconds > 0 and elapsed < min_seconds:
        return False, "ارسال خیلی سریع انجام شد. لطفاً چند ثانیه صبر کنید و دوباره دکمه ثبت را بزنید."

    return True, ""


def _start_of_local_day(dt):
    """Return midnight (00:00:00) of dt's Tehran calendar day so quotas reset daily at 00:00 Asia/Tehran."""
    local_dt = timezone.localtime(dt, timezone=TEHRAN_TZ)
    return datetime.combine(local_dt.date(), dt_time.min, tzinfo=TEHRAN_TZ)


def check_signup_sms_rate_limit(ip_hash: str, phone_hash: str, now=None):
    """Enforce global circuit breakers, daily (calendar-day) IP/phone caps, and 2-minute cooldown."""
    now = now or timezone.now()
    ten_min_ago = now - timedelta(minutes=10)
    hour_ago = now - timedelta(hours=1)
    day_start = _start_of_local_day(now)

    global_10m = int(getattr(settings, "SIGNUP_OTP_GLOBAL_PER_10MIN", 15) or 15)
    global_1h = int(getattr(settings, "SIGNUP_OTP_GLOBAL_PER_HOUR", 40) or 40)
    global_24h = int(getattr(settings, "SIGNUP_OTP_GLOBAL_PER_DAY", 120) or 120)
    if (
        SignupSMSLog.objects.filter(created_at__gte=ten_min_ago).count() >= global_10m
        or SignupSMSLog.objects.filter(created_at__gte=hour_ago).count() >= global_1h
        or SignupSMSLog.objects.filter(created_at__gte=day_start).count() >= global_24h
    ):
        return (
            False,
            "ترافیک ثبت‌نام در حال حاضر بالاست. لطفاً چند دقیقه دیگر دوباره تلاش کنید.",
            0,
            True,
        )

    ip_daily_limit = int(getattr(settings, "SIGNUP_OTP_MAX_IP_PER_DAY", 20) or 20)
    if SignupSMSLog.objects.filter(ip_hash=ip_hash, created_at__gte=day_start).count() >= ip_daily_limit:
        return (
            False,
            f"سقف {_persian_num(ip_daily_limit)} درخواست کد تایید امروز برای آی‌پی شما پر شده است. فردا سهمیه روزانه دوباره ریست می‌شود.",
            0,
            True,
        )

    phone_daily_limit = int(getattr(settings, "SIGNUP_OTP_MAX_PHONE_PER_DAY", 10) or 10)
    if SignupSMSLog.objects.filter(phone_hash=phone_hash, created_at__gte=day_start).count() >= phone_daily_limit:
        return (
            False,
            f"سقف {_persian_num(phone_daily_limit)} درخواست کد تایید امروز برای این شماره موبایل پر شده است. فردا سهمیه روزانه دوباره ریست می‌شود.",
            0,
            True,
        )

    cooldown = int(getattr(settings, "SIGNUP_OTP_COOLDOWN_SECONDS", 120) or 120)
    latest = (
        SignupSMSLog.objects.filter(
            Q(ip_hash=ip_hash) | Q(phone_hash=phone_hash),
            created_at__gt=now - timedelta(seconds=cooldown),
        )
        .order_by("-created_at")
        .first()
    )
    if latest:
        elapsed = (now - latest.created_at).total_seconds()
        remaining = max(1, min(cooldown, math.ceil(cooldown - elapsed)))
        return (
            False,
            f"بین هر درخواست ارسال کد باید حداقل ۲ دقیقه فاصله باشد. لطفاً {_persian_num(remaining)} ثانیه دیگر صبر کنید.",
            remaining,
            False,
        )

    return True, "", 0, False


def _advisory_lock_key(label: str) -> int:
    return int.from_bytes(hashlib.sha256(label.encode("utf-8")).digest()[:8], "big", signed=True)


def _run_with_advisory_locks(lock_labels, local_lock, fn):
    """Run fn inside atomic transaction guarded by PostgreSQL advisory locks or local lock."""
    def _execute():
        with transaction.atomic():
            if connection.vendor == "postgresql":
                with connection.cursor() as cursor:
                    for label in sorted(set(lock_labels)):
                        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_advisory_lock_key(label)])
            return fn()

    if connection.vendor == "postgresql":
        return _execute()
    with local_lock:
        return _execute()


def reserve_signup_sms_slot(
    ip_hash: str,
    phone_hash: str,
    now=None,
    purpose: str = "signup",
    phone: str = "",
    ip_address=None,
):
    """
    Atomically check limits and reserve a SignupSMSLog slot BEFORE slow HTTP SMS I/O.

    Uses PostgreSQL transaction-level advisory locks across all Gunicorn workers
    in production (and a process-level threading lock on SQLite during tests) so
    concurrent SMS-bombing bursts cannot pass the rate check via TOCTOU races.
    """
    effective_now = now or timezone.now()
    clean_ip = valid_ip(ip_address) if ip_address and ip_address != "unknown" else None

    def _reserve():
        allowed, err_msg, remaining, is_daily = check_signup_sms_rate_limit(
            ip_hash, phone_hash, now=effective_now
        )
        if not allowed:
            return False, err_msg, remaining, is_daily, None

        log_entry = SignupSMSLog.objects.create(
            purpose=purpose or SignupSMSLog.Purpose.SIGNUP,
            phone=(phone or "")[:20],
            ip_address=clean_ip,
            ip_hash=ip_hash,
            phone_hash=phone_hash,
            succeeded=False,
        )
        return True, "", 0, False, log_entry

    return _run_with_advisory_locks(
        {"global_signup_sms", f"ip:{ip_hash}", f"phone:{phone_hash}"},
        _LOCAL_SMS_LOCK,
        _reserve,
    )


def otp_cooldown_remaining(otp, ip_hash: str, now=None) -> int:
    now = now or timezone.now()
    cooldown = int(getattr(settings, "SIGNUP_OTP_COOLDOWN_SECONDS", 120) or 120)
    rem_otp = max(0, math.ceil(cooldown - (now - otp.last_sent_at).total_seconds()))
    phone_hash = hash_identifier("phone", otp.phone)
    latest_log = (
        SignupSMSLog.objects.filter(
            Q(ip_hash=ip_hash) | Q(phone_hash=phone_hash),
            created_at__gt=now - timedelta(seconds=cooldown),
        )
        .order_by("-created_at")
        .first()
    )
    rem_log = max(0, math.ceil(cooldown - (now - latest_log.created_at).total_seconds())) if latest_log else 0
    return max(rem_otp, rem_log)


def deliver_reserved_otp(log_entry, phone: str, otp_token):
    code = generate_otp_code()
    rec_id = send_melipayamak_otp(phone, code)
    if connection.vendor == "postgresql":
        log_entry.provider_rec_id = rec_id
        log_entry.succeeded = True
        log_entry.save(update_fields=["provider_rec_id", "succeeded"])
    else:
        with _LOCAL_SMS_LOCK:
            log_entry.provider_rec_id = rec_id
            log_entry.succeeded = True
            log_entry.save(update_fields=["provider_rec_id", "succeeded"])
    return code, hash_otp_code(otp_token, phone, code)


def normalize_login_identifier(raw: str) -> str:
    """Normalize phone variants or usernames into a canonical login identifier."""
    text = normalize_persian_numbers(raw or "").strip()
    if not text:
        return ""
    try:
        return normalize_iranian_mobile(text)
    except ValueError:
        return text.lower()


def format_duration_persian(seconds: int) -> str:
    """Format a duration in seconds into a readable Persian string."""
    mins, secs = divmod(max(1, int(seconds)), 60)
    if mins and secs:
        return f"{_persian_num(mins)} دقیقه و {_persian_num(secs)} ثانیه"
    if mins:
        return f"{_persian_num(mins)} دقیقه"
    return f"{_persian_num(secs)} ثانیه"


def check_login_lockout(ip_hash: str, identifier_hash: str, now=None):
    """Return (is_locked, remaining_seconds, locked_until) if IP or identifier is locked out."""
    now = now or timezone.now()
    query = Q(ip_hash=ip_hash)
    if identifier_hash:
        query = query | Q(identifier_hash=identifier_hash)
    active = (
        LoginAttemptLog.objects.filter(query, locked_until__gt=now)
        .order_by("-locked_until")
        .first()
    )
    if not active:
        return False, 0, None
    remaining = max(1, math.ceil((active.locked_until - now).total_seconds()))
    return True, remaining, active.locked_until


def record_login_attempt(
    identifier: str,
    ip_address: str,
    succeeded: bool,
    user=None,
    blocked_reason: str = "",
    now=None,
):
    """
    Atomically log a login attempt and enforce max 8 failures per 2 minutes -> 10 minute lockout.

    Returns (locked_now, remaining_lock_seconds, attempts_left).
    """
    effective_now = now or timezone.now()
    norm_ident = normalize_login_identifier(identifier)
    ident_hash = hash_identifier("login_ident", norm_ident)
    clean_ip = valid_ip(ip_address) if ip_address and ip_address != "unknown" else None
    ip_key = clean_ip or "unknown"
    ip_hash = hash_identifier("ip", ip_key)

    max_attempts = int(getattr(settings, "LOGIN_MAX_ATTEMPTS", 8) or 8)
    window_s = int(getattr(settings, "LOGIN_ATTEMPT_WINDOW_SECONDS", 120) or 120)
    lockout_s = int(getattr(settings, "LOGIN_LOCKOUT_SECONDS", 600) or 600)

    def _record():
        if blocked_reason:
            _, rem, _ = check_login_lockout(ip_hash, ident_hash, now=effective_now)
            LoginAttemptLog.objects.create(
                identifier=norm_ident[:150],
                identifier_hash=ident_hash,
                user=user,
                ip_hash=ip_hash,
                ip_address=clean_ip,
                succeeded=False,
                blocked_reason=blocked_reason[:120],
            )
            return True, rem, 0

        if succeeded:
            LoginAttemptLog.objects.create(
                identifier=norm_ident[:150],
                identifier_hash=ident_hash,
                user=user,
                ip_hash=ip_hash,
                ip_address=clean_ip,
                succeeded=True,
            )
            return False, 0, max_attempts

        entry = LoginAttemptLog.objects.create(
            identifier=norm_ident[:150],
            identifier_hash=ident_hash,
            user=user,
            ip_hash=ip_hash,
            ip_address=clean_ip,
            succeeded=False,
        )
        window_start = effective_now - timedelta(seconds=window_s)
        ip_fails = LoginAttemptLog.objects.filter(
            ip_hash=ip_hash,
            succeeded=False,
            blocked_reason="",
            created_at__gte=window_start,
        ).count()
        id_fails = LoginAttemptLog.objects.filter(
            identifier_hash=ident_hash,
            succeeded=False,
            blocked_reason="",
            created_at__gte=window_start,
        ).count()
        worst_fails = max(ip_fails, id_fails)
        if worst_fails >= max_attempts:
            entry.locked_until = effective_now + timedelta(seconds=lockout_s)
            entry.save(update_fields=["locked_until"])
            return True, lockout_s, 0
        return False, 0, max(1, max_attempts - worst_fails)

    return _run_with_advisory_locks(
        {f"login_ip:{ip_hash}", f"login_id:{ident_hash}"},
        _LOCAL_LOGIN_LOCK,
        _record,
    )


def clear_login_lockout(phone: str, ip_hash: str, now=None):
    """Clear active login lockout and recent failures after a verified password reset."""
    effective_now = now or timezone.now()
    phone_hash = hash_identifier("login_ident", normalize_login_identifier(phone))
    window_s = int(getattr(settings, "LOGIN_ATTEMPT_WINDOW_SECONDS", 120) or 120)
    window_start = effective_now - timedelta(seconds=window_s)

    LoginAttemptLog.objects.filter(
        Q(identifier_hash=phone_hash) | Q(ip_hash=ip_hash),
        locked_until__gt=effective_now,
    ).update(locked_until=None)

    LoginAttemptLog.objects.filter(
        Q(identifier_hash=phone_hash) | Q(ip_hash=ip_hash),
        succeeded=False,
        blocked_reason="",
        created_at__gte=window_start,
    ).update(blocked_reason="cleared_by_reset")


def send_melipayamak_otp(phone: str, code: str) -> str:
    """Send a 6-digit OTP via MeliPayamak shared pattern endpoint and return recId."""
    token = (getattr(settings, "MELIPAYAMAK_SHARED_TOKEN", "") or "").strip()
    if not token:
        logger.error("MeliPayamak OTP token is not configured.")
        raise SMSDeliveryError("سرویس پیامک هنوز پیکربندی نشده است. لطفاً با پشتیبانی تماس بگیرید.")

    body_id = int(getattr(settings, "MELIPAYAMAK_OTP_BODY_ID", 607324) or 607324)
    timeout = int(getattr(settings, "MELIPAYAMAK_API_TIMEOUT", 10) or 10)
    url = MELIPAYAMAK_SHARED_URL_TEMPLATE.format(token=token)
    body = json.dumps({"bodyId": body_id, "to": phone, "args": [str(code)]}).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    tls_context = ssl.create_default_context()

    try:
        with urllib.request.urlopen(req, timeout=timeout, context=tls_context) as resp:
            raw_resp = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("MeliPayamak HTTP transport error: %s", type(exc).__name__)
        raise SMSDeliveryError("ارسال پیامک کد تایید ناموفق بود. لطفاً پس از ۲ دقیقه دوباره تلاش کنید.") from exc

    try:
        parsed = json.loads(raw_resp or "{}")
    except json.JSONDecodeError as exc:
        logger.warning("MeliPayamak returned non-JSON payload.")
        raise SMSDeliveryError("ارسال پیامک کد تایید ناموفق بود. لطفاً پس از ۲ دقیقه دوباره تلاش کنید.") from exc

    rec_id = parsed.get("recId") if isinstance(parsed, dict) else None
    if rec_id is None or str(rec_id).strip() in ("", "0", "None", "null"):
        status_text = parsed.get("status") if isinstance(parsed, dict) else ""
        logger.warning("MeliPayamak rejected OTP request (status=%s)", str(status_text)[:120])
        raise SMSDeliveryError("ارسال پیامک کد تایید ناموفق بود. لطفاً پس از ۲ دقیقه دوباره تلاش کنید.")

    return str(rec_id).strip()


def send_verification_code(phone: str, code: str) -> str:
    """Backward-compatible wrapper around MeliPayamak OTP delivery."""
    if not getattr(settings, "MELIPAYAMAK_SHARED_TOKEN", "").strip() and settings.DEBUG:
        logger.warning("Development SMS to %s: %s", phone, code)
        return "dev-console"
    return send_melipayamak_otp(phone, code)

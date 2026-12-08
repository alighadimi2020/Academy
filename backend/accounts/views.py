import json
import re
import secrets
import uuid
from datetime import timedelta

from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout
from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.conf import settings
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie, csrf_exempt
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from django.http import JsonResponse


def _add_no_cache_headers(response):
    response["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    response["Pragma"] = "no-cache"
    response["Expires"] = "0"
    return response


from .models import PasswordResetOTP, SignupOTP, SignupSMSLog, User
from .audit import record_event
from .sms import (
    SMSDeliveryError,
    check_login_lockout,
    clear_login_lockout,
    deliver_reserved_otp,
    format_duration_persian,
    get_client_ip,
    hash_identifier,
    issue_signup_guard,
    normalize_iranian_mobile,
    normalize_login_identifier,
    otp_cooldown_remaining,
    record_login_attempt,
    reserve_signup_sms_slot,
    valid_ip,
    verify_and_consume_signup_guard,
    verify_otp_code,
)


GRADE_VALUES = {str(grade) for grade in range(2, 13)} | {"graduate"}
MAJOR_VALUES = {"math", "experimental", "humanities", "technical"}
MAJOR_GRADES = {"10", "11", "12", "graduate"}
SIGNUP_OTP_SESSION_KEY = "signup_otp_token"
RESET_OTP_SESSION_KEY = "password_reset_otp_token"
_XSS_DANGEROUS_RE = re.compile(r"(<|>|javascript:|vbscript:|data\s*:\s*text/html|on\w+\s*=)", re.IGNORECASE)


def _validate_plain_text(value, field_label: str, max_len: int = 100, required: bool = False) -> str:
    raw = str(value or "")
    cleaned = "".join(ch for ch in raw if ord(ch) >= 32 or ch in "\n\r\t").strip()
    if not cleaned:
        if required:
            raise ValueError(f"{field_label} را وارد کنید.")
        return ""
    if len(cleaned) > max_len:
        raise ValueError(f"{field_label} حداکثر {max_len} کاراکتر است.")
    if _XSS_DANGEROUS_RE.search(cleaned):
        raise ValueError(f"مقدار «{field_label}» شامل کاراکترهای غیرمجاز است.")
    return cleaned


def normalize_digits(value):
    translation = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return str(value or "").translate(translation).strip()


def valid_phone(value, required=True):
    value = normalize_digits(value)
    if not value and not required:
        return value
    return normalize_iranian_mobile(value)


def _json_payload(request):
    try:
        data = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("فرمت درخواست نامعتبر است.") from exc
    if not isinstance(data, dict):
        raise ValueError("اطلاعات ارسالی نامعتبر است.")
    return data


def _validate_strong_password(password: str, password_confirm: str = None, user=None):
    if len(password or "") < 8:
        raise ValueError("رمز عبور باید حداقل ۸ کاراکتر باشد.")
    if password_confirm is not None and password != password_confirm:
        raise ValueError("تکرار رمز عبور با رمز عبور یکسان نیست.")
    if password.isdigit():
        raise ValueError("رمز عبور نمی‌تواند صرفاً عددی باشد؛ از ترکیب حروف و عدد استفاده کنید.")
    try:
        validate_password(password, user=user)
    except DjangoValidationError as exc:
        msg = " ".join(exc.messages)
        if "common" in msg.lower():
            raise ValueError("این رمز عبور بیش از حد ساده و رایج است؛ رمز قوی‌تری انتخاب کنید.") from exc
        if "similar" in msg.lower():
            raise ValueError("رمز عبور نباید مشابه نام یا شماره موبایل شما باشد.") from exc
        if "numeric" in msg.lower():
            raise ValueError("رمز عبور نمی‌تواند صرفاً عددی باشد.") from exc
        raise ValueError("رمز عبور انتخاب‌شده امنیت کافی ندارد؛ رمز قوی‌تری وارد کنید.") from exc


def _active_otp_from_session(request, session_key, model_cls):
    raw_token = request.session.get(session_key)
    if not raw_token:
        return None
    try:
        parsed_token = uuid.UUID(str(raw_token))
    except (ValueError, TypeError):
        request.session.pop(session_key, None)
        return None
    qs = model_cls.objects.filter(token=parsed_token, consumed_at__isnull=True)
    if hasattr(model_cls, "user"):
        qs = qs.select_related("user")
    otp = qs.first()
    if otp is None:
        request.session.pop(session_key, None)
    return otp


def _guard_and_honeypot_check(request, data, now):
    if str(data.get("website", "")).strip():
        return _add_no_cache_headers(JsonResponse({
            "detail": "ارسال فرم نامعتبر تشخیص داده شد. لطفاً صفحه را تازه کنید.",
            "guard": issue_signup_guard(request, now=now),
        }, status=400))
    ok_guard, guard_err = verify_and_consume_signup_guard(request, str(data.get("signup_guard", "")), now=now)
    if not ok_guard:
        return _add_no_cache_headers(JsonResponse({
            "detail": guard_err,
            "guard": issue_signup_guard(request, now=now),
        }, status=400))
    return None


@require_GET
@never_cache
@ensure_csrf_cookie
def issue_auth_guard(request):
    from django.middleware.csrf import get_token
    response = JsonResponse({
        "guard": issue_signup_guard(request),
        "csrfToken": get_token(request),
    })
    return _add_no_cache_headers(response)


@require_POST
@never_cache
@csrf_protect
def start_registration(request):
    now = timezone.now()
    client_ip = get_client_ip(request)
    ip_hash = hash_identifier("ip", client_ip)

    try:
        data = _json_payload(request)
    except ValueError as err:
        return _add_no_cache_headers(JsonResponse({
            "detail": str(err),
            "guard": issue_signup_guard(request, now=now),
        }, status=400))

    guard_err_response = _guard_and_honeypot_check(request, data, now)
    if guard_err_response is not None:
        return guard_err_response

    try:
        full_name = _validate_plain_text(data.get("full_name", ""), "نام و نام خانوادگی", max_len=100, required=True)

        phone = valid_phone(data.get("phone"))

        grade = str(data.get("grade", "")).strip()
        if grade and grade not in GRADE_VALUES:
            raise ValueError("پایه تحصیلی معتبر نیست.")

        major = str(data.get("major", "")).strip()
        if grade in MAJOR_GRADES and major and major not in MAJOR_VALUES:
            raise ValueError("رشته تحصیلی را انتخاب کنید.")
        if grade not in MAJOR_GRADES:
            major = ""

        gender = str(data.get("gender", "")).strip()
        if gender not in {"", "female", "male"}:
            raise ValueError("جنسیت انتخاب‌شده معتبر نیست.")

        national_id = _validate_plain_text(normalize_digits(data.get("national_id", "")), "کد ملی", max_len=20, required=False)

        email = _validate_plain_text(str(data.get("email", "")).strip().lower(), "ایمیل", max_len=100, required=False)
        if email and ("@" not in email or "." not in email):
            raise ValueError("فرمت ایمیل نامعتبر است.")

        parent_phone = valid_phone(data.get("parent_phone"), required=False)
        if phone == parent_phone and parent_phone:
            raise ValueError("شماره دانش‌آموز و والد نباید یکسان باشد.")

        raw_password = str(data.get("password", ""))
        password_confirm = data.get("password_confirm")
        _validate_strong_password(
            raw_password,
            str(password_confirm) if password_confirm is not None else None,
        )
    except ValueError as error:
        return _add_no_cache_headers(JsonResponse({
            "detail": str(error),
            "guard": issue_signup_guard(request, now=now),
        }, status=400))

    if User.objects.filter(phone=phone).exists():
        return _add_no_cache_headers(JsonResponse({
            "detail": "با این شماره موبایل قبلاً حساب ساخته شده است. لطفاً وارد شوید.",
        }, status=409))

    phone_hash = hash_identifier("phone", phone)
    allowed, err_msg, remaining, is_daily, log_entry = reserve_signup_sms_slot(
        ip_hash,
        phone_hash,
        now=now,
        purpose=SignupSMSLog.Purpose.SIGNUP,
        phone=phone,
        ip_address=client_ip,
    )
    if not allowed:
        record_event(request, "auth.otp.rate_limited", "security", "denied", subject=f"phone-ends-{phone[-4:]}", details={"purpose": "signup", "daily": is_daily})
        return _add_no_cache_headers(JsonResponse({
            "detail": err_msg,
            "remaining_seconds": remaining,
            "is_daily_limit": is_daily,
            "guard": issue_signup_guard(request, now=now),
        }, status=429))

    otp_token = uuid.uuid4()
    try:
        _, code_hash = deliver_reserved_otp(log_entry, phone, otp_token)
    except SMSDeliveryError as exc:
        return _add_no_cache_headers(JsonResponse({
            "detail": str(exc),
            "guard": issue_signup_guard(request, now=now),
        }, status=503))

    clean_ip = valid_ip(client_ip) if client_ip and client_ip != "unknown" else None
    expiry_seconds = int(getattr(settings, "SIGNUP_OTP_EXPIRY_SECONDS", 300) or 300)
    cooldown_seconds = int(getattr(settings, "SIGNUP_OTP_COOLDOWN_SECONDS", 120) or 120)

    otp = SignupOTP.objects.create(
        token=otp_token,
        phone=phone,
        code_hash=code_hash,
        full_name=full_name,
        national_id=national_id,
        parent_phone=parent_phone,
        grade=grade,
        major=major,
        gender=gender,
        email=email,
        password_hash=make_password(raw_password),
        ip_hash=ip_hash,
        ip_address=clean_ip,
        last_sent_at=now,
        expires_at=now + timedelta(seconds=expiry_seconds),
    )
    request.session[SIGNUP_OTP_SESSION_KEY] = str(otp.token)
    record_event(request, "auth.otp.sent", "auth", "success", subject=f"phone-ends-{phone[-4:]}", details={"purpose": "signup"})

    return _add_no_cache_headers(JsonResponse({
        "ok": True,
        "detail": f"کد تایید ۶ رقمی به شماره {phone} پیامک شد.",
        "phone": phone,
        "cooldown_seconds": cooldown_seconds,
        "expires_in": expiry_seconds,
    }, status=200))


@require_POST
@never_cache
@csrf_protect
def resend_registration_otp(request):
    now = timezone.now()
    client_ip = get_client_ip(request)
    ip_hash = hash_identifier("ip", client_ip)
    otp = _active_otp_from_session(request, SIGNUP_OTP_SESSION_KEY, SignupOTP)
    if otp is None:
        return _add_no_cache_headers(JsonResponse({
            "detail": "نشست کد تایید یافت نشد یا منقضی شده است. لطفاً دوباره ثبت‌نام را شروع کنید.",
        }, status=404))

    rem = otp_cooldown_remaining(otp, ip_hash, now=now)
    if rem > 0:
        return _add_no_cache_headers(JsonResponse({
            "detail": f"تا پایان ۲ دقیقه ({rem} ثانیه باقی‌مانده) امکان ارسال مجدد کد وجود ندارد.",
            "remaining_seconds": rem,
            "is_daily_limit": False,
        }, status=429))

    phone_hash = hash_identifier("phone", otp.phone)
    allowed, err_msg, remaining, is_daily, log_entry = reserve_signup_sms_slot(
        ip_hash,
        phone_hash,
        now=now,
        purpose=SignupSMSLog.Purpose.SIGNUP,
        phone=otp.phone,
        ip_address=client_ip,
    )
    if not allowed:
        return _add_no_cache_headers(JsonResponse({
            "detail": err_msg,
            "remaining_seconds": remaining,
            "is_daily_limit": is_daily,
        }, status=429))

    try:
        _, code_hash = deliver_reserved_otp(log_entry, otp.phone, otp.token)
    except SMSDeliveryError as exc:
        return _add_no_cache_headers(JsonResponse({"detail": str(exc)}, status=503))

    expiry_seconds = int(getattr(settings, "SIGNUP_OTP_EXPIRY_SECONDS", 300) or 300)
    cooldown_seconds = int(getattr(settings, "SIGNUP_OTP_COOLDOWN_SECONDS", 120) or 120)
    otp.code_hash = code_hash
    otp.attempts = 0
    otp.last_sent_at = now
    otp.expires_at = now + timedelta(seconds=expiry_seconds)
    otp.save(update_fields=["code_hash", "attempts", "last_sent_at", "expires_at"])
    record_event(request, "auth.otp.resent", "auth", "success", subject=f"phone-ends-{otp.phone[-4:]}", details={"purpose": "signup"})

    return _add_no_cache_headers(JsonResponse({
        "ok": True,
        "detail": f"کد تایید جدید به شماره {otp.phone} ارسال شد.",
        "phone": otp.phone,
        "cooldown_seconds": cooldown_seconds,
        "expires_in": expiry_seconds,
    }, status=200))


@require_POST
@never_cache
@csrf_protect
def verify_registration(request):
    now = timezone.now()
    try:
        data = _json_payload(request)
        phone = valid_phone(data.get("phone"))
        code = normalize_digits(data.get("code", ""))
        if not code or len(code) != 6 or not code.isdigit():
            raise ValueError("کد تایید ۶ رقمی را به صورت صحیح وارد کنید.")
    except ValueError as err:
        return _add_no_cache_headers(JsonResponse({"detail": str(err)}, status=400))

    otp = _active_otp_from_session(request, SIGNUP_OTP_SESSION_KEY, SignupOTP)
    if otp is None or otp.phone != phone:
        return _add_no_cache_headers(JsonResponse({
            "detail": "درخواست ثبت‌نام معتبر در این نشست یافت نشد؛ لطفاً دوباره ثبت‌نام را شروع کنید.",
        }, status=404))

    max_attempts = int(getattr(settings, "SIGNUP_OTP_MAX_VERIFY_ATTEMPTS", 10) or 10)

    try:
        with transaction.atomic():
            locked_otp = SignupOTP.objects.select_for_update().filter(
                pk=otp.pk,
                consumed_at__isnull=True,
            ).first()
            if not locked_otp:
                request.session.pop(SIGNUP_OTP_SESSION_KEY, None)
                return _add_no_cache_headers(JsonResponse({
                    "detail": "این کد تایید قبلاً استفاده شده یا منقضی شده است.",
                }, status=404))

            if now > locked_otp.expires_at:
                return _add_no_cache_headers(JsonResponse({
                    "detail": "مدت اعتبار این کد تمام شده است. لطفاً کد جدید دریافت کنید.",
                }, status=400))

            if locked_otp.attempts >= max_attempts:
                return _add_no_cache_headers(JsonResponse({
                    "detail": "تعداد تلاش‌های اشتباه به حد مجاز رسید. لطفاً پس از پایان ۲ دقیقه کد جدید بگیرید.",
                }, status=429))

            if not verify_otp_code(locked_otp.token, locked_otp.phone, code, locked_otp.code_hash):
                locked_otp.attempts += 1
                locked_otp.save(update_fields=["attempts"])
                record_event(request, "auth.otp.verify_failed", "auth", "denied", subject=f"phone-ends-{locked_otp.phone[-4:]}", details={"purpose": "signup", "attempts": locked_otp.attempts})
                if locked_otp.attempts >= max_attempts:
                    return _add_no_cache_headers(JsonResponse({
                        "detail": "کد واردشده نادرست است و تعداد تلاش‌ها تمام شد. لطفاً کد جدید دریافت کنید.",
                    }, status=429))
                rem_tries = max_attempts - locked_otp.attempts
                return _add_no_cache_headers(JsonResponse({
                    "detail": f"کد تایید نادرست است. ({rem_tries} تلاش باقی‌مانده)",
                }, status=400))

            if User.objects.filter(phone=locked_otp.phone).exists():
                return _add_no_cache_headers(JsonResponse({
                    "detail": "با این شماره موبایل قبلاً حساب ساخته شده است. لطفاً وارد شوید.",
                }, status=409))

            user = User(
                phone=locked_otp.phone,
                full_name=locked_otp.full_name,
                national_id=locked_otp.national_id,
                parent_phone=locked_otp.parent_phone,
                grade=locked_otp.grade,
                major=locked_otp.major,
                gender=locked_otp.gender,
                email=locked_otp.email,
                role="student",
                is_active=True,
                password=locked_otp.password_hash,
            )
            user.save()
            locked_otp.consumed_at = now
            locked_otp.save(update_fields=["consumed_at"])
            request.session.pop(SIGNUP_OTP_SESSION_KEY, None)
            request.session.flush()
            auth_login(request, user)
            record_event(
                request,
                "auth.registration.succeeded",
                "users",
                "success",
                subject=f"user:{user.pk}",
                details={"target_user_id": user.pk, "role": user.role},
            )
    except IntegrityError:
        return _add_no_cache_headers(JsonResponse({
            "detail": "با این شماره موبایل قبلاً حساب ساخته شده است.",
        }, status=409))

    from django.middleware.csrf import get_token
    return _add_no_cache_headers(JsonResponse({
        "ok": True,
        "detail": "ثبت‌نام با موفقیت انجام شد و وارد حساب کاربری شدید.",
        "redirect_url": "student.html#profile",
        "csrfToken": get_token(request),
    }, status=201))


def custom_csrf_failure(request, reason=""):
    if request.path.startswith("/api/"):
        response = JsonResponse(
            {"detail": f"اعتبارسنجی امنیتی نشست (CSRF) با خطا مواجه شد. لطفاً صفحه را بازنگری کنید. ({reason})"},
            status=403
        )
        return _add_no_cache_headers(response)
    from django.views.csrf import csrf_failure
    return csrf_failure(request, reason)


@require_GET
@never_cache
@ensure_csrf_cookie
def csrf_token(request):
    from django.middleware.csrf import get_token
    response = JsonResponse({"csrfToken": get_token(request)})
    return _add_no_cache_headers(response)


@require_POST
@never_cache
@ensure_csrf_cookie
@csrf_protect
def login_user(request):
    now = timezone.now()
    client_ip = get_client_ip(request)
    ip_hash = hash_identifier("ip", client_ip)

    try:
        data = json.loads(request.body or b"{}")
        if not isinstance(data, dict):
            raise ValueError("invalid payload")
        raw_identifier = str(data.get("phone") or data.get("identifier") or data.get("username") or "").strip()
        identifier = normalize_digits(raw_identifier)
        password = str(data.get("password", ""))
        if not identifier or not password:
            raise ValueError("شماره موبایل، ایمیل یا رمز عبور الزامی است.")

        if "@" in identifier:
            matched_user = User.objects.filter(email__iexact=identifier).first()
            phone = matched_user.phone if matched_user else identifier
        else:
            matched_user = User.objects.filter(phone__iexact=identifier).first()
            if not matched_user:
                matched_user = User.objects.filter(full_name__iexact=identifier).first()
            if matched_user:
                phone = matched_user.phone
            else:
                try:
                    phone = valid_phone(identifier)
                except ValueError:
                    phone = identifier
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
        record_event(request, "auth.login.invalid_request", "auth", "denied", details={"reason": "invalid_login_payload"})
        return _add_no_cache_headers(JsonResponse({"detail": "نام کاربری، شماره موبایل، ایمیل یا رمز عبور نادرست است."}, status=400))

    norm_ident = normalize_login_identifier(identifier)
    ident_hash = hash_identifier("login_ident", norm_ident)
    is_locked, rem_secs, _ = check_login_lockout(ip_hash, ident_hash, now=now)
    if is_locked:
        record_login_attempt(norm_ident, client_ip, succeeded=False, user=matched_user, blocked_reason="rate_limited", now=now)
        rem_text = format_duration_persian(rem_secs)
        record_event(request, "auth.login.rate_limited", "security", "denied", subject=f"id-ends-{norm_ident[-4:]}")
        return _add_no_cache_headers(JsonResponse({
            "detail": (
                f"تعداد تلاش‌های ورود بیش از حد مجاز (۸ بار در ۲ دقیقه) بوده است. "
                f"تا {rem_text} دیگر امکان تلاش مجدد ندارید؛ در صورت فراموشی از «رمز عبور را فراموش کرده‌اید؟» استفاده کنید."
            ),
            "locked": True,
            "remaining_seconds": rem_secs,
        }, status=429))

    user = authenticate(request, phone=phone, password=password)
    if user is None or not user.is_active:
        locked_now, lock_secs, attempts_left = record_login_attempt(
            norm_ident, client_ip, succeeded=False, user=matched_user, now=now
        )
        masked = phone[-4:] if len(phone) >= 4 else phone
        record_event(request, "auth.login.failed", "auth", "denied", subject=f"id-ends-{masked}", details={"reason": "invalid_credentials"})
        if locked_now:
            rem_text = format_duration_persian(lock_secs)
            return _add_no_cache_headers(JsonResponse({
                "detail": (
                    f"۸ تلاش ناموفق در ۲ دقیقه ثبت شد. تا {rem_text} امکان تلاش مجدد ندارید؛ "
                    "لطفاً از گزینه «رمز عبور را فراموش کرده‌اید؟» استفاده کنید."
                ),
                "locked": True,
                "remaining_seconds": lock_secs,
            }, status=429))
        return _add_no_cache_headers(JsonResponse({
            "detail": "شماره موبایل/ایمیل یا رمز عبور نادرست است.",
            "attempts_left": attempts_left,
        }, status=401))

    record_login_attempt(norm_ident, client_ip, succeeded=True, user=user, now=now)
    request.session.flush()
    auth_login(request, user)
    record_event(request, "auth.login.succeeded", "auth", "success", subject=user.phone, details={"role": user.role})
    request.session.set_expiry(1209600 if data.get("remember") else 0)
    from django.middleware.csrf import get_token
    response = JsonResponse({
        "detail": "ورود موفق بود.",
        "role": user.role,
        "csrfToken": get_token(request),
    })
    return _add_no_cache_headers(response)


@require_POST
@never_cache
@csrf_protect
def password_reset_start(request):
    now = timezone.now()
    client_ip = get_client_ip(request)
    ip_hash = hash_identifier("ip", client_ip)

    try:
        data = _json_payload(request)
    except ValueError as err:
        return _add_no_cache_headers(JsonResponse({
            "detail": str(err),
            "guard": issue_signup_guard(request, now=now),
        }, status=400))

    guard_err_response = _guard_and_honeypot_check(request, data, now)
    if guard_err_response is not None:
        return guard_err_response

    try:
        phone = valid_phone(data.get("phone"))
    except ValueError as err:
        return _add_no_cache_headers(JsonResponse({
            "detail": str(err),
            "guard": issue_signup_guard(request, now=now),
        }, status=400))

    target_user = User.objects.filter(phone=phone, is_active=True).first()
    if target_user is None:
        record_event(
            request,
            "auth.password_reset.unregistered_phone",
            "auth",
            "denied",
            subject=f"phone-ends-{phone[-4:]}",
        )
        return _add_no_cache_headers(JsonResponse({
            "detail": "حساب فعالی با این شماره موبایل پیدا نشد. ابتدا باید در سامانه ثبت‌نام کنید.",
            "guard": issue_signup_guard(request, now=now),
        }, status=404))

    if target_user.is_staff or target_user.is_superuser or target_user.role in {"manager", "admin"}:
        record_event(request, "auth.password_reset.staff_blocked", "security", "denied", subject=f"user:{target_user.pk}")
        return _add_no_cache_headers(JsonResponse({
            "detail": "بازیابی رمز عبور مدیران از طریق پیامک غیرفعال است.",
            "guard": issue_signup_guard(request, now=now),
        }, status=403))

    phone_hash = hash_identifier("phone", phone)
    allowed, err_msg, remaining, is_daily, log_entry = reserve_signup_sms_slot(
        ip_hash,
        phone_hash,
        now=now,
        purpose=SignupSMSLog.Purpose.PASSWORD_RESET,
        phone=phone,
        ip_address=client_ip,
    )
    if not allowed:
        record_event(request, "auth.otp.rate_limited", "security", "denied", subject=f"phone-ends-{phone[-4:]}", details={"purpose": "password_reset", "daily": is_daily})
        return _add_no_cache_headers(JsonResponse({
            "detail": err_msg,
            "remaining_seconds": remaining,
            "is_daily_limit": is_daily,
            "guard": issue_signup_guard(request, now=now),
        }, status=429))

    otp_token = uuid.uuid4()
    try:
        _, code_hash = deliver_reserved_otp(log_entry, phone, otp_token)
    except SMSDeliveryError as exc:
        return _add_no_cache_headers(JsonResponse({
            "detail": str(exc),
            "guard": issue_signup_guard(request, now=now),
        }, status=503))

    clean_ip = valid_ip(client_ip) if client_ip and client_ip != "unknown" else None
    expiry_seconds = int(getattr(settings, "SIGNUP_OTP_EXPIRY_SECONDS", 300) or 300)
    cooldown_seconds = int(getattr(settings, "SIGNUP_OTP_COOLDOWN_SECONDS", 120) or 120)

    reset_otp = PasswordResetOTP.objects.create(
        token=otp_token,
        user=target_user,
        phone=phone,
        code_hash=code_hash,
        ip_hash=ip_hash,
        ip_address=clean_ip,
        last_sent_at=now,
        expires_at=now + timedelta(seconds=expiry_seconds),
    )
    request.session[RESET_OTP_SESSION_KEY] = str(reset_otp.token)
    record_event(request, "auth.password_reset.otp_sent", "auth", "success", subject=f"user:{target_user.pk}")

    return _add_no_cache_headers(JsonResponse({
        "ok": True,
        "detail": f"کد بازیابی ۶ رقمی به شماره {phone} پیامک شد.",
        "phone": phone,
        "cooldown_seconds": cooldown_seconds,
        "expires_in": expiry_seconds,
    }, status=200))


@require_POST
@never_cache
@csrf_protect
def password_reset_resend(request):
    now = timezone.now()
    client_ip = get_client_ip(request)
    ip_hash = hash_identifier("ip", client_ip)
    reset_otp = _active_otp_from_session(request, RESET_OTP_SESSION_KEY, PasswordResetOTP)
    if reset_otp is None or reset_otp.verified_at is not None:
        return _add_no_cache_headers(JsonResponse({
            "detail": "نشست بازیابی رمز یافت نشد یا کد قبلاً تایید شده است.",
        }, status=404))

    rem = otp_cooldown_remaining(reset_otp, ip_hash, now=now)
    if rem > 0:
        return _add_no_cache_headers(JsonResponse({
            "detail": f"تا پایان ۲ دقیقه ({rem} ثانیه باقی‌مانده) امکان ارسال مجدد کد وجود ندارد.",
            "remaining_seconds": rem,
            "is_daily_limit": False,
        }, status=429))

    phone_hash = hash_identifier("phone", reset_otp.phone)
    allowed, err_msg, remaining, is_daily, log_entry = reserve_signup_sms_slot(
        ip_hash,
        phone_hash,
        now=now,
        purpose=SignupSMSLog.Purpose.PASSWORD_RESET,
        phone=reset_otp.phone,
        ip_address=client_ip,
    )
    if not allowed:
        return _add_no_cache_headers(JsonResponse({
            "detail": err_msg,
            "remaining_seconds": remaining,
            "is_daily_limit": is_daily,
        }, status=429))

    try:
        _, code_hash = deliver_reserved_otp(log_entry, reset_otp.phone, reset_otp.token)
    except SMSDeliveryError as exc:
        return _add_no_cache_headers(JsonResponse({"detail": str(exc)}, status=503))

    expiry_seconds = int(getattr(settings, "SIGNUP_OTP_EXPIRY_SECONDS", 300) or 300)
    cooldown_seconds = int(getattr(settings, "SIGNUP_OTP_COOLDOWN_SECONDS", 120) or 120)
    reset_otp.code_hash = code_hash
    reset_otp.attempts = 0
    reset_otp.last_sent_at = now
    reset_otp.expires_at = now + timedelta(seconds=expiry_seconds)
    reset_otp.save(update_fields=["code_hash", "attempts", "last_sent_at", "expires_at"])

    return _add_no_cache_headers(JsonResponse({
        "ok": True,
        "detail": f"کد بازیابی جدید به شماره {reset_otp.phone} ارسال شد.",
        "phone": reset_otp.phone,
        "cooldown_seconds": cooldown_seconds,
        "expires_in": expiry_seconds,
    }, status=200))


@require_POST
@never_cache
@csrf_protect
def password_reset_verify(request):
    now = timezone.now()
    try:
        data = _json_payload(request)
        code = normalize_digits(data.get("code", ""))
        if not code or len(code) != 6 or not code.isdigit():
            raise ValueError("کد تایید ۶ رقمی را وارد کنید.")
    except ValueError as err:
        return _add_no_cache_headers(JsonResponse({"detail": str(err)}, status=400))

    reset_otp = _active_otp_from_session(request, RESET_OTP_SESSION_KEY, PasswordResetOTP)
    if reset_otp is None:
        return _add_no_cache_headers(JsonResponse({
            "detail": "نشست بازیابی رمز یافت نشد یا منقضی شده است.",
        }, status=404))

    max_attempts = int(getattr(settings, "SIGNUP_OTP_MAX_VERIFY_ATTEMPTS", 10) or 10)

    with transaction.atomic():
        locked_otp = (
            PasswordResetOTP.objects.select_for_update()
            .select_related("user")
            .filter(pk=reset_otp.pk, consumed_at__isnull=True)
            .first()
        )
        if not locked_otp:
            request.session.pop(RESET_OTP_SESSION_KEY, None)
            return _add_no_cache_headers(JsonResponse({"detail": "نشست بازیابی رمز معتبر نیست."}, status=404))

        if locked_otp.verified_at is not None and now <= locked_otp.expires_at:
            return _add_no_cache_headers(JsonResponse({"ok": True, "detail": "کد تایید قبلاً بررسی شده است؛ رمز جدید را وارد کنید."}))

        if now > locked_otp.expires_at:
            return _add_no_cache_headers(JsonResponse({"detail": "مدت اعتبار این کد تمام شده است. لطفاً کد جدید بگیرید."}, status=400))

        if locked_otp.attempts >= max_attempts:
            return _add_no_cache_headers(JsonResponse({"detail": "تعداد تلاش‌های اشتباه به حد مجاز رسید. لطفاً کد جدید بگیرید."}, status=429))

        if not verify_otp_code(locked_otp.token, locked_otp.phone, code, locked_otp.code_hash):
            locked_otp.attempts += 1
            locked_otp.save(update_fields=["attempts"])
            if locked_otp.attempts >= max_attempts:
                return _add_no_cache_headers(JsonResponse({"detail": "تعداد تلاش‌های اشتباه تمام شد. لطفاً کد جدید دریافت کنید."}, status=429))
            rem_tries = max_attempts - locked_otp.attempts
            return _add_no_cache_headers(JsonResponse({"detail": f"کد بازیابی واردشده اشتباه است. ({rem_tries} تلاش باقی‌مانده)"}, status=400))

        locked_otp.verified_at = now
        locked_otp.expires_at = now + timedelta(minutes=10)
        locked_otp.save(update_fields=["verified_at", "expires_at"])

    return _add_no_cache_headers(JsonResponse({
        "ok": True,
        "detail": "شماره موبایل تایید شد! اکنون رمز عبور جدید خود را تعیین کنید.",
    }))


@require_POST
@never_cache
@csrf_protect
def password_reset_confirm(request):
    now = timezone.now()
    client_ip = get_client_ip(request)
    ip_hash = hash_identifier("ip", client_ip)

    try:
        data = _json_payload(request)
        new_password = str(data.get("new_password", ""))
        new_password_confirm = str(data.get("new_password_confirm", ""))
    except ValueError as err:
        return _add_no_cache_headers(JsonResponse({"detail": str(err)}, status=400))

    reset_otp = _active_otp_from_session(request, RESET_OTP_SESSION_KEY, PasswordResetOTP)
    if reset_otp is None or reset_otp.verified_at is None or now > reset_otp.expires_at:
        if reset_otp and now > reset_otp.expires_at:
            request.session.pop(RESET_OTP_SESSION_KEY, None)
        return _add_no_cache_headers(JsonResponse({
            "detail": "مهلت تغییر رمز به پایان رسیده یا کد هنوز تایید نشده است. لطفاً دوباره اقدام کنید.",
        }, status=400))

    with transaction.atomic():
        locked_otp = (
            PasswordResetOTP.objects.select_for_update()
            .select_related("user")
            .filter(pk=reset_otp.pk, consumed_at__isnull=True, verified_at__isnull=False)
            .first()
        )
        if not locked_otp or now > locked_otp.expires_at:
            request.session.pop(RESET_OTP_SESSION_KEY, None)
            return _add_no_cache_headers(JsonResponse({"detail": "نشست تغییر رمز منقضی شده است."}, status=400))

        target_user = locked_otp.user
        if target_user.is_staff or target_user.is_superuser or target_user.role in {"manager", "admin"}:
            return _add_no_cache_headers(JsonResponse({"detail": "بازیابی رمز عبور مدیران غیرفعال است."}, status=403))

        try:
            _validate_strong_password(new_password, new_password_confirm, user=target_user)
        except ValueError as err:
            return _add_no_cache_headers(JsonResponse({"detail": str(err)}, status=400))

        target_user.set_password(new_password)
        target_user.save(update_fields=["password"])
        locked_otp.consumed_at = now
        locked_otp.save(update_fields=["consumed_at"])
        clear_login_lockout(locked_otp.phone, ip_hash, now=now)
        request.session.pop(RESET_OTP_SESSION_KEY, None)
        record_event(request, "auth.password_reset.succeeded", "auth", "success", subject=f"user:{target_user.pk}")

    return _add_no_cache_headers(JsonResponse({
        "ok": True,
        "detail": "رمز عبور جدید با موفقیت ثبت شد! اکنون می‌توانید با رمز جدید وارد شوید.",
    }))


@require_GET
@never_cache
def current_user(request):
    if not request.user.is_authenticated or not request.user.is_active:
        response = JsonResponse({"detail": "وارد حساب کاربری شوید."}, status=401)
        return _add_no_cache_headers(response)
    user = request.user
    grade_labels = dict(User.GRADE_CHOICES)
    major_labels = dict(User.MAJOR_CHOICES)
    response = JsonResponse({
        "id": user.id,
        "phone": user.phone,
        "role": user.role,
        "full_name": user.full_name,
        "avatar_url": user.avatar.url if user.avatar else None,
        "email": user.email or "",
        "national_id": user.national_id or "",
        "parent_phone": user.parent_phone or "",
        "grade": user.grade,
        "grade_label": grade_labels.get(user.grade, "تعیین نشده"),
        "major": user.major,
        "major_label": major_labels.get(user.major, "تعیین نشده"),
        "gender": user.gender,
        "gender_label": dict(User.GENDER_CHOICES).get(user.gender, "ثبت نشده"),
    })
    return _add_no_cache_headers(response)


@csrf_protect
@never_cache
def upload_avatar(request):
    import os
    if not request.user.is_authenticated or not request.user.is_active:
        return JsonResponse({"detail": "وارد حساب کاربری شوید."}, status=401)

    if request.method == "DELETE":
        if request.user.avatar:
            try:
                request.user.avatar.delete(save=False)
            except Exception:
                pass
            request.user.avatar = None
            request.user.save(update_fields=["avatar"])
        return JsonResponse({"ok": True, "avatar_url": None, "detail": "تصویر پروفایل حذف شد."})

    if request.method != "POST":
        return JsonResponse({"detail": "متد مجاز نیست."}, status=405)

    file = request.FILES.get("avatar")
    if not file:
        return JsonResponse({"detail": "فایلی برای آپلود انتخاب نشده است."}, status=400)

    # 1. Size validation: max 10MB
    max_size = 10 * 1024 * 1024
    if file.size > max_size:
        return JsonResponse({"detail": "حجم تصویر نباید بیشتر از ۱۰ مگابایت باشد."}, status=400)

    # 2. Format validation: only image formats
    allowed_exts = {".jpg", ".jpeg", ".png", ".webp"}
    file_ext = os.path.splitext(file.name.lower())[1]
    if file_ext not in allowed_exts:
        return JsonResponse({"detail": "فقط فرمت‌های تصویری (JPG, PNG, WEBP) مجاز هستند."}, status=400)

    if file.content_type not in {"image/jpeg", "image/png", "image/webp"}:
        return JsonResponse({"detail": "نوع فایل ارسالی معتبر نیست."}, status=400)

    try:
        from PIL import Image
        img = Image.open(file)
        img.verify()
        file.seek(0)
    except Exception:
        return JsonResponse({"detail": "فایل ارسالی یک تصویر معتبر و سالم نیست."}, status=400)

    if request.user.avatar:
        try:
            request.user.avatar.delete(save=False)
        except Exception:
            pass

    request.user.avatar = file
    request.user.save(update_fields=["avatar"])
    record_event(request, "user.avatar.uploaded", "users", "success", subject=f"user:{request.user.pk}")

    return JsonResponse({
        "ok": True,
        "avatar_url": request.user.avatar.url,
        "detail": "تصویر پروفایل شما با موفقیت ذخیره شد."
    })


@require_POST
@csrf_protect
def update_student_gender(request):
    if not request.user.is_authenticated or not request.user.is_active or request.user.role != "student":
        return JsonResponse({"detail": "فقط دانش‌آموز می‌تواند اطلاعات خودش را ویرایش کند."}, status=403 if request.user.is_authenticated else 401)
    try:
        data = json.loads(request.body or b"{}")
        gender = str(data.get("gender", "")).strip()
    except (ValueError, TypeError, AttributeError):
        return JsonResponse({"detail": "اطلاعات ارسالی معتبر نیست."}, status=400)
    if gender not in {"", "female", "male"}:
        return JsonResponse({"detail": "جنسیت انتخاب‌شده معتبر نیست."}, status=400)
    request.user.gender = gender
    request.user.save(update_fields=["gender"])
    record_event(request, "student.gender.updated", "users", "success", subject=f"user:{request.user.pk}")
    return JsonResponse({"gender": gender, "gender_label": dict(User.GENDER_CHOICES).get(gender, "ثبت نشده")})


@require_POST
@never_cache
@csrf_protect
def update_student_profile(request):
    if not request.user.is_authenticated or not request.user.is_active or request.user.role != "student":
        return JsonResponse({"detail": "فقط دانش‌آموز می‌تواند اطلاعات خودش را ویرایش کند."}, status=403 if request.user.is_authenticated else 401)
    try:
        data = json.loads(request.body or b"{}")
        if not isinstance(data, dict):
            raise ValueError("invalid payload")
    except (ValueError, json.JSONDecodeError):
        return JsonResponse({"detail": "اطلاعات ارسالی نامعتبر است."}, status=400)

    user = request.user
    errors = {}

    if "full_name" in data:
        try:
            user.full_name = _validate_plain_text(data.get("full_name", ""), "نام و نام خانوادگی", max_len=100, required=True)
        except ValueError as err:
            errors["full_name"] = str(err)

    if "grade" in data:
        grade = str(data.get("grade", "")).strip()
        if grade and grade not in GRADE_VALUES:
            errors["grade"] = "پایه تحصیلی معتبر نیست."
        else:
            user.grade = grade
            if grade not in MAJOR_GRADES:
                user.major = ""

    if "major" in data:
        major = str(data.get("major", "")).strip()
        if user.grade in MAJOR_GRADES:
            if major and major not in MAJOR_VALUES:
                errors["major"] = "رشته تحصیلی معتبر نیست."
            else:
                user.major = major
        else:
            user.major = ""

    if "gender" in data:
        gender = str(data.get("gender", "")).strip()
        if gender not in {"", "female", "male"}:
            errors["gender"] = "جنسیت انتخاب‌شده معتبر نیست."
        else:
            user.gender = gender

    if "parent_phone" in data:
        parent_phone = normalize_digits(data.get("parent_phone", ""))
        if parent_phone:
            try:
                valid_phone(parent_phone)
                if parent_phone == user.phone:
                    errors["parent_phone"] = "شماره والد نباید با شماره دانش‌آموز یکسان باشد."
                else:
                    user.parent_phone = parent_phone
            except ValueError as err:
                errors["parent_phone"] = str(err)
        else:
            user.parent_phone = ""

    if "national_id" in data:
        try:
            user.national_id = _validate_plain_text(normalize_digits(data.get("national_id", "")), "کد ملی", max_len=20, required=False)
        except ValueError as err:
            errors["national_id"] = str(err)

    if "email" in data:
        try:
            email = _validate_plain_text(str(data.get("email", "")).strip().lower(), "ایمیل", max_len=100, required=False)
            if email and ("@" not in email or "." not in email):
                errors["email"] = "فرمت ایمیل نامعتبر است."
            else:
                user.email = email
        except ValueError as err:
            errors["email"] = str(err)

    if errors:
        return JsonResponse({"detail": "برخی از اطلاعات وارد شده نامعتبر هستند.", "errors": errors}, status=400)

    user.save()
    record_event(request, "student.profile.updated", "users", "success", subject=f"user:{user.pk}")
    grade_labels = dict(User.GRADE_CHOICES)
    major_labels = dict(User.MAJOR_CHOICES)
    return JsonResponse({
        "ok": True,
        "detail": "اطلاعات پروفایل با موفقیت به‌روزرسانی شد.",
        "user": {
            "id": user.id,
            "phone": user.phone,
            "full_name": user.full_name,
            "grade": user.grade,
            "grade_label": grade_labels.get(user.grade, "تعیین نشده"),
            "major": user.major,
            "major_label": major_labels.get(user.major, "تعیین نشده"),
            "gender": user.gender,
            "gender_label": dict(User.GENDER_CHOICES).get(user.gender, "ثبت نشده"),
            "parent_phone": user.parent_phone,
            "national_id": user.national_id,
            "email": user.email,
        }
    })


@require_GET
@never_cache
def manager_user_list(request):
    if not request.user.is_authenticated or not request.user.is_active:
        return _add_no_cache_headers(JsonResponse({"detail": "وارد حساب کاربری شوید."}, status=401))
    if request.user.role not in {"manager", "admin"}:
        return _add_no_cache_headers(JsonResponse({"detail": "دسترسی مشاهده فهرست کاربران را ندارید."}, status=403))
    role = request.GET.get("role", "")
    if role not in {"student", "consultant"}:
        return _add_no_cache_headers(JsonResponse({"detail": "نوع فهرست معتبر نیست."}, status=400))
    query = request.GET.get("q", "").strip()[:100]
    status_filter = request.GET.get("status", "all").strip().lower()
    users = User.objects.filter(role=role).order_by("-date_joined", "id")
    if query:
        from django.db.models import Q
        users = users.filter(
            Q(full_name__icontains=query)
            | Q(phone__icontains=query)
            | Q(parent_phone__icontains=query)
            | Q(national_id__icontains=query)
            | Q(email__icontains=query)
        )
    grade_labels = dict(User.GRADE_CHOICES)
    major_labels = dict(User.MAJOR_CHOICES)
    gender_labels = dict(User.GENDER_CHOICES)
    users_slice = list(users[:500])
    results = []

    assignment_map = {}
    consultant_student_counts = {}
    unverified_signups = []
    summary = {}

    if role == "student":
        from consultations.models import ConsultationRequest
        from .registration_status import get_student_profile_status, get_unverified_signup_status

        student_ids = [u.id for u in users_slice]
        active_requests = ConsultationRequest.objects.filter(
            student_id__in=student_ids,
            status=ConsultationRequest.Status.APPROVED
        ).select_related("assigned_consultant__user")
        for req in active_requests:
            if req.assigned_consultant and req.assigned_consultant.user:
                assignment_map[req.student_id] = {
                    "assigned_consultant_id": req.assigned_consultant.user_id,
                    "assigned_consultant_name": req.assigned_consultant.user.full_name or req.assigned_consultant.user.phone,
                    "assigned_request_id": req.id,
                }

        registered_phones = set(User.objects.values_list("phone", flat=True))
        otp_qs = SignupOTP.objects.filter(consumed_at__isnull=True).exclude(phone__in=registered_phones).order_by("-created_at", "-id")
        if query:
            from django.db.models import Q
            otp_qs = otp_qs.filter(
                Q(full_name__icontains=query)
                | Q(phone__icontains=query)
                | Q(parent_phone__icontains=query)
                | Q(national_id__icontains=query)
                | Q(email__icontains=query)
            )
        seen_otp_phones = {}
        otp_counts = {}
        for otp in otp_qs[:500]:
            otp_counts[otp.phone] = otp_counts.get(otp.phone, 0) + 1
            if otp.phone not in seen_otp_phones:
                seen_otp_phones[otp.phone] = otp

        for phone_key, otp in seen_otp_phones.items():
            otp_status = get_unverified_signup_status(otp)
            unverified_signups.append({
                "id": f"otp-{otp.id}",
                "otp_id": otp.id,
                "full_name": otp.full_name or "بدون نام",
                "phone": otp.phone,
                "role": "unverified_signup",
                "is_active": False,
                "is_unverified_signup": True,
                "date_joined": otp.created_at.isoformat() if otp.created_at else None,
                "created_at": otp.created_at.isoformat() if otp.created_at else None,
                "expires_at": otp.expires_at.isoformat() if otp.expires_at else None,
                "attempts": otp.attempts,
                "otp_requests_count": otp_counts.get(phone_key, 1),
                "ip_address": otp.ip_address or "",
                "grade": otp.grade,
                "grade_label": grade_labels.get(otp.grade, "ثبت نشده"),
                "major": otp.major,
                "major_label": major_labels.get(otp.major, "ثبت نشده"),
                "gender": otp.gender,
                "gender_label": gender_labels.get(otp.gender, "ثبت نشده"),
                "parent_phone": otp.parent_phone,
                "national_id": otp.national_id,
                "email": otp.email,
                **otp_status,
            })
    elif role == "consultant":
        from consultations.models import ConsultationRequest
        from django.db.models import Count
        consultant_user_ids = [u.id for u in users_slice]
        counts = ConsultationRequest.objects.filter(
            status=ConsultationRequest.Status.APPROVED,
            assigned_consultant__user_id__in=consultant_user_ids
        ).values("assigned_consultant__user_id").annotate(total=Count("id"))
        for c in counts:
            consultant_student_counts[c["assigned_consultant__user_id"]] = c["total"]

    for user in users_slice:
        item = {
            "id": user.id,
            "full_name": user.full_name or "بدون نام",
            "phone": user.phone,
            "role": user.role,
            "is_active": user.is_active,
            "is_unverified_signup": False,
            "date_joined": user.date_joined.isoformat() if user.date_joined else None,
            "last_login": user.last_login.isoformat() if user.last_login else None,
        }
        if role == "student":
            assign_info = assignment_map.get(user.id, {})
            profile_status = get_student_profile_status(user)
            item.update({
                "grade": user.grade,
                "grade_label": grade_labels.get(user.grade, "ثبت نشده"),
                "major": user.major,
                "major_label": major_labels.get(user.major, "ثبت نشده"),
                "gender": user.gender,
                "gender_label": gender_labels.get(user.gender, "ثبت نشده"),
                "parent_phone": user.parent_phone,
                "national_id": user.national_id,
                "email": user.email,
                "assigned_consultant_id": assign_info.get("assigned_consultant_id"),
                "assigned_consultant_name": assign_info.get("assigned_consultant_name"),
                "assigned_request_id": assign_info.get("assigned_request_id"),
                **profile_status,
            })
        elif role == "consultant":
            item["assigned_students_count"] = consultant_student_counts.get(user.id, 0)

        results.append(item)

    if role == "student":
        complete_count = sum(1 for item in results if item.get("registration_status") == "complete")
        incomplete_profile_count = sum(1 for item in results if item.get("registration_status") == "incomplete_profile")
        unverified_otp_count = len(unverified_signups)
        summary = {
            "total_registered": len(results),
            "complete_count": complete_count,
            "incomplete_profile_count": incomplete_profile_count,
            "unverified_otp_count": unverified_otp_count,
            "total_incomplete_count": incomplete_profile_count + unverified_otp_count,
        }
        if status_filter == "complete":
            results = [item for item in results if item.get("registration_status") == "complete"]
            unverified_signups = []
        elif status_filter == "incomplete_profile":
            results = [item for item in results if item.get("registration_status") == "incomplete_profile"]
            unverified_signups = []
        elif status_filter == "unverified_otp":
            results = []
        elif status_filter == "incomplete":
            results = [item for item in results if item.get("registration_status") == "incomplete_profile"]

    payload = {"results": results, "count": len(results)}
    if role == "student":
        payload["unverified_signups"] = unverified_signups
        payload["summary"] = summary
    return _add_no_cache_headers(JsonResponse(payload))


@require_http_methods(["GET", "POST"])
@never_cache
@csrf_exempt
def logout_user(request):
    if request.user.is_authenticated:
        record_event(request, "auth.logout", "auth", "success", subject=request.user.phone)
    auth_logout(request)
    request.session.flush()
    response = JsonResponse({"ok": True, "detail": "خروج انجام شد."})
    response.delete_cookie(
        settings.SESSION_COOKIE_NAME,
        path=getattr(settings, "SESSION_COOKIE_PATH", "/"),
        domain=getattr(settings, "SESSION_COOKIE_DOMAIN", None),
        samesite=getattr(settings, "SESSION_COOKIE_SAMESITE", "Lax"),
    )
    response.delete_cookie(
        getattr(settings, "CSRF_COOKIE_NAME", "csrftoken"),
        path=getattr(settings, "CSRF_COOKIE_PATH", "/"),
        domain=getattr(settings, "CSRF_COOKIE_DOMAIN", None),
        samesite=getattr(settings, "CSRF_COOKIE_SAMESITE", "Lax"),
    )
    return _add_no_cache_headers(response)


@require_POST
@csrf_protect
def change_password(request):
    if not request.user.is_authenticated or not request.user.is_active:
        return JsonResponse({"detail": "وارد حساب کاربری شوید."}, status=401)

    try:
        data = json.loads(request.body or b"{}")
        old_password = str(data.get("old_password", ""))
        new_password = str(data.get("new_password", ""))
        new_password_confirm = str(data.get("new_password_confirm", ""))
    except (ValueError, json.JSONDecodeError):
        return JsonResponse({"detail": "اطلاعات ارسالی نامعتبر است."}, status=400)

    if not old_password:
        return JsonResponse({"detail": "رمز عبور فعلی الزامی است."}, status=400)

    # Brute-force protection: rate limit failed attempts per user
    from django.core.cache import cache
    cache_key = f"pwd_fail_count_{request.user.id}"
    fail_count = cache.get(cache_key, 0)
    if fail_count >= 5:
        record_event(request, "auth.password.rate_limited", "auth", "denied", subject=request.user.phone)
        return JsonResponse({"detail": "به دلیل تلاش‌های ناموفق مکرر، دسترسی تغییر رمز عبور موقتاً مسدود شد. لطفاً ۱۵ دقیقه دیگر تلاش کنید."}, status=429)

    if not request.user.check_password(old_password):
        cache.set(cache_key, fail_count + 1, timeout=900)  # 15 minutes cooldown
        record_event(request, "auth.password.change_failed", "auth", "denied", subject=request.user.phone, details={"reason": "wrong_old_password"})
        remaining = max(0, 5 - (fail_count + 1))
        msg = "رمز عبور فعلی اشتباه است."
        if remaining <= 2:
            msg += f" ({remaining} تلاش دیگر تا قفل موقت حساب)"
        return JsonResponse({"detail": msg}, status=400)

    # Clear fail count on correct old password
    cache.delete(cache_key)

    if len(new_password) < 8:
        return JsonResponse({"detail": "رمز عبور جدید باید حداقل ۸ کاراکتر باشد."}, status=400)

    if new_password == old_password:
        return JsonResponse({"detail": "رمز عبور جدید نمی‌تواند همان رمز عبور قبلی شما باشد."}, status=400)

    if new_password != new_password_confirm:
        return JsonResponse({"detail": "تکرار رمز عبور جدید یکسان نیست."}, status=400)

    if new_password.isdigit():
        return JsonResponse({"detail": "رمز عبور نمی‌تواند صرفاً از ارقام عددی تشکیل شود. لطفاً از ترکیب حروف و ارقام استفاده کنید."}, status=400)

    request.user.set_password(new_password)
    request.user.save(update_fields=["password"])
    auth_login(request, request.user)
    record_event(request, "auth.password.changed", "auth", "success", subject=request.user.phone)
    return JsonResponse({"ok": True, "detail": "رمز عبور با موفقیت تغییر یافت."})



@require_POST
@csrf_protect
def manager_set_user_password(request, user_id):
    if not request.user.is_authenticated or not request.user.is_active:
        return JsonResponse({"detail": "وارد حساب کاربری شوید."}, status=401)
    if request.user.role not in {"manager", "admin"}:
        return JsonResponse({"detail": "دسترسی فقط مخصوص مدیر مجموعه است."}, status=403)

    try:
        target_user = User.objects.get(pk=user_id)
    except User.DoesNotExist:
        return JsonResponse({"detail": "کاربر مورد نظر پیدا نشد."}, status=404)

    if (target_user.role in {"manager", "admin"} or target_user.is_superuser) and not request.user.is_superuser and request.user != target_user:
        return JsonResponse({"detail": "شما مجاز به تغییر رمز عبور این مدیر یا ادمین نیستید."}, status=403)

    try:
        data = json.loads(request.body or b"{}")
        password = str(data.get("password", "")).strip()
    except (ValueError, json.JSONDecodeError):
        return JsonResponse({"detail": "اطلاعات ارسالی نامعتبر است."}, status=400)

    if not password:
        password = f"Paye@{secrets.randbelow(900000) + 100000}"
    elif len(password) < 6:
        return JsonResponse({"detail": "رمز عبور باید حداقل ۶ کاراکتر باشد."}, status=400)

    target_user.set_password(password)
    target_user.save(update_fields=["password"])
    actor_name = request.user.full_name or request.user.phone or "مدیر"
    target_name = target_user.full_name or target_user.phone
    record_event(
        request,
        "manager.user.password_reset",
        "users",
        "success",
        subject=f"user:{target_user.pk}",
        details={
            "phone": target_user.phone,
            "target_name": target_name,
            "actor_name": actor_name,
            "description": f"تنظیم مجدد رمز عبور برای «{target_name}» ({target_user.phone})",
        }
    )
    return JsonResponse({
        "ok": True,
        "detail": f"رمز عبور جدید برای {target_user.full_name or target_user.phone} با موفقیت تنظیم شد.",
        "credentials": {
            "full_name": target_user.full_name or "کاربر",
            "phone": target_user.phone,
            "password": password
        }
    })


@require_POST
@never_cache
@csrf_protect
def manager_create_consultant(request):
    if not request.user.is_authenticated or not request.user.is_active:
        return JsonResponse({"detail": "وارد حساب کاربری شوید."}, status=401)
    if request.user.role not in {"manager", "admin"}:
        return JsonResponse({"detail": "دسترسی فقط مخصوص مدیر مجموعه است."}, status=403)

    try:
        data = _json_payload(request)
        full_name = _validate_plain_text(data.get("full_name", ""), "نام و نام خانوادگی مشاور", max_len=100, required=True)
        raw_phone = str(data.get("phone", "")).strip()
        password = str(data.get("password", "")).strip()
    except ValueError as err:
        return JsonResponse({"detail": str(err)}, status=400)

    try:
        phone = valid_phone(raw_phone)
    except ValueError as err:
        return JsonResponse({"detail": str(err)}, status=400)

    if not password:
        password = phone
    elif len(password) < 4:
        password = phone

    if User.objects.filter(phone=phone).exists():
        return JsonResponse({"detail": "کاربری با این شماره موبایل از قبل در سامانه ثبت شده است."}, status=409)

    from consultations.models import ConsultantProfile, ConsultantPlanPrice, PLAN_CHOICES

    try:
        with transaction.atomic():
            user = User.objects.create_user(
                phone=phone,
                full_name=full_name,
                password=password,
                role="consultant",
                is_active=True
            )
            profile, _ = ConsultantProfile.objects.get_or_create(
                user=user,
                defaults={
                    "application_status": "approved",
                    "available_slots": 50,
                    "bio": f"مشاور آکادمی پایه - {full_name}",
                }
            )
            for plan_key, _ in PLAN_CHOICES:
                ConsultantPlanPrice.objects.get_or_create(
                    consultant=profile,
                    plan=plan_key,
                    defaults={"price_toman": 0}
                )

            actor_name = request.user.full_name or request.user.phone or "مدیر"
            record_event(
                request,
                "manager.consultant.created",
                "users",
                "success",
                subject=f"user:{user.id}",
                details={
                    "phone": user.phone,
                    "name": user.full_name,
                    "actor_name": actor_name,
                    "description": f"ثبت مشاور جدید «{user.full_name}» با شماره {user.phone}",
                }
            )

        return JsonResponse({
            "ok": True,
            "detail": f"مشاور «{user.full_name}» با موفقیت افزوده شد.",
            "consultant": {
                "id": user.id,
                "full_name": user.full_name,
                "phone": user.phone,
                "role": user.role,
                "is_active": user.is_active,
                "date_joined": user.date_joined.isoformat() if user.date_joined else None,
                "assigned_students_count": 0,
            }
        }, status=201)
    except Exception as exc:
        return JsonResponse({"detail": f"خطا در ایجاد مشاور: {str(exc)}"}, status=500)


@require_POST
@csrf_protect
def manager_delete_consultant(request, user_id):
    if not request.user.is_authenticated or not request.user.is_active:
        return JsonResponse({"detail": "وارد حساب کاربری شوید."}, status=401)
    if request.user.role not in {"manager", "admin"}:
        return JsonResponse({"detail": "دسترسی فقط مخصوص مدیر مجموعه است."}, status=403)

    try:
        target_user = User.objects.get(pk=user_id, role="consultant")
    except User.DoesNotExist:
        return JsonResponse({"detail": "مشاور مورد نظر پیدا نشد."}, status=404)

    from consultations.models import (
        ConsultantProfile,
        ConsultationRequest,
        ConsultationPreference,
        ConsultationMessage,
        ConsultantManagerConversation,
    )

    try:
        with transaction.atomic():
            profile = getattr(target_user, "consultation_profile", None)
            if profile:
                # 1. Unassign all students assigned to this consultant
                ConsultationRequest.objects.filter(assigned_consultant=profile).update(
                    assigned_consultant=None,
                    status=ConsultationRequest.Status.REJECTED,
                    decision_note="مشاور از مجموعه حذف شد؛ لطفاً جهت تخصیص مشاور جدید با مدیریت تماس بگیرید."
                )
                # 2. Delete preferences referencing this consultant
                ConsultationPreference.objects.filter(consultant=profile).delete()

            # 3. Clean up messages and staff conversations
            ConsultationMessage.objects.filter(sender=target_user).delete()
            ConsultantManagerConversation.objects.filter(consultant=target_user).delete()

            phone_saved = target_user.phone
            name_saved = target_user.full_name or target_user.phone
            target_user.delete()

            actor_name = request.user.full_name or request.user.phone or "مدیر"
            record_event(
                request,
                "manager.consultant.deleted",
                "users",
                "success",
                subject=f"user:{user_id}",
                details={
                    "phone": phone_saved,
                    "name": name_saved,
                    "actor_name": actor_name,
                    "description": f"حذف مشاور «{name_saved}» ({phone_saved})",
                }
            )

        return JsonResponse({
            "ok": True,
            "detail": f"مشاور «{name_saved}» با موفقیت حذف گردید."
        })
    except Exception as exc:
        return JsonResponse({"detail": f"خطا در حذف مشاور: {str(exc)}"}, status=500)


@require_POST
@never_cache
@csrf_protect
def manager_assign_student(request, student_id):
    if not request.user.is_authenticated or not request.user.is_active:
        return JsonResponse({"detail": "وارد حساب کاربری شوید."}, status=401)
    if request.user.role not in {"manager", "admin"}:
        return JsonResponse({"detail": "دسترسی فقط مخصوص مدیر مجموعه است."}, status=403)

    try:
        student_user = User.objects.get(pk=student_id, role="student")
    except User.DoesNotExist:
        return JsonResponse({"detail": "دانش‌آموز مورد نظر پیدا نشد."}, status=404)

    try:
        data = json.loads(request.body or b"{}")
        consultant_id = data.get("consultant_id")
    except (ValueError, json.JSONDecodeError):
        return JsonResponse({"detail": "اطلاعات ارسالی نامعتبر است."}, status=400)

    from consultations.models import ConsultantProfile, ConsultationRequest

    try:
        with transaction.atomic():
            if consultant_id:
                try:
                    consultant_user = User.objects.get(pk=consultant_id, role="consultant")
                except User.DoesNotExist:
                    return JsonResponse({"detail": "مشاور انتخاب‌شده پیدا نشد."}, status=404)

                profile, _ = ConsultantProfile.objects.get_or_create(
                    user=consultant_user,
                    defaults={"application_status": "approved", "available_slots": 50}
                )

                now = timezone.now()
                existing_req = ConsultationRequest.objects.filter(
                    student=student_user,
                    status__in=(ConsultationRequest.Status.PENDING, ConsultationRequest.Status.APPROVED)
                ).first()

                if existing_req:
                    existing_req.assigned_consultant = profile
                    existing_req.status = ConsultationRequest.Status.APPROVED
                    existing_req.decided_at = now
                    existing_req.decision_note = "تخصیص مستقیم توسط مدیر مجموعه"
                    existing_req.save(update_fields=["assigned_consultant", "status", "decided_at", "decision_note"])
                    req_id = existing_req.id
                else:
                    new_req = ConsultationRequest.objects.create(
                        student=student_user,
                        assigned_consultant=profile,
                        plan="standard",
                        status=ConsultationRequest.Status.APPROVED,
                        decided_at=now,
                        decision_note="تخصیص مستقیم توسط مدیر مجموعه"
                    )
                    req_id = new_req.id

                actor_name = request.user.full_name or request.user.phone or "مدیر"
                s_name = student_user.full_name or student_user.phone
                c_name = consultant_user.full_name or consultant_user.phone
                record_event(
                    request,
                    "manager.student.assigned",
                    "consultation",
                    "success",
                    subject=f"student:{student_id}",
                    details={
                        "student_id": student_id,
                        "student_name": s_name,
                        "consultant_id": consultant_id,
                        "consultant_name": c_name,
                        "actor_name": actor_name,
                        "description": f"تخصیص دانش‌آموز «{s_name}» به مشاور «{c_name}»",
                    }
                )

                return JsonResponse({
                    "ok": True,
                    "detail": f"دانش‌آموز «{student_user.full_name or student_user.phone}» با موفقیت به «{consultant_user.full_name or consultant_user.phone}» اختصاص یافت.",
                    "assignment": {
                        "student_id": student_user.id,
                        "assigned_consultant_id": consultant_user.id,
                        "assigned_consultant_name": consultant_user.full_name or consultant_user.phone,
                        "assigned_request_id": req_id,
                    }
                })
            else:
                ConsultationRequest.objects.filter(
                    student=student_user,
                    status__in=(ConsultationRequest.Status.PENDING, ConsultationRequest.Status.APPROVED)
                ).update(
                    status=ConsultationRequest.Status.REJECTED,
                    decision_note="لغو تخصیص توسط مدیر مجموعه",
                    decided_at=timezone.now()
                )

                actor_name = request.user.full_name or request.user.phone or "مدیر"
                s_name = student_user.full_name or student_user.phone
                record_event(
                    request,
                    "manager.student.unassigned",
                    "consultation",
                    "success",
                    subject=f"student:{student_id}",
                    details={
                        "student_id": student_id,
                        "student_name": s_name,
                        "actor_name": actor_name,
                        "description": f"لغو تخصیص مشاور از دانش‌آموز «{s_name}»",
                    }
                )

                return JsonResponse({
                    "ok": True,
                    "detail": f"تخصیص مشاور برای دانش‌آموز «{student_user.full_name or student_user.phone}» لغو شد.",
                    "assignment": {
                        "student_id": student_user.id,
                        "assigned_consultant_id": None,
                        "assigned_consultant_name": None,
                        "assigned_request_id": None,
                    }
                })
    except Exception as exc:
        return JsonResponse({"detail": f"خطا در تخصیص مشاور: {str(exc)}"}, status=500)


@require_POST
@csrf_protect
def manager_create_student(request):
    if not request.user.is_authenticated or not request.user.is_active:
        return JsonResponse({"detail": "وارد حساب کاربری شوید."}, status=401)
    if request.user.role not in {"manager", "admin"}:
        return JsonResponse({"detail": "دسترسی فقط مخصوص مدیر مجموعه است."}, status=403)

    try:
        data = _json_payload(request)
        full_name = _validate_plain_text(data.get("full_name", ""), "نام و نام خانوادگی دانش‌آموز", max_len=100, required=True)
        raw_phone = str(data.get("phone", "")).strip()
        password = str(data.get("password", "")).strip()
        grade = str(data.get("grade", "")).strip()
        major = str(data.get("major", "")).strip()
        parent_phone = str(data.get("parent_phone", "")).strip()
    except ValueError as err:
        return JsonResponse({"detail": str(err)}, status=400)

    try:
        phone = valid_phone(raw_phone)
    except ValueError as err:
        return JsonResponse({"detail": str(err)}, status=400)

    if not password:
        password = phone
    elif len(password) < 4:
        password = phone

    if User.objects.filter(phone=phone).exists():
        return JsonResponse({"detail": "کاربری با این شماره موبایل از قبل در سامانه ثبت شده است."}, status=409)

    valid_grades = {str(g) for g in range(2, 13)} | {"graduate"}
    valid_majors = {"math", "experimental", "humanities", "technical"}

    if grade and grade not in valid_grades:
        grade = ""
    if major and major not in valid_majors:
        major = ""

    normalized_parent_phone = ""
    if parent_phone:
        try:
            normalized_parent_phone = valid_phone(parent_phone)
        except ValueError:
            normalized_parent_phone = normalize_digits(parent_phone)[:11]

    try:
        with transaction.atomic():
            user = User.objects.create_user(
                phone=phone,
                full_name=full_name,
                password=password,
                role="student",
                grade=grade,
                major=major,
                parent_phone=normalized_parent_phone,
                is_active=True
            )
            actor_name = request.user.full_name or request.user.phone or "مدیر"
            record_event(
                request,
                "manager.student.created",
                "users",
                "success",
                subject=f"user:{user.id}",
                details={
                    "phone": user.phone,
                    "name": user.full_name,
                    "actor_name": actor_name,
                    "description": f"ثبت دانش‌آموز جدید «{user.full_name}» با شماره {user.phone}",
                }
            )

        grade_labels = dict(User.GRADE_CHOICES)
        major_labels = dict(User.MAJOR_CHOICES)

        return JsonResponse({
            "ok": True,
            "detail": f"دانش‌آموز «{user.full_name}» با موفقیت افزوده شد.",
            "student": {
                "id": user.id,
                "full_name": user.full_name,
                "phone": user.phone,
                "role": user.role,
                "grade": user.grade,
                "grade_label": grade_labels.get(user.grade, "ثبت نشده"),
                "major_label": major_labels.get(user.major, ""),
                "parent_phone": user.parent_phone,
                "is_active": user.is_active,
                "date_joined": user.date_joined.isoformat() if user.date_joined else None,
                "assigned_consultant_id": None,
                "assigned_consultant_name": None,
                "assigned_request_id": None,
            }
        }, status=201)
    except Exception as exc:
        return JsonResponse({"detail": f"خطا در ایجاد دانش‌آموز: {str(exc)}"}, status=500)


@require_POST
@csrf_protect
def manager_delete_student(request, user_id):
    if not request.user.is_authenticated or not request.user.is_active:
        return JsonResponse({"detail": "وارد حساب کاربری شوید."}, status=401)
    if request.user.role not in {"manager", "admin"}:
        return JsonResponse({"detail": "دسترسی فقط مخصوص مدیر مجموعه است."}, status=403)

    try:
        target_user = User.objects.get(pk=user_id, role="student")
    except User.DoesNotExist:
        return JsonResponse({"detail": "دانش‌آموز مورد نظر پیدا نشد."}, status=404)

    from consultations.models import (
        ConsultationRequest,
        ConsultationPreference,
        ConsultationMessage,
    )

    try:
        with transaction.atomic():
            # Clean up student consultation requests and messages
            ConsultationMessage.objects.filter(sender=target_user).delete()
            reqs = ConsultationRequest.objects.filter(student=target_user)
            ConsultationPreference.objects.filter(request__in=reqs).delete()
            reqs.delete()

            # Clean up study sessions, timers, reports
            from consultations.study_models import StudyReport, StudyTimer, StudySession
            StudyReport.objects.filter(student=target_user).delete()
            StudyTimer.objects.filter(student=target_user).delete()
            StudySession.objects.filter(student=target_user).delete()

            phone_saved = target_user.phone
            name_saved = target_user.full_name or target_user.phone
            target_user.delete()

            actor_name = request.user.full_name or request.user.phone or "مدیر"
            record_event(
                request,
                "manager.student.deleted",
                "users",
                "success",
                subject=f"user:{user_id}",
                details={
                    "phone": phone_saved,
                    "name": name_saved,
                    "actor_name": actor_name,
                    "description": f"حذف دانش‌آموز «{name_saved}» ({phone_saved})",
                }
            )

        return JsonResponse({
            "ok": True,
            "detail": f"دانش‌آموز «{name_saved}» با موفقیت حذف گردید."
        })
    except Exception as exc:
        return JsonResponse({"detail": f"خطا در حذف دانش‌آموز: {str(exc)}"}, status=500)


@require_GET
@never_cache
def manager_activity_logs(request):
    if not request.user.is_authenticated or not request.user.is_active:
        return JsonResponse({"detail": "وارد حساب کاربری شوید."}, status=401)
    if request.user.role not in {"manager", "admin"}:
        return JsonResponse({"detail": "دسترسی فقط مخصوص مدیر مجموعه است."}, status=403)

    from .models import AuditEvent
    from django.db.models import Q
    from django.utils import timezone

    ACTION_MAP = {
        "manager.consultant.created": "ثبت مشاور جدید",
        "manager.consultant.deleted": "حذف مشاور",
        "manager.student.created": "ثبت دانش‌آموز جدید",
        "manager.student.deleted": "حذف دانش‌آموز",
        "manager.student.assigned": "تخصیص مشاور به دانش‌آموز",
        "manager.student.unassigned": "لغو تخصیص مشاور",
        "manager.user.password_reset": "تغییر رمز عبور کاربر",
        "manager.application.approve": "تأیید متقاضی مشاوره",
        "manager.application.reject": "رد متقاضی مشاوره",
        "auth.login.succeeded": "ورود به سیستم مدیریت",
        "auth.logout": "خروج از سیستم",
        "auth.password.changed": "تغییر رمز عبور مدیر",
    }

    # Fetch recent manager actions or auth actions by managers
    qs = AuditEvent.objects.select_related("actor").filter(
        Q(action__startswith="manager.") | 
        Q(actor__role__in=["manager", "admin"])
    ).order_by("-created_at", "-id")[:60]

    now = timezone.now()
    results = []
    for ev in qs:
        actor = ev.actor
        actor_name = (
            getattr(actor, "full_name", "") or 
            getattr(actor, "phone", "") or 
            ev.details.get("actor_name") or 
            "مدیر مجموعه"
        )
        actor_phone = getattr(actor, "phone", "")
        actor_role = getattr(actor, "role", "manager")

        action_title = ACTION_MAP.get(ev.action, ev.action)
        desc = ev.details.get("description", "")
        if not desc:
            if ev.action == "manager.consultant.created":
                desc = f"ثبت مشاور جدید «{ev.details.get('name', '')}»"
            elif ev.action == "manager.consultant.deleted":
                desc = f"حذف مشاور «{ev.details.get('name', '')}»"
            elif ev.action == "manager.student.created":
                desc = f"ثبت دانش‌آموز جدید «{ev.details.get('name', '')}»"
            elif ev.action == "manager.student.deleted":
                desc = f"حذف دانش‌آموز «{ev.details.get('name', '')}»"
            elif ev.action == "manager.student.assigned":
                desc = f"تخصیص دانش‌آموز «{ev.details.get('student_name', '')}» به مشاور «{ev.details.get('consultant_name', '')}»"
            elif ev.action == "manager.student.unassigned":
                desc = f"لغو تخصیص مشاور از دانش‌آموز «{ev.details.get('student_name', '')}»"
            elif ev.action == "manager.user.password_reset":
                desc = f"تنظیم مجدد رمز عبور برای «{ev.details.get('target_name', ev.details.get('phone', ''))}»"
            elif ev.action == "auth.login.succeeded":
                desc = f"ورود موفق مدیر «{actor_name}» به پنل مدیریت"
            elif ev.action == "auth.logout":
                desc = f"خروج مدیر «{actor_name}» از پنل مدیریت"
            elif ev.action == "auth.password.changed":
                desc = f"تغییر رمز عبور حساب توسط «{actor_name}»"
            else:
                desc = ev.action

        diff = now - ev.created_at
        seconds = int(diff.total_seconds())
        if seconds < 60:
            time_ago = "همین الان"
        elif seconds < 3600:
            time_ago = f"{seconds // 60} دقیقه پیش"
        elif seconds < 86400:
            time_ago = f"{seconds // 3600} ساعت پیش"
        else:
            time_ago = f"{seconds // 86400} روز پیش"

        results.append({
            "id": ev.id,
            "created_at": ev.created_at.isoformat(),
            "actor_id": getattr(actor, "id", None),
            "actor_name": actor_name,
            "actor_phone": actor_phone,
            "actor_role": actor_role,
            "action": ev.action,
            "action_title": action_title,
            "outcome": ev.outcome,
            "description": desc,
            "time_ago": time_ago,
            "ip_address": ev.ip_address or "",
            "details": ev.details,
        })

    return _add_no_cache_headers(JsonResponse({
        "results": results,
        "count": len(results),
        "last_updated": now.isoformat(),
    }))



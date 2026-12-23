from datetime import date, timedelta
from html import escape
import json
import logging
import os
import urllib.error
import urllib.request
import uuid
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.cache import cache
from django.db.models import Count, Max, Q
from django.utils import timezone

from accounts.models import User
from consultations.models import ConsultantProfile, ConsultationRequest
from consultations.pdf_export import (
    WEEKDAY_NAMES,
    format_duration_persian,
    format_jalali_day,
    generate_study_report_pdf,
    generate_weekly_plan_pdf,
    to_persian_digits,
)
from consultations.study_models import (
    StudyReport,
    StudyReportFeedback,
    StudySession,
    TelegramReportLog,
)

logger = logging.getLogger(__name__)

TEHRAN = ZoneInfo("Asia/Tehran")
PERSIAN_DIGITS_MAP = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

BOT_STATE_TTL_SECONDS = 300
BOT_LOGIN_MAX_FAILS = 5
BOT_LOGIN_LOCK_SECONDS = 600
STUDENTS_PAGE_SIZE = 8


def _tehran_today() -> date:
    return timezone.localtime(timezone.now(), TEHRAN).date()


def _saturday_of(d: date) -> date:
    return d - timedelta(days=(d.weekday() + 2) % 7)


def _normalize_identifier(raw: str) -> str:
    txt = str(raw or "").strip().translate(PERSIAN_DIGITS_MAP)
    compact = txt.replace(" ", "").replace("-", "")
    if compact.startswith("+98") and len(compact) == 13 and compact[3:].isdigit():
        return "0" + compact[3:]
    if compact.startswith("98") and len(compact) == 12 and compact[2:].isdigit():
        return "0" + compact[2:]
    if compact.startswith("9") and len(compact) == 10 and compact.isdigit():
        return "0" + compact
    return txt


def _audit_telegram_event(action: str, outcome: str, *, actor=None, subject: str = "", details=None):
    try:
        from accounts.models import AuditEvent
        AuditEvent.objects.create(
            actor=actor,
            category="auth",
            action=action[:80],
            outcome=outcome,
            subject=str(subject or "")[:100],
            details=details or {},
        )
    except Exception as exc:
        logger.debug("Unable to write Telegram audit event: %s", exc)


def _state_key(chat_id: int | str) -> str:
    return f"tg_bot_state:{chat_id}"


def _get_state(chat_id: int | str) -> dict | None:
    return cache.get(_state_key(chat_id))


def _set_state(chat_id: int | str, data: dict, timeout: int = BOT_STATE_TTL_SECONDS):
    cache.set(_state_key(chat_id), data, timeout=timeout)


def _clear_state(chat_id: int | str):
    cache.delete(_state_key(chat_id))


def _login_fail_keys(chat_id: int | str, identifier: str) -> tuple[str, str]:
    safe_id = str(identifier or "").strip().lower()[:64]
    return f"tg_login_fail_chat:{chat_id}", f"tg_login_fail_user:{safe_id}"


def _is_login_locked(chat_id: int | str, identifier: str = "") -> bool:
    chat_key, user_key = _login_fail_keys(chat_id, identifier)
    if (cache.get(chat_key) or 0) >= BOT_LOGIN_MAX_FAILS:
        return True
    if identifier and (cache.get(user_key) or 0) >= BOT_LOGIN_MAX_FAILS:
        return True
    return False


def _record_login_failure(chat_id: int | str, identifier: str):
    chat_key, user_key = _login_fail_keys(chat_id, identifier)
    chat_fails = (cache.get(chat_key) or 0) + 1
    cache.set(chat_key, chat_fails, timeout=BOT_LOGIN_LOCK_SECONDS)
    if identifier:
        user_fails = (cache.get(user_key) or 0) + 1
        cache.set(user_key, user_fails, timeout=BOT_LOGIN_LOCK_SECONDS)


def _clear_login_failures(chat_id: int | str, identifier: str):
    chat_key, user_key = _login_fail_keys(chat_id, identifier)
    cache.delete(chat_key)
    if identifier:
        cache.delete(user_key)


def get_bot_token() -> str:
    return getattr(settings, "TELEGRAM_BOT_TOKEN", "").strip()


def get_bot_username() -> str:
    return getattr(settings, "TELEGRAM_BOT_USERNAME", "").strip()


def _build_opener():
    proxy = getattr(settings, "TELEGRAM_PROXY", "").strip() or os.getenv("TELEGRAM_PROXY", "").strip()
    if proxy:
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


def call_telegram_api(method: str, payload: dict = None, timeout: int = 25) -> dict:
    token = get_bot_token()
    if not token:
        logger.warning("Telegram Bot Token is not configured.")
        return {"ok": False, "description": "TELEGRAM_BOT_TOKEN not configured."}

    # Ensure socket timeout exceeds long-polling wait duration
    if payload and "timeout" in payload:
        try:
            timeout = max(timeout, int(payload["timeout"]) + 15)
        except (ValueError, TypeError):
            pass

    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "AcademyBot/1.0"},
    )
    opener = _build_opener()

    try:
        with opener.open(req, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            return json.loads(body)
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        logger.error("Telegram API HTTPError %s on %s: %s", e.code, method, err_body)
        try:
            return json.loads(err_body)
        except Exception:
            return {"ok": False, "description": f"HTTP {e.code}: {err_body}"}
    except Exception as exc:
        logger.error("Telegram API Exception on %s: %s", method, exc)
        return {"ok": False, "description": str(exc)}


def call_telegram_multipart(method: str, fields: dict, files: dict, timeout: int = 40) -> dict:
    """Send multipart/form-data (e.g. PDF via sendDocument) using stdlib urllib."""
    token = get_bot_token()
    if not token:
        logger.warning("Telegram Bot Token is not configured.")
        return {"ok": False, "description": "TELEGRAM_BOT_TOKEN not configured."}

    boundary = f"----PayehBoundary{uuid.uuid4().hex}"
    chunks: list[bytes] = []

    for name, value in (fields or {}).items():
        if value is None:
            continue
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        chunks.append(str(value).encode("utf-8"))
        chunks.append(b"\r\n")

    for field_name, file_spec in (files or {}).items():
        filename, content, content_type = file_spec
        safe_name = str(filename or "document.pdf").replace('"', "").replace("\r", "").replace("\n", "")
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_name}"\r\n'.encode("utf-8")
        )
        chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
        chunks.append(content)
        chunks.append(b"\r\n")

    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(chunks)

    url = f"https://api.telegram.org/bot{token}/{method}"
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
            "User-Agent": "AcademyBot/1.0",
        },
    )
    opener = _build_opener()

    try:
        with opener.open(req, timeout=timeout) as response:
            resp_body = response.read().decode("utf-8")
            return json.loads(resp_body)
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        logger.error("Telegram Multipart HTTPError %s on %s: %s", e.code, method, err_body)
        try:
            return json.loads(err_body)
        except Exception:
            return {"ok": False, "description": f"HTTP {e.code}: {err_body}"}
    except Exception as exc:
        logger.error("Telegram Multipart Exception on %s: %s", method, exc)
        return {"ok": False, "description": str(exc)}


def download_telegram_voice_file(file_id: str) -> str | None:
    token = get_bot_token()
    if not token or not file_id:
        return None
    try:
        res = call_telegram_api("getFile", {"file_id": file_id})
        if not res.get("ok"):
            logger.error("Failed getFile from telegram: %s", res)
            return None
        file_path = res["result"].get("file_path")
        if not file_path:
            return None

        file_url = f"https://api.telegram.org/file/bot{token}/{file_path}"
        ext = os.path.splitext(file_path)[1] or ".ogg"
        filename = f"voice_{uuid.uuid4().hex[:12]}{ext}"
        rel_path = os.path.join("study_feedbacks", "voices", filename)
        abs_path = os.path.join(settings.MEDIA_ROOT, rel_path)
        os.makedirs(os.path.dirname(abs_path), exist_ok=True)

        opener = _build_opener()
        with opener.open(file_url, timeout=30) as resp:
            content = resp.read()
            with open(abs_path, "wb") as f:
                f.write(content)

        return rel_path
    except Exception as e:
        logger.error("Error downloading voice file from Telegram: %s", e)
        return None


def send_telegram_message(
    chat_id: int | str,
    text: str,
    parse_mode: str = "HTML",
    reply_to_message_id: int = None,
    reply_markup: dict = None,
) -> dict:
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }
    if reply_to_message_id:
        payload["reply_to_message_id"] = reply_to_message_id
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return call_telegram_api("sendMessage", payload)


def edit_telegram_message(
    chat_id: int | str,
    message_id: int,
    text: str,
    parse_mode: str = "HTML",
    reply_markup: dict = None,
) -> dict:
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return call_telegram_api("editMessageText", payload)


def delete_telegram_message(chat_id: int | str, message_id: int) -> dict:
    return call_telegram_api("deleteMessage", {"chat_id": chat_id, "message_id": message_id}, timeout=10)


def answer_callback_query(callback_query_id: str, text: str = "", show_alert: bool = False) -> dict:
    payload = {"callback_query_id": callback_query_id}
    if text:
        payload["text"] = text[:190]
    if show_alert:
        payload["show_alert"] = True
    return call_telegram_api("answerCallbackQuery", payload, timeout=10)


def send_telegram_document(
    chat_id: int | str,
    filename: str,
    file_bytes: bytes,
    *,
    caption: str = "",
    parse_mode: str = "HTML",
    reply_markup: dict = None,
    reply_to_message_id: int = None,
) -> dict:
    fields = {"chat_id": str(chat_id)}
    if caption:
        fields["caption"] = caption[:1000]
        fields["parse_mode"] = parse_mode
    if reply_to_message_id:
        fields["reply_to_message_id"] = str(reply_to_message_id)
    if reply_markup:
        fields["reply_markup"] = json.dumps(reply_markup)
    return call_telegram_multipart(
        "sendDocument",
        fields=fields,
        files={"document": (filename, file_bytes, "application/pdf")},
        timeout=45,
    )


def _get_linked_consultant(chat_id: int | str):
    profile = (
        ConsultantProfile.objects.filter(
            telegram_chat_id=chat_id,
            user__role="consultant",
            user__is_active=True,
        )
        .select_related("user")
        .first()
    )
    return profile


def _link_consultant_chat(profile: ConsultantProfile, chat_id: int | str, phone_override: str = ""):
    ConsultantProfile.objects.filter(telegram_chat_id=chat_id).exclude(pk=profile.pk).update(
        telegram_chat_id=None,
        telegram_connected_at=None,
    )
    profile.telegram_chat_id = chat_id
    profile.telegram_connected_at = timezone.now()
    profile.telegram_link_token = None
    update_fields = ["telegram_chat_id", "telegram_connected_at", "telegram_link_token"]
    if phone_override:
        profile.telegram_phone = phone_override[:20]
        update_fields.append("telegram_phone")
    profile.save(update_fields=tuple(update_fields))


def _consultant_students_qs(consultant_user: User):
    assigned_ids = set(
        ConsultationRequest.objects.filter(
            assigned_consultant__user=consultant_user,
            status=ConsultationRequest.Status.APPROVED,
        ).values_list("student_id", flat=True)
    )
    session_ids = set(
        StudySession.objects.filter(consultant=consultant_user).values_list("student_id", flat=True)
    )
    report_ids = set(
        StudyReport.objects.filter(consultant=consultant_user).values_list("student_id", flat=True)
    )
    all_ids = assigned_ids | session_ids | report_ids
    if not all_ids:
        return User.objects.none()
    return User.objects.filter(id__in=all_ids, role="student").order_by("full_name", "phone", "id")


def _get_authorized_student(consultant_user: User, student_id: int):
    return _consultant_students_qs(consultant_user).filter(pk=student_id).first()


def _main_menu_markup() -> dict:
    return {
        "inline_keyboard": [
            [{"text": "👥 دانش‌آموزان من", "callback_data": "students:0"}],
            [{"text": "📊 گزارش‌های ۷ روز اخیر", "callback_data": "recent_reps"}],
            [
                {"text": "🔐 وضعیت حساب", "callback_data": "account_info"},
                {"text": "🚪 خروج از حساب", "callback_data": "logout_confirm"},
            ],
        ]
    }


def _unauth_markup() -> dict:
    return {
        "inline_keyboard": [
            [{"text": "🔐 ورود مشاور با نام کاربری و رمز عبور", "callback_data": "start_login"}],
        ]
    }


def _main_menu_text(consultant_user: User) -> str:
    name = escape(consultant_user.full_name or consultant_user.phone or "همکار گرامی")
    count = _consultant_students_qs(consultant_user).count()
    return (
        f"👋 <b>سلام {name} عزیز</b>\n\n"
        f"شما با موفقیت وارد پنل ربات مشاور آکادمی پایه شده‌اید. ✅\n"
        f"👥 تعداد دانش‌آموزان شما: <b>{to_persian_digits(count)}</b> نفر\n\n"
        "از منوی زیر می‌توانید:\n"
        "• لیست دانش‌آموزان را ببینید\n"
        "• <b>گزارش کار</b> و فایل <b>PDF گزارش</b> هر دانش‌آموز را دریافت کنید\n"
        "• فایل <b>PDF رنگی برنامه زمانی هفتگی</b> هر دانش‌آموز را همین‌جا دانلود کنید\n"
        "• با <b>Reply</b> روی هر گزارش، بازخورد متنی یا صوتی ثبت کنید"
    )


def _send_or_edit_menu(chat_id: int | str, text: str, reply_markup: dict, message_id: int = None):
    if message_id:
        res = edit_telegram_message(chat_id, message_id, text, reply_markup=reply_markup)
        if res.get("ok"):
            return res
    return send_telegram_message(chat_id, text, reply_markup=reply_markup)


def _show_students_list(chat_id: int | str, consultant_user: User, page: int = 0, message_id: int = None):
    qs = list(_consultant_students_qs(consultant_user))
    if not qs:
        _send_or_edit_menu(
            chat_id,
            "👥 هنوز دانش‌آموزی به حساب شما تخصیص داده نشده است.",
            {"inline_keyboard": [[{"text": "🔙 منوی اصلی", "callback_data": "menu"}]]},
            message_id=message_id,
        )
        return

    total = len(qs)
    max_page = max(0, (total - 1) // STUDENTS_PAGE_SIZE)
    page = max(0, min(page, max_page))
    chunk = qs[page * STUDENTS_PAGE_SIZE : (page + 1) * STUDENTS_PAGE_SIZE]

    grade_labels = dict(User.GRADE_CHOICES)
    rows = []
    for stu in chunk:
        label = (stu.full_name or stu.phone or f"دانش‌آموز #{stu.id}").strip()
        if stu.grade:
            label += f" ({grade_labels.get(stu.grade, stu.grade)})"
        rows.append([{"text": f"👤 {label}"[:55], "callback_data": f"stu:{stu.id}"}])

    nav = []
    if page > 0:
        nav.append({"text": "⬅️ قبلی", "callback_data": f"students:{page - 1}"})
    if page < max_page:
        nav.append({"text": "بعدی ➡️", "callback_data": f"students:{page + 1}"})
    if nav:
        rows.append(nav)
    rows.append([{"text": "🔙 منوی اصلی", "callback_data": "menu"}])

    txt = (
        f"👥 <b>لیست دانش‌آموزان شما</b> ({to_persian_digits(total)} نفر)\n"
        f"صفحه {to_persian_digits(page + 1)} از {to_persian_digits(max_page + 1)}\n\n"
        "برای دریافت گزارش کار یا PDF برنامه زمانی، روی نام دانش‌آموز بزنید:"
    )
    _send_or_edit_menu(chat_id, txt, {"inline_keyboard": rows}, message_id=message_id)


def _show_recent_reports_students(chat_id: int | str, consultant_user: User, message_id: int = None):
    since = _tehran_today() - timedelta(days=6)
    stu_ids = _consultant_students_qs(consultant_user).values_list("id", flat=True)
    agg = (
        StudyReport.objects.filter(student_id__in=stu_ids, study_date__gte=since)
        .values("student_id", "student__full_name", "student__phone")
        .annotate(last_date=Max("study_date"), cnt=Count("id"))
        .order_by("-last_date", "-cnt")[:15]
    )
    rows = []
    for item in agg:
        name = (item["student__full_name"] or item["student__phone"] or "دانش‌آموز").strip()
        ld = item["last_date"]
        ld_txt = format_jalali_day(ld) if ld else ""
        btn = f"📊 {name} · {to_persian_digits(item['cnt'])} مورد ({ld_txt})"
        rows.append([{"text": btn[:58], "callback_data": f"rep_7d:{item['student_id']}"}])

    rows.append([{"text": "👥 همه دانش‌آموزان", "callback_data": "students:0"}])
    rows.append([{"text": "🔙 منوی اصلی", "callback_data": "menu"}])

    if not agg:
        txt = "📊 در ۷ روز اخیر هیچ گزارش مطالعه‌ای از دانش‌آموزان شما ثبت نشده است."
    else:
        txt = "📊 <b>دانش‌آموزان دارای گزارش در ۷ روز اخیر</b>\nروی هر مورد بزنید تا خلاصه و فایل PDF ارسال شود:"
    _send_or_edit_menu(chat_id, txt, {"inline_keyboard": rows}, message_id=message_id)


def _show_student_card(chat_id: int | str, consultant_user: User, student: User, message_id: int = None):
    grade_labels = dict(User.GRADE_CHOICES)
    major_labels = dict(User.MAJOR_CHOICES)
    name = escape(student.full_name or "دانش‌آموز")
    phone = escape(student.phone or "—")
    grade_str = grade_labels.get(student.grade, "ثبت نشده")
    major_str = major_labels.get(student.major, "ثبت نشده")

    rep_agg = StudyReport.objects.filter(student=student).aggregate(cnt=Count("id"), last_date=Max("study_date"))
    rep_cnt = rep_agg["cnt"] or 0
    last_date = rep_agg["last_date"]
    last_date_txt = format_jalali_day(last_date, with_year=True) if last_date else "ثبت نشده"

    sessions_cnt = StudySession.objects.filter(student=student, consultant=consultant_user).count()

    txt = (
        f"👤 <b>پرونده دانش‌آموز: {name}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📞 شماره: <code>{phone}</code>\n"
        f"🎓 پایه و رشته: {escape(grade_str)} · {escape(major_str)}\n"
        f"📊 تعداد کل گزارش‌ها: <b>{to_persian_digits(rep_cnt)}</b> (آخرین: {escape(last_date_txt)})\n"
        f"📅 تعداد دروس در برنامه: <b>{to_persian_digits(sessions_cnt)}</b>"
    )
    markup = {
        "inline_keyboard": [
            [{"text": "📊 گزارش کار (متن + PDF)", "callback_data": f"rep_menu:{student.id}"}],
            [{"text": "📅 دریافت PDF برنامه هفتگی", "callback_data": f"plan_menu:{student.id}"}],
            [{"text": "🔙 بازگشت به لیست دانش‌آموزان", "callback_data": "students:0"}],
        ]
    }
    _send_or_edit_menu(chat_id, txt, markup, message_id=message_id)


def _show_report_menu(chat_id: int | str, student: User, message_id: int = None):
    name = escape(student.full_name or student.phone or "دانش‌آموز")
    txt = f"📊 <b>دریافت گزارش کار برای {name}</b>\nبازه مورد نظر را انتخاب کنید:"
    markup = {
        "inline_keyboard": [
            [{"text": "🕒 آخرین روز دارای گزارش (متن + PDF)", "callback_data": f"rep_last:{student.id}"}],
            [
                {"text": "📅 ۷ روز اخیر (PDF)", "callback_data": f"rep_7d:{student.id}"},
                {"text": "🗓 ۳۰ روز اخیر (PDF)", "callback_data": f"rep_30d:{student.id}"},
            ],
            [{"text": "🔎 انتخاب تاریخ خاص", "callback_data": f"rep_dates:{student.id}"}],
            [{"text": "🔙 بازگشت به دانش‌آموز", "callback_data": f"stu:{student.id}"}],
        ]
    }
    _send_or_edit_menu(chat_id, txt, markup, message_id=message_id)


def _show_report_dates_menu(chat_id: int | str, student: User, message_id: int = None):
    dates = list(
        StudyReport.objects.filter(student=student)
        .values_list("study_date", flat=True)
        .distinct()
        .order_by("-study_date")[:8]
    )
    rows = []
    for d in dates:
        wd = WEEKDAY_NAMES[(d.weekday() + 2) % 7]
        label = f"📅 {wd} · {format_jalali_day(d, with_year=True)}"
        rows.append([{"text": label, "callback_data": f"rep_day:{student.id}:{d.isoformat()}"}])
    rows.append([{"text": "🔙 بازگشت", "callback_data": f"rep_menu:{student.id}"}])

    name = escape(student.full_name or student.phone or "دانش‌آموز")
    txt = (
        f"🔎 <b>تاریخ‌های دارای گزارش برای {name}:</b>"
        if dates
        else f"📭 هنوز گزارشی برای <b>{name}</b> ثبت نشده است."
    )
    _send_or_edit_menu(chat_id, txt, {"inline_keyboard": rows}, message_id=message_id)


def _show_plan_weeks_menu(chat_id: int | str, consultant_user: User, student: User, message_id: int = None):
    today = _tehran_today()
    this_sat = _saturday_of(today)
    candidates = [this_sat, this_sat + timedelta(days=7), this_sat - timedelta(days=7)]
    db_weeks = list(
        StudySession.objects.filter(
            student=student,
            consultant=consultant_user,
            week_start_date__isnull=False,
        )
        .values_list("week_start_date", flat=True)
        .distinct()
        .order_by("-week_start_date")[:4]
    )
    seen = set()
    ordered_weeks = []
    for w in candidates + db_weeks:
        w_sat = _saturday_of(w)
        if w_sat not in seen:
            seen.add(w_sat)
            ordered_weeks.append(w_sat)

    rows = []
    for w_sat in ordered_weeks[:6]:
        if w_sat == this_sat:
            tag = "هفته جاری"
            cnt = StudySession.objects.filter(
                student=student,
                consultant=consultant_user,
            ).filter(Q(week_start_date=w_sat) | Q(week_start_date__isnull=True)).count()
        elif w_sat == this_sat + timedelta(days=7):
            tag = "هفته آینده"
            cnt = StudySession.objects.filter(student=student, consultant=consultant_user, week_start_date=w_sat).count()
        elif w_sat == this_sat - timedelta(days=7):
            tag = "هفته گذشته"
            cnt = StudySession.objects.filter(student=student, consultant=consultant_user, week_start_date=w_sat).count()
        else:
            tag = "آرشیو"
            cnt = StudySession.objects.filter(student=student, consultant=consultant_user, week_start_date=w_sat).count()

        label = f"📄 {tag}: {format_jalali_day(w_sat)} ({to_persian_digits(cnt)} درس)"
        rows.append([{"text": label[:60], "callback_data": f"plan_pdf:{student.id}:{w_sat.isoformat()}"}])

    rows.append([{"text": "🔙 بازگشت به دانش‌آموز", "callback_data": f"stu:{student.id}"}])
    name = escape(student.full_name or student.phone or "دانش‌آموز")
    txt = f"📅 <b>انتخاب هفته برای PDF برنامه زمانی {name}:</b>\nفایل PDF افقی و رنگی برنامه بلافاصله ارسال می‌شود."
    _send_or_edit_menu(chat_id, txt, {"inline_keyboard": rows}, message_id=message_id)


def format_daily_study_report_html(student: User, study_date, reports_list) -> str:
    grade_labels = dict(User.GRADE_CHOICES)
    major_labels = dict(User.MAJOR_CHOICES)

    student_name = escape(student.full_name or "دانش‌آموز")
    student_phone = escape(student.phone or "—")
    grade_str = escape(grade_labels.get(student.grade, "ثبت نشده"))
    major_str = escape(major_labels.get(student.major, "ثبت نشده"))
    jalali_str = format_jalali_day(study_date, with_year=True) if isinstance(study_date, date) else str(study_date)

    total_minutes = sum(int(r.minutes or 0) for r in reports_list)
    total_tests = sum(int(r.test_count or 0) for r in reports_list)

    lines = [
        "📊 <b>گزارش مطالعه روزانه دانش‌آموز</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"👤 <b>دانش‌آموز:</b> {student_name}",
        f"📞 <b>شماره تماس:</b> <code>{student_phone}</code>",
        f"🎓 <b>پایه و رشته:</b> {grade_str} · {major_str}",
        f"📅 <b>تاریخ مطالعه:</b> {escape(jalali_str)} ({study_date})",
        "",
        f"⏱ <b>مجموع ساعت مطالعه:</b> {escape(format_duration_persian(total_minutes))} (<b>{to_persian_digits(total_minutes)} دقیقه</b>)",
        f"📝 <b>مجموع تست‌های انجام‌شده:</b> {to_persian_digits(total_tests)}",
        "",
        "📚 <b>ریز دروس مطالعه‌شده:</b>",
    ]

    for idx, r in enumerate(reports_list, 1):
        subj = escape(r.subject or "درس")
        topic = f" — {escape(r.topic)}" if getattr(r, "topic", "") else ""
        manual_tag = " <i>(اصلاح دستی)</i>" if (r.manual_edits or 0) > 0 else ""
        lines.append(
            f"{to_persian_digits(idx)}. ▫️ <b>{subj}</b>{topic}: "
            f"{to_persian_digits(r.minutes)} دقیقه · {to_persian_digits(r.test_count)} تست{manual_tag}"
        )
        if r.notes:
            lines.append(f"   📝 یادداشت: <i>{escape(r.notes)}</i>")

    lines.extend([
        "━━━━━━━━━━━━━━━━━━━━",
        "💬 <b>ثبت بازخورد مشاوره:</b>",
        "برای ارسال بازخورد متنی یا صوتی، روی همین پیام (یا فایل PDF) <b>Reply</b> بزنید تا در پنل دانش‌آموز ثبت شود.",
    ])

    return "\n".join(lines)


def _send_study_report_bundle(
    chat_id: int | str,
    consultant_user: User,
    student_user: User,
    reports_list: list,
    *,
    single_date: date | None = None,
    period_label: str = "",
) -> tuple[bool, str]:
    if not reports_list:
        send_telegram_message(
            chat_id,
            f"📭 هیچ گزارش مطالعه‌ای برای <b>{escape(student_user.full_name or student_user.phone or 'دانش‌آموز')}</b> یافت نشد.",
            reply_markup={"inline_keyboard": [[{"text": "🔙 بازگشت", "callback_data": f"stu:{student_user.id}"}]]},
        )
        return False, "گزارشی یافت نشد."

    consultant_name = consultant_user.full_name or consultant_user.phone or ""
    sent_msg_id = None

    if single_date:
        msg_html = format_daily_study_report_html(student_user, single_date, reports_list)
        res = send_telegram_message(chat_id=chat_id, text=msg_html)
        if not res.get("ok"):
            return False, res.get("description", "خطا در ارسال پیام گزارش")
        sent_msg_id = res["result"]["message_id"]
        TelegramReportLog.objects.create(
            consultant=consultant_user,
            student=student_user,
            study_date=single_date,
            telegram_message_id=sent_msg_id,
        )
        feedbacks = list(
            StudyReportFeedback.objects.filter(student=student_user, study_date=single_date).order_by("created_at")
        )
        filename = f"study-report-{student_user.id}-{single_date.isoformat()}.pdf"
        caption = (
            f"📎 فایل PDF گزارش کار <b>{escape(student_user.full_name or 'دانش‌آموز')}</b>\n"
            f"📅 {escape(format_jalali_day(single_date, with_year=True))}"
        )
    else:
        total_minutes = sum(int(r.minutes or 0) for r in reports_list)
        total_tests = sum(int(r.test_count or 0) for r in reports_list)
        dates = sorted({r.study_date for r in reports_list})
        feedbacks = list(
            StudyReportFeedback.objects.filter(
                student=student_user,
                study_date__gte=dates[0],
                study_date__lte=dates[-1],
            ).order_by("study_date", "created_at")
        )
        filename = f"study-report-{student_user.id}-{dates[0].isoformat()}_to_{dates[-1].isoformat()}.pdf"
        caption = (
            f"📊 <b>گزارش کار {escape(student_user.full_name or 'دانش‌آموز')}</b>\n"
            f"🗓 بازه: {escape(period_label)}\n"
            f"⏱ مجموع مطالعه: <b>{escape(format_duration_persian(total_minutes))}</b>\n"
            f"📝 مجموع تست: <b>{to_persian_digits(total_tests)}</b> تست · "
            f"{to_persian_digits(len(reports_list))} رکورد در {to_persian_digits(len(dates))} روز"
        )

    pdf_bytes = generate_study_report_pdf(
        student=student_user,
        consultant_name=consultant_name,
        reports=reports_list,
        period_label=period_label,
        feedbacks=feedbacks,
    )
    doc_res = send_telegram_document(
        chat_id=chat_id,
        filename=filename,
        file_bytes=pdf_bytes,
        caption=caption,
        reply_to_message_id=sent_msg_id,
        reply_markup={
            "inline_keyboard": [
                [{"text": "📅 دریافت PDF برنامه هفتگی", "callback_data": f"plan_menu:{student_user.id}"}],
                [{"text": "🔙 پرونده دانش‌آموز", "callback_data": f"stu:{student_user.id}"}],
            ]
        },
    )
    if doc_res.get("ok"):
        doc_msg_id = doc_res["result"]["message_id"]
        log_date = single_date or max(r.study_date for r in reports_list)
        TelegramReportLog.objects.create(
            consultant=consultant_user,
            student=student_user,
            study_date=log_date,
            telegram_message_id=doc_msg_id,
        )
        return True, str(sent_msg_id or doc_msg_id)
    logger.warning("Failed sending study report PDF to chat %s: %s", chat_id, doc_res.get("description"))
    if sent_msg_id:
        return True, str(sent_msg_id)
    return False, doc_res.get("description", "خطا در ارسال فایل PDF گزارش")


def send_student_daily_report_to_consultant(consultant_user: User, student_user: User, study_date, reports_list) -> tuple[bool, str]:
    profile = ConsultantProfile.objects.filter(user=consultant_user).first()
    if not profile or not profile.telegram_chat_id:
        return False, "تلگرام مشاور متصل نیست."
    if not reports_list:
        return False, "گزارشی برای ارسال وجود ندارد."
    return _send_study_report_bundle(
        chat_id=profile.telegram_chat_id,
        consultant_user=consultant_user,
        student_user=student_user,
        reports_list=list(reports_list),
        single_date=study_date,
    )


def _show_exam_selector_for_pdf(chat_id: int | str, student_user: User, ws_date: date, message_id: int = None):
    name = escape(student_user.full_name or student_user.phone or "دانش‌آموز")
    ws_iso = _saturday_of(ws_date).isoformat()
    txt = (
        f"🎯 <b>انتخاب آزمون آزمایشی برای {name}</b>\n\n"
        "لطفاً مشخص کنید این دانش‌آموز در کدام آزمون آزمایشی شرکت می‌کند تا "
        "<b>برنامه راهبردی</b> و <b>نمودار تحلیل</b> روی صفحه دوم PDF برنامه هفتگی درج شود:"
    )
    markup = {
        "inline_keyboard": [
            [
                {"text": "🟢 قلم‌چی (kanoon.ir)", "callback_data": f"set_exam:{student_user.id}:{ws_iso}:kanoon"},
                {"text": "🔵 ماز (biomaze.ir)", "callback_data": f"set_exam:{student_user.id}:{ws_iso}:maze"},
            ],
            [{"text": "🟣 هر دو آزمون (قلم‌چی + ماز)", "callback_data": f"set_exam:{student_user.id}:{ws_iso}:both"}],
            [{"text": "⚪ بدون آزمون آزمایشی", "callback_data": f"set_exam:{student_user.id}:{ws_iso}:none"}],
            [{"text": "🔙 بازگشت به انتخاب هفته", "callback_data": f"plan_menu:{student_user.id}"}],
        ]
    }
    _send_or_edit_menu(chat_id, txt, markup, message_id=message_id)


def _send_weekly_plan_pdf_to_chat(
    chat_id: int | str,
    consultant_user: User,
    student_user: User,
    ws_date: date,
    exam_type: str = "",
):
    from .exam_plans import EXAM_LABELS

    today = _tehran_today()
    this_sat = _saturday_of(today)
    ws_sat = _saturday_of(ws_date)
    qs = StudySession.objects.filter(student=student_user, consultant=consultant_user)
    if ws_sat == this_sat:
        qs = qs.filter(Q(week_start_date=ws_sat) | Q(week_start_date__isnull=True))
    else:
        qs = qs.filter(week_start_date=ws_sat)
    sessions = list(qs.order_by("weekday", "start_time", "id"))

    effective_exam = (exam_type or student_user.target_exam or "").strip().lower()
    consultant_name = consultant_user.full_name or consultant_user.phone or ""
    pdf_bytes = generate_weekly_plan_pdf(
        student=student_user,
        consultant_name=consultant_name,
        week_start=ws_sat,
        sessions=sessions,
        exam_type=effective_exam,
    )
    total_minutes = sum(int(s.planned_minutes or 0) for s in sessions)
    total_tests = sum(
        0 if (s.mode == "written" and not (s.written_count or 0)) else int(s.test_count or 0)
        for s in sessions
    )
    total_written = sum(
        int(s.test_count or 0) if (s.mode == "written" and not (s.written_count or 0)) else int(s.written_count or 0)
        for s in sessions
    )
    exam_label = EXAM_LABELS.get(effective_exam, "—")
    week_end = ws_sat + timedelta(days=6)
    caption = (
        f"📅 <b>برنامه زمانی هفتگی + نمودار تحلیل {escape(student_user.full_name or 'دانش‌آموز')}</b>\n"
        f"🗓 شنبه {escape(format_jalali_day(ws_sat))} تا جمعه {escape(format_jalali_day(week_end, with_year=True))}\n"
        f"⏱ مجموع مطالعه: <b>{escape(format_duration_persian(total_minutes))}</b> · دروس: <b>{to_persian_digits(len(sessions))}</b>\n"
        f"📝 تستی: <b>{to_persian_digits(total_tests)}</b> · تشریحی: <b>{to_persian_digits(total_written)}</b>\n"
        f"🎯 آزمون: <b>{escape(exam_label)}</b>"
    )
    if not sessions:
        caption += "\n<i>(هنوز درسی برای این هفته ثبت نشده است)</i>"

    filename = f"weekly-plan-{student_user.id}-{ws_sat.isoformat()}.pdf"
    res = send_telegram_document(
        chat_id=chat_id,
        filename=filename,
        file_bytes=pdf_bytes,
        caption=caption,
        reply_markup={
            "inline_keyboard": [
                [{"text": "🎯 تغییر آزمون آزمایشی", "callback_data": f"ask_exam:{student_user.id}:{ws_sat.isoformat()}"}],
                [{"text": "📊 گزارش کار این دانش‌آموز", "callback_data": f"rep_menu:{student_user.id}"}],
                [{"text": "🔙 پرونده دانش‌آموز", "callback_data": f"stu:{student_user.id}"}],
            ]
        },
    )
    return res


def _handle_callback_query(callback_query: dict) -> dict:
    cq_id = callback_query.get("id", "")
    data = (callback_query.get("data") or "").strip()
    msg = callback_query.get("message") or {}
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    message_id = msg.get("message_id")

    if not chat_id:
        return {"status": "ignored", "reason": "No chat_id in callback"}

    if data == "start_login":
        if _is_login_locked(chat_id):
            answer_callback_query(cq_id, "تعداد تلاش‌های ناموفق زیاد بود. لطفاً چند دقیقه دیگر تلاش کنید.", show_alert=True)
            return {"status": "login_locked"}
        _set_state(chat_id, {"step": "await_username"})
        answer_callback_query(cq_id)
        send_telegram_message(
            chat_id,
            "🔐 <b>ورود مشاور به ربات آکادمی پایه</b>\n\n"
            "لطفاً <b>نام کاربری یا شماره موبایل</b> حساب مشاور خود را ارسال کنید:\n"
            "<i>(برای انصراف دستور /cancel را بفرستید)</i>",
        )
        return {"status": "await_username"}

    profile = _get_linked_consultant(chat_id)
    if not profile:
        answer_callback_query(cq_id, "لطفاً ابتدا وارد حساب مشاور خود شوید.", show_alert=True)
        send_telegram_message(
            chat_id,
            "🔒 برای دسترسی به این بخش، لطفاً ابتدا با نام کاربری و رمز عبور مشاور وارد شوید.",
            reply_markup=_unauth_markup(),
        )
        return {"status": "unauthorized_callback"}

    consultant_user = profile.user

    if data == "menu":
        answer_callback_query(cq_id)
        _send_or_edit_menu(chat_id, _main_menu_text(consultant_user), _main_menu_markup(), message_id=message_id)
        return {"status": "menu_shown"}

    if data == "account_info":
        answer_callback_query(cq_id)
        conn_at = (
            timezone.localtime(profile.telegram_connected_at, TEHRAN).strftime("%Y/%m/%d - %H:%M")
            if profile.telegram_connected_at
            else "—"
        )
        txt = (
            "🔐 <b>اطلاعات حساب متصل</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 نام: <b>{escape(consultant_user.full_name or '—')}</b>\n"
            f"📞 نام کاربری/شماره: <code>{escape(consultant_user.phone or '—')}</code>\n"
            f"🔗 زمان اتصال: {escape(conn_at)}\n"
            f"👥 دانش‌آموزان فعال: <b>{to_persian_digits(_consultant_students_qs(consultant_user).count())}</b>"
        )
        _send_or_edit_menu(
            chat_id,
            txt,
            {
                "inline_keyboard": [
                    [{"text": "🚪 خروج از حساب", "callback_data": "logout_confirm"}],
                    [{"text": "🔙 منوی اصلی", "callback_data": "menu"}],
                ]
            },
            message_id=message_id,
        )
        return {"status": "account_info"}

    if data == "logout_confirm":
        answer_callback_query(cq_id)
        _send_or_edit_menu(
            chat_id,
            "آیا مطمئن هستید می‌خواهید از حساب مشاور خود در این ربات خارج شوید؟",
            {
                "inline_keyboard": [
                    [{"text": "✅ بله، خارج شو", "callback_data": "logout_do"}],
                    [{"text": "انصراف", "callback_data": "menu"}],
                ]
            },
            message_id=message_id,
        )
        return {"status": "logout_confirm"}

    if data == "logout_do":
        _clear_state(chat_id)
        profile.telegram_chat_id = None
        profile.telegram_connected_at = None
        profile.save(update_fields=("telegram_chat_id", "telegram_connected_at"))
        _audit_telegram_event("auth.telegram.logout", "success", actor=consultant_user, subject=consultant_user.phone)
        answer_callback_query(cq_id, "با موفقیت خارج شدید.")
        _send_or_edit_menu(
            chat_id,
            "🚪 شما با موفقیت از حساب مشاور در ربات خارج شدید.\nبرای ورود مجدد از دکمه زیر استفاده کنید.",
            _unauth_markup(),
            message_id=message_id,
        )
        return {"status": "logged_out"}

    if data.startswith("students:"):
        try:
            page = int(data.split(":", 1)[1])
        except ValueError:
            page = 0
        answer_callback_query(cq_id)
        _show_students_list(chat_id, consultant_user, page=page, message_id=message_id)
        return {"status": "students_list", "page": page}

    if data == "recent_reps":
        answer_callback_query(cq_id)
        _show_recent_reports_students(chat_id, consultant_user, message_id=message_id)
        return {"status": "recent_reports"}

    if data.startswith("stu:"):
        try:
            sid = int(data.split(":", 1)[1])
        except ValueError:
            answer_callback_query(cq_id, "شناسه نامعتبر است.", show_alert=True)
            return {"status": "invalid_student_id"}
        student = _get_authorized_student(consultant_user, sid)
        if not student:
            answer_callback_query(cq_id, "دسترسی به این دانش‌آموز ندارید.", show_alert=True)
            return {"status": "forbidden_student"}
        answer_callback_query(cq_id)
        _show_student_card(chat_id, consultant_user, student, message_id=message_id)
        return {"status": "student_card", "student_id": student.id}

    if data.startswith("rep_menu:"):
        sid = int(data.split(":", 1)[1]) if data.split(":", 1)[1].isdigit() else 0
        student = _get_authorized_student(consultant_user, sid)
        if not student:
            answer_callback_query(cq_id, "دسترسی به این دانش‌آموز ندارید.", show_alert=True)
            return {"status": "forbidden_student"}
        answer_callback_query(cq_id)
        _show_report_menu(chat_id, student, message_id=message_id)
        return {"status": "report_menu", "student_id": student.id}

    if data.startswith("rep_dates:"):
        sid = int(data.split(":", 1)[1]) if data.split(":", 1)[1].isdigit() else 0
        student = _get_authorized_student(consultant_user, sid)
        if not student:
            answer_callback_query(cq_id, "دسترسی به این دانش‌آموز ندارید.", show_alert=True)
            return {"status": "forbidden_student"}
        answer_callback_query(cq_id)
        _show_report_dates_menu(chat_id, student, message_id=message_id)
        return {"status": "report_dates", "student_id": student.id}

    if data.startswith("rep_last:"):
        sid = int(data.split(":", 1)[1]) if data.split(":", 1)[1].isdigit() else 0
        student = _get_authorized_student(consultant_user, sid)
        if not student:
            answer_callback_query(cq_id, "دسترسی به این دانش‌آموز ندارید.", show_alert=True)
            return {"status": "forbidden_student"}
        last_date = (
            StudyReport.objects.filter(student=student)
            .order_by("-study_date")
            .values_list("study_date", flat=True)
            .first()
        )
        answer_callback_query(cq_id, "در حال آماده‌سازی گزارش و PDF…")
        if not last_date:
            _send_study_report_bundle(chat_id, consultant_user, student, [])
            return {"status": "no_reports", "student_id": student.id}
        reports = list(StudyReport.objects.filter(student=student, study_date=last_date).order_by("id"))
        ok, _ = _send_study_report_bundle(chat_id, consultant_user, student, reports, single_date=last_date)
        return {"status": "report_last_sent" if ok else "report_send_failed", "student_id": student.id}

    if data.startswith("rep_7d:") or data.startswith("rep_30d:"):
        is_7d = data.startswith("rep_7d:")
        days = 7 if is_7d else 30
        sid_str = data.split(":", 1)[1]
        sid = int(sid_str) if sid_str.isdigit() else 0
        student = _get_authorized_student(consultant_user, sid)
        if not student:
            answer_callback_query(cq_id, "دسترسی به این دانش‌آموز ندارید.", show_alert=True)
            return {"status": "forbidden_student"}
        today = _tehran_today()
        since = today - timedelta(days=days - 1)
        reports = list(
            StudyReport.objects.filter(student=student, study_date__gte=since, study_date__lte=today)
            .order_by("-study_date", "id")
        )
        answer_callback_query(cq_id, "در حال تولید PDF گزارش…")
        period = f"{to_persian_digits(days)} روز اخیر ({format_jalali_day(since)} تا {format_jalali_day(today, with_year=True)})"
        ok, _ = _send_study_report_bundle(chat_id, consultant_user, student, reports, period_label=period)
        return {"status": f"report_{days}d_sent" if ok else "report_send_failed", "student_id": student.id}

    if data.startswith("rep_day:"):
        parts = data.split(":")
        if len(parts) != 3 or not parts[1].isdigit():
            answer_callback_query(cq_id, "درخواست نامعتبر است.", show_alert=True)
            return {"status": "invalid_rep_day"}
        student = _get_authorized_student(consultant_user, int(parts[1]))
        if not student:
            answer_callback_query(cq_id, "دسترسی به این دانش‌آموز ندارید.", show_alert=True)
            return {"status": "forbidden_student"}
        try:
            target_date = date.fromisoformat(parts[2])
        except ValueError:
            answer_callback_query(cq_id, "تاریخ نامعتبر است.", show_alert=True)
            return {"status": "invalid_date"}
        reports = list(StudyReport.objects.filter(student=student, study_date=target_date).order_by("id"))
        answer_callback_query(cq_id, "در حال ارسال گزارش و PDF…")
        ok, _ = _send_study_report_bundle(chat_id, consultant_user, student, reports, single_date=target_date)
        return {"status": "report_day_sent" if ok else "report_send_failed", "student_id": student.id}

    if data.startswith("plan_menu:"):
        sid = int(data.split(":", 1)[1]) if data.split(":", 1)[1].isdigit() else 0
        student = _get_authorized_student(consultant_user, sid)
        if not student:
            answer_callback_query(cq_id, "دسترسی به این دانش‌آموز ندارید.", show_alert=True)
            return {"status": "forbidden_student"}
        answer_callback_query(cq_id)
        _show_plan_weeks_menu(chat_id, consultant_user, student, message_id=message_id)
        return {"status": "plan_menu", "student_id": student.id}

    if data.startswith("ask_exam:"):
        parts = data.split(":")
        if len(parts) != 3 or not parts[1].isdigit():
            answer_callback_query(cq_id, "درخواست نامعتبر است.", show_alert=True)
            return {"status": "invalid_ask_exam"}
        student = _get_authorized_student(consultant_user, int(parts[1]))
        if not student:
            answer_callback_query(cq_id, "دسترسی به این دانش‌آموز ندارید.", show_alert=True)
            return {"status": "forbidden_student"}
        try:
            ws_date = date.fromisoformat(parts[2])
        except ValueError:
            answer_callback_query(cq_id, "تاریخ نامعتبر است.", show_alert=True)
            return {"status": "invalid_date"}
        answer_callback_query(cq_id)
        _show_exam_selector_for_pdf(chat_id, student, ws_date)
        return {"status": "exam_asked", "student_id": student.id}

    if data.startswith("set_exam:"):
        from .exam_plans import VALID_EXAM_CODES
        parts = data.split(":")
        if len(parts) != 4 or not parts[1].isdigit() or parts[3] not in VALID_EXAM_CODES:
            answer_callback_query(cq_id, "انتخاب آزمون نامعتبر است.", show_alert=True)
            return {"status": "invalid_set_exam"}
        student = _get_authorized_student(consultant_user, int(parts[1]))
        if not student:
            answer_callback_query(cq_id, "دسترسی به این دانش‌آموز ندارید.", show_alert=True)
            return {"status": "forbidden_student"}
        try:
            ws_date = date.fromisoformat(parts[2])
        except ValueError:
            answer_callback_query(cq_id, "تاریخ نامعتبر است.", show_alert=True)
            return {"status": "invalid_date"}
        chosen_exam = parts[3]
        student.target_exam = chosen_exam
        student.save(update_fields=("target_exam",))
        answer_callback_query(cq_id, "آزمون ثبت شد؛ در حال ساخت PDF…")
        res = _send_weekly_plan_pdf_to_chat(chat_id, consultant_user, student, ws_date, exam_type=chosen_exam)
        return {"status": "plan_pdf_sent" if res.get("ok") else "plan_pdf_failed", "student_id": student.id, "exam": chosen_exam}

    if data.startswith("plan_pdf:"):
        parts = data.split(":")
        if len(parts) != 3 or not parts[1].isdigit():
            answer_callback_query(cq_id, "درخواست نامعتبر است.", show_alert=True)
            return {"status": "invalid_plan_pdf"}
        student = _get_authorized_student(consultant_user, int(parts[1]))
        if not student:
            answer_callback_query(cq_id, "دسترسی به این دانش‌آموز ندارید.", show_alert=True)
            return {"status": "forbidden_student"}
        try:
            ws_date = date.fromisoformat(parts[2])
        except ValueError:
            answer_callback_query(cq_id, "تاریخ شروع هفته نامعتبر است.", show_alert=True)
            return {"status": "invalid_date"}
        if not (student.target_exam or "").strip():
            answer_callback_query(cq_id, "ابتدا آزمون آزمایشی دانش‌آموز را انتخاب کنید.")
            _show_exam_selector_for_pdf(chat_id, student, ws_date, message_id=message_id)
            return {"status": "exam_asked", "student_id": student.id}
        answer_callback_query(cq_id, "در حال ساخت PDF برنامه و تحلیل…")
        res = _send_weekly_plan_pdf_to_chat(chat_id, consultant_user, student, ws_date)
        return {"status": "plan_pdf_sent" if res.get("ok") else "plan_pdf_failed", "student_id": student.id}

    answer_callback_query(cq_id)
    return {"status": "unknown_callback"}


def _handle_login_state_message(chat_id: int | str, msg_id: int | None, text: str, state: dict) -> dict:
    step = state.get("step")
    if step == "await_username":
        norm_id = _normalize_identifier(text)
        if not norm_id or len(norm_id) > 64:
            send_telegram_message(chat_id, "⚠️ نام کاربری یا شماره موبایل معتبر نیست. لطفاً دوباره وارد کنید:")
            return {"status": "invalid_username"}
        if _is_login_locked(chat_id, norm_id):
            _clear_state(chat_id)
            send_telegram_message(
                chat_id,
                "⛔ به دلیل تلاش‌های ناموفق متعدد، ورود موقتاً به مدت ۱۰ دقیقه محدود شده است.",
                reply_markup=_unauth_markup(),
            )
            return {"status": "login_locked"}
        _set_state(chat_id, {"step": "await_password", "identifier": norm_id})
        send_telegram_message(
            chat_id,
            "🔑 لطفاً <b>رمز عبور</b> حساب مشاور خود را ارسال کنید:\n"
            "<i>(برای امنیت، پیام رمز عبور شما بلافاصله پس از بررسی حذف خواهد شد. برای انصراف: /cancel)</i>",
        )
        return {"status": "await_password"}

    if step == "await_password":
        identifier = state.get("identifier", "")
        password = text
        # Immediately erase password message from chat for security
        if msg_id:
            delete_telegram_message(chat_id, msg_id)

        _clear_state(chat_id)
        if _is_login_locked(chat_id, identifier):
            send_telegram_message(
                chat_id,
                "⛔ به دلیل تلاش‌های ناموفق متعدد، ورود موقتاً به مدت ۱۰ دقیقه محدود شده است.",
                reply_markup=_unauth_markup(),
            )
            return {"status": "login_locked"}

        user = (
            User.objects.filter(Q(phone=identifier) | Q(phone__iexact=identifier), role="consultant", is_active=True)
            .first()
        )
        if not user or not user.check_password(password):
            _record_login_failure(chat_id, identifier)
            _audit_telegram_event(
                "auth.telegram.login_failed",
                "denied",
                subject=identifier,
                details={"chat_id": chat_id},
            )
            send_telegram_message(
                chat_id,
                "❌ نام کاربری/شماره موبایل یا رمز عبور اشتباه است (یا حساب شما دسترسی مشاور فعال ندارد).\n"
                "لطفاً دوباره تلاش کنید:",
                reply_markup=_unauth_markup(),
            )
            return {"status": "login_failed"}

        _clear_login_failures(chat_id, identifier)
        profile, _ = ConsultantProfile.objects.get_or_create(user=user)
        _link_consultant_chat(profile, chat_id)
        _audit_telegram_event(
            "auth.telegram.login_success",
            "success",
            actor=user,
            subject=user.phone,
            details={"chat_id": chat_id},
        )
        send_telegram_message(chat_id, _main_menu_text(user), reply_markup=_main_menu_markup())
        return {"status": "login_success", "consultant_id": user.id}

    _clear_state(chat_id)
    return {"status": "state_reset"}


def process_telegram_update(update: dict) -> dict:
    # Handle inline keyboard clicks
    if "callback_query" in update:
        return _handle_callback_query(update["callback_query"])

    if "message" not in update:
        return {"status": "ignored", "reason": "No message field"}

    msg = update["message"]
    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    msg_id = msg.get("message_id")
    text = (msg.get("text") or "").strip()

    if not chat_id:
        return {"status": "ignored", "reason": "No chat_id"}

    # Global cancel command
    if text.lower().startswith("/cancel"):
        _clear_state(chat_id)
        profile = _get_linked_consultant(chat_id)
        if profile:
            send_telegram_message(chat_id, "عملیات لغو شد.", reply_markup=_main_menu_markup())
        else:
            send_telegram_message(chat_id, "عملیات ورود لغو شد.", reply_markup=_unauth_markup())
        return {"status": "cancelled"}

    # Case 1: /start (with optional deep-link token)
    if text.startswith("/start"):
        _clear_state(chat_id)
        parts = text.split(maxsplit=1)
        if len(parts) > 1:
            token = parts[1].strip()
            profile = (
                ConsultantProfile.objects.filter(
                    telegram_link_token=token,
                    user__role="consultant",
                    user__is_active=True,
                )
                .select_related("user")
                .first()
            )
            if profile:
                _link_consultant_chat(profile, chat_id)
                _audit_telegram_event(
                    "auth.telegram.deeplink_linked",
                    "success",
                    actor=profile.user,
                    subject=profile.user.phone,
                    details={"chat_id": chat_id},
                )
                send_telegram_message(chat_id, _main_menu_text(profile.user), reply_markup=_main_menu_markup())
                return {"status": "linked", "consultant_id": profile.user.id}
            send_telegram_message(
                chat_id,
                "❌ <b>توکن اتصال نامعتبر یا منقضی شده است.</b>\n"
                "می‌توانید مستقیم با نام کاربری و رمز عبور مشاور وارد شوید یا از پنل سایت مجدداً روی «اتصال مستقیم به تلگرام» کلیک کنید.",
                reply_markup=_unauth_markup(),
            )
            return {"status": "invalid_token"}

        linked = _get_linked_consultant(chat_id)
        if linked:
            send_telegram_message(chat_id, _main_menu_text(linked.user), reply_markup=_main_menu_markup())
            return {"status": "menu_shown", "consultant_id": linked.user.id}

        send_telegram_message(
            chat_id,
            "👋 <b>به ربات رسمی مشاوران آکادمی پایه خوش آمدید.</b>\n\n"
            "برای دریافت <b>گزارش کار دانش‌آموزان (متن + PDF)</b> و <b>PDF رنگی برنامه زمانی هفتگی</b>، "
            "لطفاً با نام کاربری و رمز عبور حساب مشاور خود وارد شوید:",
            reply_markup=_unauth_markup(),
        )
        return {"status": "welcome_only"}

    # Explicit login / logout / menu / students commands
    cmd = text.split()[0].lower() if text.startswith("/") else ""
    if cmd == "/login":
        if _is_login_locked(chat_id):
            send_telegram_message(chat_id, "⛔ ورود موقتاً محدود شده است. لطفاً چند دقیقه دیگر تلاش کنید.")
            return {"status": "login_locked"}
        _set_state(chat_id, {"step": "await_username"})
        send_telegram_message(
            chat_id,
            "🔐 لطفاً <b>نام کاربری یا شماره موبایل</b> حساب مشاور خود را ارسال کنید:\n<i>(انصراف: /cancel)</i>",
        )
        return {"status": "await_username"}

    if cmd == "/logout":
        _clear_state(chat_id)
        linked = _get_linked_consultant(chat_id)
        if linked:
            linked.telegram_chat_id = None
            linked.telegram_connected_at = None
            linked.save(update_fields=("telegram_chat_id", "telegram_connected_at"))
            _audit_telegram_event("auth.telegram.logout", "success", actor=linked.user, subject=linked.user.phone)
        send_telegram_message(chat_id, "🚪 از حساب خود خارج شدید.", reply_markup=_unauth_markup())
        return {"status": "logged_out"}

    # Active login state machine (handles username & password messages)
    state = _get_state(chat_id)
    if state and text and (not cmd or (state.get("step") == "await_password" and cmd not in ("/login", "/logout", "/cancel"))):
        return _handle_login_state_message(chat_id, msg_id, text, state)

    # Case 2: Contact shared (verify ownership so contact cannot be spoofed!)
    if "contact" in msg:
        contact = msg["contact"]
        sender_id = (msg.get("from") or {}).get("id")
        contact_user_id = contact.get("user_id")
        if not sender_id or not contact_user_id or contact_user_id != sender_id:
            send_telegram_message(chat_id, "⛔ لطفاً فقط شماره موبایل متعلق به حساب تلگرام خودتان را ارسال کنید.")
            return {"status": "contact_spoof_rejected"}
        phone = str(contact.get("phone_number", "")).strip().replace("+", "")
        phone_alt = ("0" + phone[2:]) if (phone.startswith("98") and len(phone) == 12) else phone
        user = User.objects.filter(role="consultant", is_active=True, phone__in=[phone, phone_alt, "+" + phone]).first()
        if user:
            profile, _ = ConsultantProfile.objects.get_or_create(user=user)
            _link_consultant_chat(profile, chat_id, phone_override=phone)
            send_telegram_message(
                chat_id,
                f"✅ شماره تلفن <code>{escape(phone)}</code> تأیید شد.\n\n" + _main_menu_text(user),
                reply_markup=_main_menu_markup(),
            )
            return {"status": "contact_linked", "consultant_id": user.id}

    # Case 3: Reply to a report message -> Record feedback (ONLY for linked consultant!)
    reply_to = msg.get("reply_to_message")
    if reply_to:
        reply_to_msg_id = reply_to.get("message_id")
        log = (
            TelegramReportLog.objects.filter(telegram_message_id=reply_to_msg_id)
            .select_related("student", "consultant", "consultant__consultation_profile")
            .first()
        )
        if log:
            cons_profile = getattr(log.consultant, "consultation_profile", None)
            if not cons_profile or cons_profile.telegram_chat_id != chat_id or not log.consultant.is_active:
                send_telegram_message(
                    chat_id,
                    "⛔ فقط مشاور متصل به این حساب مجاز به ثبت بازخورد روی این گزارش است.",
                    reply_to_message_id=msg_id,
                )
                return {"status": "feedback_unauthorized"}

            voice = msg.get("voice") or msg.get("audio")
            caption = (msg.get("caption") or "").strip()
            feedback_text = (text or caption)[:3000].strip()

            voice_file_path = None
            voice_duration = 0
            voice_file_id = ""

            if voice:
                voice_file_id = voice.get("file_id", "")
                voice_duration = voice.get("duration", 0)
                downloaded_file = download_telegram_voice_file(voice_file_id)
                if downloaded_file:
                    voice_file_path = downloaded_file
                if not feedback_text:
                    feedback_text = "پیام صوتی ارزیابی مشاور"

            if not feedback_text and not voice_file_path:
                send_telegram_message(
                    chat_id,
                    "⚠️ متن یا صوت بازخورد نمی‌تواند خالی باشد.",
                    reply_to_message_id=msg_id,
                )
                return {"status": "empty_feedback"}

            feedback = StudyReportFeedback.objects.create(
                student=log.student,
                consultant=log.consultant,
                study_date=log.study_date,
                feedback_text=feedback_text,
                voice_file=voice_file_path,
                voice_duration=voice_duration,
                voice_telegram_file_id=voice_file_id,
                source="telegram",
                telegram_message_id=msg_id,
            )

            student_name = escape(log.student.full_name or "دانش‌آموز")
            voice_notice = " 🎙 (همراه با ویس تحلیلی)" if voice_file_path else ""
            confirm_msg = (
                f"✅ <b>بازخورد شما با موفقیت ثبت شد!</b>{voice_notice}\n\n"
                f"👤 دانش‌آموز: <b>{student_name}</b>\n"
                f"📅 مربوط به مطالعهٔ تاریخ: <b>{escape(format_jalali_day(log.study_date, with_year=True))}</b>\n\n"
                "این بازخورد در بخش «بازخوردهای مشاور» پنل دانش‌آموز نمایش داده می‌شود."
            )
            send_telegram_message(chat_id, confirm_msg, reply_to_message_id=msg_id)
            return {"status": "feedback_saved", "feedback_id": feedback.id, "student_id": log.student.id}

    # Authenticated shortcuts
    linked = _get_linked_consultant(chat_id)
    if linked:
        if cmd == "/students":
            _show_students_list(chat_id, linked.user, page=0)
            return {"status": "students_list"}
        send_telegram_message(chat_id, _main_menu_text(linked.user), reply_markup=_main_menu_markup())
        return {"status": "menu_shown"}

    # Unauthenticated fallback
    send_telegram_message(
        chat_id,
        "🔒 برای استفاده از امکانات ربات (گزارش کار + PDF و برنامه زمانی هفتگی)، "
        "لطفاً ابتدا با نام کاربری و رمز عبور مشاور وارد شوید:",
        reply_markup=_unauth_markup(),
    )
    return {"status": "prompted_login"}

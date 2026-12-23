"""Official Konkoor per-question timings (Heyva / heyvagroup.com) and strategic exam plans (Kanoon / Maze)."""
from __future__ import annotations

from datetime import date, timedelta
import re

HEYVA_SOURCE_LABEL = "هیوا (heyvagroup.com)"
KANOON_SOURCE_URL = "https://www.kanoon.ir/Public/ExamProgram"
MAZE_SOURCE_URL = "https://biomaze.ir"

VALID_EXAM_CODES = ("kanoon", "maze", "both", "none")

EXAM_LABELS = {
    "": "انتخاب نشده",
    "kanoon": "آزمون قلم‌چی (کانون)",
    "maze": "آزمون ماز",
    "both": "آزمون قلم‌چی و ماز",
    "none": "بدون آزمون آزمایشی",
}

JALALI_MONTH_NAMES = (
    "",
    "فروردین",
    "اردیبهشت",
    "خرداد",
    "تیر",
    "مرداد",
    "شهریور",
    "مهر",
    "آبان",
    "آذر",
    "دی",
    "بهمن",
    "اسفند",
)

VIDEO_KEYWORDS = (
    "ویدیو",
    "ویدئو",
    "فیلم",
    "کلاس آنلاین",
    "کلاس انلاین",
    "کلاس ضبط",
    "آفلاین",
    "افلاین",
    "بازپخش",
    "دوره ویدیویی",
    "جزوه و فیلم",
)

# Official Konkoor standard question counts and response times sourced from heyvagroup.com / سازمان سنجش
KONKOOR_TIMINGS: dict[str, list[dict]] = {
    "experimental": [
        {
            "label": "زیست‌شناسی",
            "keywords": ("زیست",),
            "questions": 45,
            "minutes": 45.0,
            "seconds_per_q": 60,
            "display": "۱ دقیقه (۶۰ ثانیه)",
        },
        {
            "label": "فیزیک",
            "keywords": ("فیزیک",),
            "questions": 30,
            "minutes": 40.0,
            "seconds_per_q": 80,
            "display": "۱ دقیقه و ۲۰ ثانیه",
        },
        {
            "label": "شیمی",
            "keywords": ("شیمی",),
            "questions": 35,
            "minutes": 35.0,
            "seconds_per_q": 60,
            "display": "۱ دقیقه (۶۰ ثانیه)",
        },
        {
            "label": "ریاضی",
            "keywords": ("ریاضی", "حسابان", "هندسه", "آمار", "امار"),
            "questions": 30,
            "minutes": 45.0,
            "seconds_per_q": 90,
            "display": "۱.۵ دقیقه (۹۰ ثانیه)",
        },
        {
            "label": "زمین‌شناسی",
            "keywords": ("زمین",),
            "questions": 15,
            "minutes": 15.0,
            "seconds_per_q": 60,
            "display": "۱ دقیقه (۶۰ ثانیه)",
        },
    ],
    "math": [
        {
            "label": "ریاضیات",
            "keywords": ("ریاضی", "حسابان", "هندسه", "گسسته", "آمار و احتمال", "آمار"),
            "questions": 40,
            "minutes": 70.0,
            "seconds_per_q": 105,
            "display": "۱ دقیقه و ۴۵ ثانیه",
        },
        {
            "label": "فیزیک",
            "keywords": ("فیزیک",),
            "questions": 35,
            "minutes": 45.0,
            "seconds_per_q": 77,
            "display": "۱ دقیقه و ۱۷ ثانیه",
        },
        {
            "label": "شیمی",
            "keywords": ("شیمی",),
            "questions": 30,
            "minutes": 30.0,
            "seconds_per_q": 60,
            "display": "۱ دقیقه (۶۰ ثانیه)",
        },
    ],
    "humanities": [
        {
            "label": "ریاضی و آمار",
            "keywords": ("ریاضی", "آمار", "امار"),
            "questions": 20,
            "minutes": 30.0,
            "seconds_per_q": 90,
            "display": "۱.۵ دقیقه (۹۰ ثانیه)",
        },
        {
            "label": "علوم و فنون ادبی",
            "keywords": ("علوم و فنون", "فنون", "ادبیات", "فارسی"),
            "questions": 30,
            "minutes": 30.0,
            "seconds_per_q": 60,
            "display": "۱ دقیقه (۶۰ ثانیه)",
        },
        {
            "label": "جامعه‌شناسی",
            "keywords": ("جامعه", "علوم اجتماعی", "اجتماعی"),
            "questions": 15,
            "minutes": 12.5,
            "seconds_per_q": 50,
            "display": "۵۰ ثانیه",
        },
        {
            "label": "روان‌شناسی",
            "keywords": ("روان", "روان‌شناسی", "روانشناسی"),
            "questions": 15,
            "minutes": 12.5,
            "seconds_per_q": 50,
            "display": "۵۰ ثانیه",
        },
        {
            "label": "عربی تخصصی",
            "keywords": ("عربی",),
            "questions": 20,
            "minutes": 20.0,
            "seconds_per_q": 60,
            "display": "۱ دقیقه (۶۰ ثانیه)",
        },
        {
            "label": "تاریخ",
            "keywords": ("تاریخ",),
            "questions": 13,
            "minutes": 12.2,
            "seconds_per_q": 56,
            "display": "۵۶ ثانیه",
        },
        {
            "label": "جغرافیا",
            "keywords": ("جغرافیا",),
            "questions": 12,
            "minutes": 11.3,
            "seconds_per_q": 56,
            "display": "۵۶ ثانیه",
        },
        {
            "label": "فلسفه و منطق",
            "keywords": ("فلسفه", "منطق"),
            "questions": 20,
            "minutes": 20.0,
            "seconds_per_q": 60,
            "display": "۱ دقیقه (۶۰ ثانیه)",
        },
        {
            "label": "اقتصاد",
            "keywords": ("اقتصاد",),
            "questions": 15,
            "minutes": 15.0,
            "seconds_per_q": 60,
            "display": "۱ دقیقه (۶۰ ثانیه)",
        },
    ],
}


def _persian_digits(value) -> str:
    return str(value).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def _gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = (gy + 1) if gm > 2 else gy
    days = (
        355666
        + (365 * gy)
        + ((gy2 + 3) // 4)
        - ((gy2 + 99) // 100)
        + ((gy2 + 399) // 400)
        + gd
        + g_d_m[gm - 1]
    )
    jy = -1595 + (33 * (days // 12053))
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    jm = (1 + (days // 31)) if days < 186 else (7 + ((days - 186) // 30))
    jd = 1 + ((days % 31) if days < 186 else ((days - 186) % 30))
    return jy, jm, jd


def _jalali_str(d: date) -> str:
    jy, jm, jd = _gregorian_to_jalali(d.year, d.month, d.day)
    return f"{_persian_digits(jd)} {JALALI_MONTH_NAMES[jm]} {_persian_digits(jy)}"


def normalize_persian(text: str) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    raw = raw.replace("ي", "ی").replace("ى", "ی").replace("ك", "ک").replace("\u200c", " ")
    return re.sub(r"\s+", " ", raw).strip().lower()


def extract_base_subject(raw_subject: str) -> str:
    """Group detailed session titles (e.g. 'زیست‌شناسی دوازدهم - فصل ۳') under a clean subject name."""
    txt = str(raw_subject or "").strip()
    if not txt:
        return "درس بدون عنوان"
    # Split on common curriculum separators
    parts = re.split(r"\s*(?:—|–|-|:|\||/|\()\s*", txt, maxsplit=1)
    base = (parts[0] or txt).strip()
    return base if base else txt


def is_video_session(session) -> bool:
    """Detect whether a study session represents video/online-class watching."""
    mode = (getattr(session, "mode", "") or "").strip().lower()
    if mode == "video":
        return True
    haystack = normalize_persian(
        f"{getattr(session, 'subject', '')} {getattr(session, 'instructions', '')}"
    )
    return any(normalize_persian(kw) in haystack for kw in VIDEO_KEYWORDS)


def lookup_konkoor_timing(subject_name: str, major: str = "") -> dict | None:
    """Match a subject name to Heyva's official Konkoor per-question response time."""
    norm = normalize_persian(subject_name)
    if not norm:
        return None

    search_order: list[str] = []
    if major in KONKOOR_TIMINGS:
        search_order.append(major)
    else:
        for m_key in ("experimental", "math", "humanities"):
            search_order.append(m_key)

    for m_key in search_order:
        for entry in KONKOOR_TIMINGS[m_key]:
            for kw in entry["keywords"]:
                if normalize_persian(kw) in norm:
                    return {
                        "label": entry["label"],
                        "major": m_key,
                        "questions": entry["questions"],
                        "minutes": entry["minutes"],
                        "seconds_per_q": entry["seconds_per_q"],
                        "display": entry["display"],
                        "source": HEYVA_SOURCE_LABEL,
                    }
    return None


def _next_biweekly_weekday(week_start: date, target_weekday: int, anchor: date) -> date:
    """Find the upcoming bi-weekly exam date (Python weekday: Thu=3, Fri=4) on or after week_start."""
    # Move anchor to its matching weekday just in case
    days_since_sat = (target_weekday - 5) % 7
    candidate = week_start + timedelta(days=days_since_sat)
    delta_days = (candidate - anchor).days
    if delta_days % 14 != 0:
        candidate += timedelta(days=7)
    return candidate


def _phase_guidance_for_month(jm: int, grade: str, major: str) -> tuple[str, list[str]]:
    """Return strategic exam phase title and concise focus bullets by Jalali month."""
    major_titles = {
        "experimental": "تجربی",
        "math": "ریاضی",
        "humanities": "انسانی",
        "technical": "فنی",
    }
    grade_label = "دوازدهم / کنکور" if grade in {"12", "graduate"} else f"پایه {grade}" if grade else "همه پایه‌ها"
    major_label = major_titles.get(major, "")
    scope = f"{grade_label} {major_label}".strip()

    if jm in (7, 8, 9):
        return (
            "پیشروی نیم‌سال اول (پاییز)",
            [
                f"تمرکز بودجه‌بندی ({scope}): پیشروی هماهنگ دروس نیم‌سال اول و تثبیت پایه.",
                "اولویت آزمون: تسلط بر تست‌های آموزشی و زمان‌دار مباحث جدید.",
                "ایستگاه مرور: تحلیل کامل سوالات غلط و نزده در پایان هفته دوم.",
            ],
        )
    if jm == 10:
        return (
            "جمع‌بندی نیم‌سال اول و ایستگاه جبرانی (دی)",
            [
                f"تمرکز بودجه‌بندی ({scope}): جمع‌بندی کامل مباحث پاییز هم‌زمان با امتحانات مدارس.",
                "اولویت آزمون: ترکیب تمرین تشریحی نیم‌سال اول با تست‌های پوششی.",
                "ایستگاه جبرانی: بستن عقب‌ماندگی‌های پاییز پیش از شروع نیم‌سال دوم.",
            ],
        )
    if jm == 11:
        return (
            "آغاز پیشروی نیم‌سال دوم (بهمن)",
            [
                f"تمرکز بودجه‌بندی ({scope}): شروع پرقدرت فصل‌های نیم‌سال دوم در کنار مرور پایه.",
                "اولویت آزمون: حفظ پیوستگی تست‌زنی زمان‌دار و تحلیل دقیق دام‌های آموزشی.",
                "پیشنهاد اجرایی: اختصاص یک روز هفته به رفع اشکال و مرور خلاصه‌ها.",
            ],
        )
    if jm == 12:
        return (
            "اتمام پیشروی کتب درسی (اسفند)",
            [
                f"تمرکز بودجه‌بندی ({scope}): تکمیل مباحث باقی‌مانده سال تحصیلی پیش از نوروز.",
                "اولویت آزمون: تثبیت کامل نیم‌سال دوم و آماده‌سازی خلاصه‌نویسی‌های جمع‌بندی.",
                "ایستگاه نوروزی: برنامه‌ریزی دقیق برای دوران طلایی فروردین.",
            ],
        )
    if jm == 1:
        return (
            "دوران طلایی نوروز و آزمون‌های نیمه‌جامع (فروردین)",
            [
                f"تمرکز بودجه‌بندی ({scope}): مرور جامع پایه‌های دهم، یازدهم و نیم‌سال اول.",
                "اولویت آزمون: بازیابی با آزمون‌های نیمه‌جامع و رفع سریع نقاط ضعف.",
                "مدیریت زمان: تمرین تکنیک ضربدر و منها در دفترچه‌های زمان‌دار.",
            ],
        )
    if jm == 2:
        return (
            "آزمون‌های جامع و شبیه‌ساز کنکور (اردیبهشت)",
            [
                f"تمرکز بودجه‌بندی ({scope}): مرورهای جامع، تست‌های نشان‌دار و شبیه‌سازی کامل کنکور.",
                "اولویت آزمون: تثبیت استراتژی پاسخ‌گویی به دفترچه‌ها طبق زمان‌بندی سازمان سنجش.",
                "تعادل نهایی: هماهنگی هم‌زمان برای امتحانات نهایی و آمادگی تستی.",
            ],
        )
    if jm == 3:
        return (
            "جمع‌بندی نهایی و امتحانات تشریحی (خرداد)",
            [
                f"تمرکز بودجه‌بندی ({scope}): تمرکز ویژه بر سوالات تشریحی و شبه‌نهایی و جمع‌بندی آخر.",
                "اولویت آزمون: شبیه‌سازهای نهایی و مرور پرتکرارترین مفاهیم خط‌به‌خط کتاب.",
                "تحلیل نهایی: تمرکز بر تثبیت نقاط قوت و کاهش خطاهای محاسباتی.",
            ],
        )
    return (
        "برنامه تابستان (نگاه به گذشته و نگاه به آینده)",
        [
            f"تمرکز بودجه‌بندی ({scope}): مرور پایه‌های قبلی و پیش‌خوانی هدفمند سال تحصیلی جدید.",
            "اولویت آزمون: ساخت عادت مطالعه منظم و افزایش تدریجی سرعت تست‌زنی.",
            "ایستگاه مرور: تثبیت دروس پایه پیش از شروع مهر.",
        ],
    )


def get_exam_strategic_plan(
    exam_code: str,
    grade: str = "",
    major: str = "",
    week_start: date | None = None,
    custom_note: str = "",
) -> dict:
    """Build structured strategic exam plan details for Kanoon (kanoon.ir) and/or Maze (biomaze.ir)."""
    code = (exam_code or "").strip().lower()
    if code not in VALID_EXAM_CODES:
        code = ""
    ws = week_start or date.today()
    jy, jm, jd = _gregorian_to_jalali(ws.year, ws.month, ws.day)
    phase_title, base_bullets = _phase_guidance_for_month(jm, grade, major)

    # Reference bi-weekly anchors aligned to Friday (Kanoon) and Thursday (Maze)
    kanoon_anchor = date(2026, 10, 9)   # Friday (17 Mehr 1405)
    maze_anchor = date(2026, 10, 8)     # Thursday (16 Mehr 1405)

    kanoon_next = _next_biweekly_weekday(ws, target_weekday=4, anchor=kanoon_anchor)
    maze_next = _next_biweekly_weekday(ws, target_weekday=3, anchor=maze_anchor)

    note_clean = str(custom_note or "").strip()[:400]

    if code == "kanoon":
        exam_name = "آزمون کانون فرهنگی آموزش (قلم‌چی)"
        source_url = KANOON_SOURCE_URL
        source_short = "kanoon.ir"
        next_exam_str = f"جمعه {_jalali_str(kanoon_next)}"
        bullets = base_bullets + [
            "ساختار ویژه قلم‌چی: استفاده از زوج‌درس‌ها و ایستگاه‌های جبرانی مطابق دفترچه برنامه راهبردی.",
        ]
    elif code == "maze":
        exam_name = "آزمون‌های آزمایشی گروه آموزشی ماز"
        source_url = MAZE_SOURCE_URL
        source_short = "biomaze.ir"
        next_exam_str = f"پنجشنبه {_jalali_str(maze_next)}"
        bullets = base_bullets + [
            "ساختار ویژه ماز: هماهنگی با آزمون‌های سالیانه/پریمیوم و سوالات تشریحی مکمل ماز.",
        ]
    elif code == "both":
        exam_name = "ترکیب آزمون قلم‌چی (کانون) و آزمون ماز"
        source_url = f"{KANOON_SOURCE_URL} | {MAZE_SOURCE_URL}"
        source_short = "kanoon.ir · biomaze.ir"
        next_exam_str = f"ماز: پنجشنبه {_jalali_str(maze_next)}  |  قلم‌چی: جمعه {_jalali_str(kanoon_next)}"
        bullets = base_bullets + [
            "هماهنگی دو آزمون: اولویت با هم‌پوشانی مباحث مشترک و تحلیل هدفمند هر دو کارنامه در پایان هفته.",
        ]
    elif code == "none":
        exam_name = "برنامه اختصاصی (بدون آزمون آزمایشی)"
        source_url = ""
        source_short = "برنامه شخصی مشاور"
        next_exam_str = "بر مبنای ارزیابی هفتگی مشاور"
        bullets = [
            "این برنامه بر اساس سطح فعلی دانش‌آموز و هدف‌گذاری شخصی مشاور تنظیم شده است.",
            "در پایان هفته، یک مرور کوتاه و ارزیابی زمان‌دار از مباحث مطالعه‌شده انجام دهید.",
        ]
    else:
        exam_name = "آزمون آزمایشی مشخص نشده"
        source_url = ""
        source_short = "—"
        next_exam_str = "از پنل یا ربات آزمون دانش‌آموز را انتخاب کنید"
        bullets = base_bullets

    return {
        "exam_code": code,
        "exam_name": exam_name,
        "source_url": source_url,
        "source_short": source_short,
        "next_exam_date": next_exam_str,
        "phase_title": phase_title,
        "bullets": bullets,
        "custom_note": note_clean,
    }

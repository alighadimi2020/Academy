"""Vector RTL Persian PDF exporter for weekly study schedules."""
from datetime import date, timedelta
from io import BytesIO
import math
from pathlib import Path

import arabic_reshaper
from bidi.algorithm import get_display
from django.conf import settings
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from .exam_plans import (
    HEYVA_SOURCE_LABEL,
    extract_base_subject,
    get_exam_strategic_plan,
    is_video_session,
    lookup_konkoor_timing,
)

WEEKDAY_NAMES = ("شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه")
JALALI_MONTHS = (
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

PLANNER_COLORS = {
    "mint": {
        "bg": "#e3f7ec",
        "border": "#b7e4ca",
        "accent": "#198754",
        "title": "#14532d",
        "pill_bg": "#cdeed9",
        "pill_fg": "#0f5132",
    },
    "blue": {
        "bg": "#e4efff",
        "border": "#bfd6ff",
        "accent": "#3475d1",
        "title": "#1e3a8a",
        "pill_bg": "#cfe0ff",
        "pill_fg": "#1e40af",
    },
    "peach": {
        "bg": "#ffeadc",
        "border": "#f9cba8",
        "accent": "#d66522",
        "title": "#7c2d12",
        "pill_bg": "#ffd9be",
        "pill_fg": "#9a3412",
    },
    "lavender": {
        "bg": "#efe7ff",
        "border": "#d6c2ff",
        "accent": "#8352ca",
        "title": "#4c1d95",
        "pill_bg": "#e1d1ff",
        "pill_fg": "#5b21b6",
    },
    "rose": {
        "bg": "#ffe5ee",
        "border": "#f7bed2",
        "accent": "#cb4674",
        "title": "#831843",
        "pill_bg": "#ffcfe0",
        "pill_fg": "#9d174d",
    },
    "yellow": {
        "bg": "#fff4c9",
        "border": "#f5de8a",
        "accent": "#ba850d",
        "title": "#713f12",
        "pill_bg": "#fde68a",
        "pill_fg": "#854d0e",
    },
}
COLOR_KEYS = ("mint", "blue", "peach", "lavender", "rose", "yellow")

_FONTS_REGISTERED = False
_FONT_REGULAR = "Helvetica"
_FONT_BOLD = "Helvetica-Bold"


def _ensure_fonts():
    global _FONTS_REGISTERED, _FONT_REGULAR, _FONT_BOLD
    if _FONTS_REGISTERED:
        return _FONT_REGULAR, _FONT_BOLD

    base_dir = Path(settings.BASE_DIR)
    fonts_dir = base_dir.parent / "assets" / "fonts"
    reg_path = fonts_dir / "PEYDA-REGULAR.TTF"
    bold_path = fonts_dir / "PEYDA-BOLD.TTF"

    if reg_path.is_file():
        if "PayehRegular" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("PayehRegular", str(reg_path)))
        _FONT_REGULAR = "PayehRegular"
    if bold_path.is_file():
        if "PayehBold" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("PayehBold", str(bold_path)))
        _FONT_BOLD = "PayehBold"
    elif _FONT_REGULAR != "Helvetica":
        _FONT_BOLD = _FONT_REGULAR

    _FONTS_REGISTERED = True
    return _FONT_REGULAR, _FONT_BOLD


def to_persian_digits(value) -> str:
    return str(value).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def gregorian_to_jalali(gy: int, gm: int, gd: int):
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


def format_jalali_day(d: date, with_year: bool = False) -> str:
    jy, jm, jd = gregorian_to_jalali(d.year, d.month, d.day)
    base = f"{to_persian_digits(jd)} {JALALI_MONTHS[jm]}"
    if with_year:
        return f"{base} {to_persian_digits(jy)}"
    return base


def format_duration_persian(minutes: int) -> str:
    mins = max(0, int(minutes or 0))
    if mins == 0:
        return "تعیین‌نشده"
    h, m = divmod(mins, 60)
    if h > 0 and m > 0:
        return f"{to_persian_digits(h)} ساعت و {to_persian_digits(m)} دقیقه"
    if h > 0:
        return f"{to_persian_digits(h)} ساعت"
    return f"{to_persian_digits(m)} دقیقه"


def format_seconds_persian(seconds: float | int) -> str:
    sec = max(0, int(round(seconds or 0)))
    if sec == 0:
        return "—"
    m, s = divmod(sec, 60)
    if m > 0 and s > 0:
        return f"{to_persian_digits(m)} دقیقه و {to_persian_digits(s)} ثانیه"
    if m > 0:
        return f"{to_persian_digits(m)} دقیقه"
    return f"{to_persian_digits(s)} ثانیه"


def _format_pct_persian(pct: float) -> str:
    val = max(0.0, min(100.0, float(pct or 0.0)))
    if val > 0 and abs(val - round(val)) >= 0.05:
        return f"{to_persian_digits(f'{val:.1f}')}٪"
    return f"{to_persian_digits(int(round(val)))}٪"


def _format_duration_short(minutes: int) -> str:
    mins = max(0, int(minutes or 0))
    if mins == 0:
        return "۰ دقیقه"
    h, m = divmod(mins, 60)
    if h > 0 and m > 0:
        return f"{to_persian_digits(h)}:{to_persian_digits(f'{m:02d}')} ساعت"
    if h > 0:
        return f"{to_persian_digits(h)} ساعت"
    return f"{to_persian_digits(m)} دقیقه"


def compute_weekly_analytics(sessions, student) -> dict:
    """Compute per-subject shares, video vs non-video split, test/written counts, and Konkoor timing comparison."""
    sessions_list = list(sessions or [])
    major = (getattr(student, "major", "") or "").strip()

    total_minutes = 0
    video_minutes = 0
    non_video_minutes = 0
    mode_minutes = {"test": 0, "written": 0, "study": 0, "video": 0}
    total_tests = 0
    total_written = 0
    total_q_minutes = 0

    buckets: dict[str, dict] = {}
    for sess in sessions_list:
        mins = max(0, int(getattr(sess, "planned_minutes", 0) or 0))
        mode = (getattr(sess, "mode", "study") or "study").strip().lower()
        raw_tests = max(0, int(getattr(sess, "test_count", 0) or 0))
        raw_written = max(0, int(getattr(sess, "written_count", 0) or 0))

        if mode == "written" and raw_written == 0:
            s_tests = 0
            s_written = raw_tests
        else:
            s_tests = raw_tests
            s_written = raw_written

        is_vid = is_video_session(sess)
        total_minutes += mins
        if is_vid:
            video_minutes += mins
            mode_minutes["video"] += mins
        else:
            non_video_minutes += mins
            mode_minutes[mode if mode in {"test", "written", "study"} else "study"] += mins

        total_tests += s_tests
        total_written += s_written
        has_questions = (s_tests + s_written) > 0
        if has_questions:
            total_q_minutes += mins

        base_name = extract_base_subject(getattr(sess, "subject", "") or "")
        bucket = buckets.get(base_name)
        if not bucket:
            color_key = getattr(sess, "color", "") or ""
            if color_key not in PLANNER_COLORS:
                color_key = COLOR_KEYS[len(buckets) % len(COLOR_KEYS)]
            bucket = {
                "subject": base_name,
                "minutes": 0,
                "video_minutes": 0,
                "non_video_minutes": 0,
                "test_count": 0,
                "written_count": 0,
                "question_minutes": 0,
                "session_count": 0,
                "color_key": color_key,
            }
            buckets[base_name] = bucket

        bucket["minutes"] += mins
        bucket["session_count"] += 1
        if is_vid:
            bucket["video_minutes"] += mins
        else:
            bucket["non_video_minutes"] += mins
        bucket["test_count"] += s_tests
        bucket["written_count"] += s_written
        if has_questions:
            bucket["question_minutes"] += mins

    # Sort subjects by minutes descending, then assign distinct accents when duplicates appear
    subjects = sorted(buckets.values(), key=lambda x: (-x["minutes"], x["subject"]))
    palette_order = ("blue", "mint", "peach", "lavender", "rose", "yellow")
    used_colors: set[str] = set()
    for idx, item in enumerate(subjects):
        ck = item["color_key"]
        if ck in used_colors and len(used_colors) < len(palette_order):
            for alt in palette_order:
                if alt not in used_colors:
                    ck = alt
                    break
        used_colors.add(ck)
        item["color_key"] = ck
        item["palette"] = PLANNER_COLORS[ck]
        item["percent"] = (item["minutes"] * 100.0 / total_minutes) if total_minutes > 0 else 0.0
        total_q = item["test_count"] + item["written_count"]
        item["total_questions"] = total_q
        item["planned_sec_per_q"] = (item["question_minutes"] * 60.0 / total_q) if total_q > 0 else 0.0
        item["planned_time_display"] = format_seconds_persian(item["planned_sec_per_q"]) if total_q > 0 else "—"
        item["konkoor"] = lookup_konkoor_timing(item["subject"], major)

    video_pct = (video_minutes * 100.0 / total_minutes) if total_minutes > 0 else 0.0
    non_video_pct = (100.0 - video_pct) if total_minutes > 0 else 0.0
    total_questions = total_tests + total_written
    avg_sec_per_q = (total_q_minutes * 60.0 / total_questions) if total_questions > 0 else 0.0

    return {
        "total_minutes": total_minutes,
        "video_minutes": video_minutes,
        "video_pct": video_pct,
        "non_video_minutes": non_video_minutes,
        "non_video_pct": non_video_pct,
        "mode_minutes": mode_minutes,
        "total_tests": total_tests,
        "total_written": total_written,
        "total_questions": total_questions,
        "avg_sec_per_q": avg_sec_per_q,
        "avg_time_display": format_seconds_persian(avg_sec_per_q) if total_questions > 0 else "—",
        "subjects": subjects,
    }


def _draw_donut_chart(
    c: canvas.Canvas,
    cx: float,
    cy: float,
    outer_r: float,
    inner_r: float,
    segments: list[tuple[float, str]],
    center_top: str,
    center_sub: str,
    font_reg: str,
    font_bold: str,
):
    """Draw a crisp vector donut chart using ReportLab pie wedges + inner white hole."""
    valid = [(max(0.0, float(v)), col) for v, col in segments if float(v) > 0]
    total = sum(v for v, _ in valid)

    if total <= 0:
        c.setFillColor(colors.HexColor("#e2e8f0"))
        c.circle(cx, cy, outer_r, stroke=0, fill=1)
    else:
        angle = 90.0  # start at 12 o'clock clockwise
        for val, col_hex in valid:
            sweep = (val / total) * 360.0
            if sweep >= 359.9:
                c.setFillColor(colors.HexColor(col_hex))
                c.circle(cx, cy, outer_r, stroke=0, fill=1)
                break
            p = c.beginPath()
            p.moveTo(cx, cy)
            steps = max(4, int(math.ceil(sweep / 4.0)))
            for i in range(steps + 1):
                deg = angle - (sweep * i / steps)
                rad = math.radians(deg)
                p.lineTo(cx + outer_r * math.cos(rad), cy + outer_r * math.sin(rad))
            p.close()
            c.setFillColor(colors.HexColor(col_hex))
            c.setStrokeColor(colors.white)
            c.setLineWidth(1.2)
            c.drawPath(p, stroke=1, fill=1)
            angle -= sweep

    # Punch inner hole cleanly
    c.setFillColor(colors.white)
    c.setStrokeColor(colors.HexColor("#f1f5f9"))
    c.setLineWidth(0.6)
    c.circle(cx, cy, inner_r, stroke=1, fill=1)

    if center_top:
        c.setFillColor(colors.HexColor("#0f172a"))
        c.setFont(font_bold, 10.5)
        c.drawCentredString(cx, cy + 2.0, shape_rtl(center_top))
    if center_sub:
        c.setFillColor(colors.HexColor("#64748b"))
        c.setFont(font_reg, 6.8)
        c.drawCentredString(cx, cy - 9.0, shape_rtl(center_sub))


def _draw_page_footer(c, page_w, margin_x, margin_bottom, generated_str, page_idx, total_pages, font_reg):
    c.setFillColor(colors.HexColor("#64748b"))
    c.setFont(font_reg, 7.8)
    c.drawRightString(page_w - margin_x, margin_bottom, shape_rtl(generated_str))
    c.drawString(
        margin_x,
        margin_bottom,
        shape_rtl(f"صفحه {to_persian_digits(page_idx)} از {to_persian_digits(total_pages)}"),
    )


def _draw_analytics_header(
    c,
    page_w,
    page_h,
    margin_x,
    margin_top,
    usable_w,
    header_h,
    logo_reader,
    title_str,
    meta_line,
    week_range_text,
    exam_name,
    font_reg,
    font_bold,
):
    hdr_y = page_h - margin_top - header_h
    c.setFillColor(colors.HexColor("#f8fafc"))
    c.setStrokeColor(colors.HexColor("#dbe5f0"))
    c.setLineWidth(1)
    c.roundRect(margin_x, hdr_y, usable_w, header_h, 10, stroke=1, fill=1)

    c.setFillColor(colors.HexColor("#0b3dff"))
    c.roundRect(margin_x + usable_w - 5.0, hdr_y + 6.0, 4.0, header_h - 12.0, 2, stroke=0, fill=1)

    text_right_edge = margin_x + usable_w - 14.0
    if logo_reader is not None:
        iw, ih = logo_reader.getSize()
        target_h = 32.0
        target_w = (iw / ih) * target_h if ih else 54.0
        logo_x = margin_x + usable_w - 14.0 - target_w
        logo_y = hdr_y + (header_h - target_h) / 2.0
        c.drawImage(logo_reader, logo_x, logo_y, width=target_w, height=target_h, mask="auto")
        text_right_edge = logo_x - 10.0

    c.setFillColor(colors.HexColor("#0f172a"))
    c.setFont(font_bold, 12.5)
    c.drawRightString(text_right_edge, hdr_y + header_h - 21.0, shape_rtl(title_str))

    c.setFillColor(colors.HexColor("#334155"))
    c.setFont(font_reg, 8.8)
    c.drawRightString(text_right_edge, hdr_y + header_h - 37.5, shape_rtl(meta_line))

    left_x = margin_x + 12.0
    week_pill_text = shape_rtl(week_range_text)
    week_pill_w = min(285.0, max(165.0, pdfmetrics.stringWidth(week_pill_text, font_bold, 8.2) + 18.0))
    c.setFillColor(colors.HexColor("#eaf1ff"))
    c.setStrokeColor(colors.HexColor("#bfdbfe"))
    c.setLineWidth(0.75)
    c.roundRect(left_x, hdr_y + header_h - 24.5, week_pill_w, 17.5, 6, stroke=1, fill=1)
    c.setFillColor(colors.HexColor("#0834d6"))
    c.setFont(font_bold, 8.2)
    c.drawCentredString(left_x + week_pill_w / 2.0, hdr_y + header_h - 18.5, week_pill_text)

    if exam_name:
        c.setFillColor(colors.HexColor("#475569"))
        c.setFont(font_bold, 7.8)
        c.drawString(left_x + 2.0, hdr_y + 10.5, shape_rtl(f"آزمون هدف: {exam_name}"))

    return hdr_y


def _draw_exam_strategy_card(c, x, top_y, w, exam_plan: dict, font_reg: str, font_bold: str) -> float:
    """Render the strategic exam plan card (Kanoon/Maze) and return the drawn height."""
    inner_w = w - 26.0
    bullet_lines_all = []
    for b in exam_plan.get("bullets") or []:
        bullet_lines_all.extend(wrap_rtl_lines(f"• {b}", font_reg, 7.8, inner_w, max_lines=2))
    note_lines = []
    if exam_plan.get("custom_note"):
        note_lines = wrap_rtl_lines(
            f"یادداشت مشاور برای آزمون: {exam_plan['custom_note']}",
            font_bold,
            7.9,
            inner_w,
            max_lines=3,
        )

    header_strip_h = 23.0
    meta_h = 14.0
    bullets_h = len(bullet_lines_all) * 10.6
    note_h = (len(note_lines) * 10.8 + 6.0) if note_lines else 0.0
    total_h = header_strip_h + meta_h + bullets_h + note_h + 10.0
    by = top_y - total_h

    c.setFillColor(colors.HexColor("#f8fafc"))
    c.setStrokeColor(colors.HexColor("#c7d9ff"))
    c.setLineWidth(0.9)
    c.roundRect(x, by, w, total_h, 9, stroke=1, fill=1)

    # Header band
    c.setFillColor(colors.HexColor("#eef4ff"))
    c.roundRect(x + 1.0, top_y - header_strip_h, w - 2.0, header_strip_h - 1.0, 8, stroke=0, fill=1)
    c.setStrokeColor(colors.HexColor("#dbe5f0"))
    c.line(x, top_y - header_strip_h, x + w, top_y - header_strip_h)

    # Title on right
    c.setFillColor(colors.HexColor("#0f172a"))
    c.setFont(font_bold, 9.2)
    c.drawRightString(
        x + w - 12.0,
        top_y - 17.0,
        shape_rtl(f"برنامه راهبردی آزمون: {exam_plan.get('exam_name', '')}"),
    )

    # Source pill on left
    src_short = exam_plan.get("source_short") or ""
    if src_short and src_short != "—":
        src_rtl = shape_rtl(f"منبع: {src_short}")
        sw = min(195.0, max(85.0, pdfmetrics.stringWidth(src_rtl, font_bold, 7.2) + 14.0))
        c.setFillColor(colors.HexColor("#dbeafe"))
        c.roundRect(x + 10.0, top_y - 20.5, sw, 15.0, 5, stroke=0, fill=1)
        c.setFillColor(colors.HexColor("#1e40af"))
        c.setFont(font_bold, 7.2)
        c.drawCentredString(x + 10.0 + sw / 2.0, top_y - 15.5, src_rtl)

    # Meta row: Phase + next exam date
    my = top_y - header_strip_h - 11.5
    c.setFillColor(colors.HexColor("#1e3a8a"))
    c.setFont(font_bold, 7.8)
    c.drawRightString(x + w - 12.0, my, shape_rtl(f"فاز مطالعاتی: {exam_plan.get('phase_title', '')}"))
    c.setFillColor(colors.HexColor("#0f766e"))
    c.setFont(font_bold, 7.7)
    c.drawString(x + 12.0, my, shape_rtl(f"آزمون پیش‌رو: {exam_plan.get('next_exam_date', '')}"))

    # Bullets
    cy = my - 11.8
    c.setFillColor(colors.HexColor("#334155"))
    c.setFont(font_reg, 7.5)
    for line in bullet_lines_all:
        c.drawRightString(x + w - 14.0, cy, line)
        cy -= 10.6

    # Custom consultant note
    if note_lines:
        ny = cy - 2.5
        nh = len(note_lines) * 10.8 + 4.5
        c.setFillColor(colors.HexColor("#fff4c9"))
        c.setStrokeColor(colors.HexColor("#f5de8a"))
        c.setLineWidth(0.6)
        c.roundRect(x + 10.0, ny - nh + 8.0, w - 20.0, nh, 5, stroke=1, fill=1)
        c.setFillColor(colors.HexColor("#713f12"))
        c.setFont(font_bold, 7.9)
        ty = ny - 3.5
        for line in note_lines:
            c.drawRightString(x + w - 16.0, ty, line)
            ty -= 11.5

    return total_h


def shape_rtl(text: str, use_persian_digits: bool = True) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    if use_persian_digits:
        raw = to_persian_digits(raw)
    reshaped = arabic_reshaper.reshape(raw)
    return get_display(reshaped, base_dir="R")


def wrap_rtl_lines(text: str, font_name: str, font_size: float, max_width: float, *, max_lines: int = 30):
    """Wrap logical Persian/RTL text top-to-bottom BEFORE applying bidi per line."""
    raw = str(text or "").strip()
    if not raw:
        return []
    lines = []
    for paragraph in raw.splitlines():
        para = " ".join(paragraph.split())
        if not para:
            continue
        words = para.split(" ")
        current = ""
        for word in words:
            candidate = word if not current else f"{current} {word}"
            if pdfmetrics.stringWidth(shape_rtl(candidate), font_name, font_size) <= max_width:
                current = candidate
                continue
            if current:
                lines.append(shape_rtl(current))
                if len(lines) >= max_lines:
                    return lines
                current = ""
            # Handle single token wider than max_width
            if pdfmetrics.stringWidth(shape_rtl(word), font_name, font_size) <= max_width:
                current = word
            else:
                chunk = ""
                for ch in word:
                    test_chunk = chunk + ch
                    if pdfmetrics.stringWidth(shape_rtl(test_chunk), font_name, font_size) <= max_width or not chunk:
                        chunk = test_chunk
                    else:
                        lines.append(shape_rtl(chunk))
                        if len(lines) >= max_lines:
                            return lines
                        chunk = ch
                current = chunk
        if current:
            lines.append(shape_rtl(current))
            if len(lines) >= max_lines:
                return lines
    return lines


def _session_mode_label(session) -> str:
    mode = getattr(session, "mode", "study") or "study"
    tests = int(getattr(session, "test_count", 0) or 0)
    writtens = int(getattr(session, "written_count", 0) or 0)
    if mode == "test":
        label = f"حل تست ({to_persian_digits(tests)} تست)"
        if writtens > 0:
            label += f" · {to_persian_digits(writtens)} تشریحی"
        return label
    if mode == "written":
        w_total = writtens if writtens > 0 else tests
        label = f"حل تشریحی ({to_persian_digits(w_total)} سوال)" if w_total > 0 else "حل تشریحی"
        if writtens > 0 and tests > 0:
            label += f" · {to_persian_digits(tests)} تست"
        return label
    if mode == "video":
        label = "ویدیو / کلاس"
    else:
        label = "مطالعهٔ درس‌نامه"
    if tests > 0:
        label += f" · {to_persian_digits(tests)} تست"
    if writtens > 0:
        label += f" · {to_persian_digits(writtens)} تشریحی"
    return label


def _session_palette(session):
    color_key = getattr(session, "color", "") or ""
    if color_key in PLANNER_COLORS:
        return PLANNER_COLORS[color_key]
    fallback_key = COLOR_KEYS[(getattr(session, "id", 0) or 0) % len(COLOR_KEYS)]
    return PLANNER_COLORS[fallback_key]


def _prepare_card(session, inner_width: float, font_reg: str, font_bold: str):
    title_lines = wrap_rtl_lines(session.subject or "درس بدون عنوان", font_bold, 8.5, inner_width, max_lines=4)
    mode_lines = wrap_rtl_lines(_session_mode_label(session), font_bold, 6.8, max(36.0, inner_width - 10.0), max_lines=2)
    time_text = format_duration_persian(getattr(session, "planned_minutes", 0))
    if getattr(session, "start_time", None) and getattr(session, "end_time", None):
        time_text += f" ({session.start_time.strftime('%H:%M')} تا {session.end_time.strftime('%H:%M')})"
    time_lines = wrap_rtl_lines(f"زمان: {time_text}", font_bold, 7.3, inner_width, max_lines=2)
    note_lines = wrap_rtl_lines(getattr(session, "instructions", "") or "", font_reg, 7.2, inner_width, max_lines=8)

    # Compute exact visual height for card layout
    top_pad = 6.5
    bottom_pad = 6.5
    title_h = max(1, len(title_lines)) * 11.2
    pill_h = 13.0 if len(mode_lines) <= 1 else (len(mode_lines) * 9.5 + 4.5)
    time_h = max(1, len(time_lines)) * 10.0
    note_h = (len(note_lines) * 9.8 + 3.0) if note_lines else 0.0
    gaps = 3.5 + 4.5 + (2.5 if note_lines else 0.0)
    total_h = top_pad + title_h + gaps + pill_h + time_h + note_h + bottom_pad

    return {
        "palette": _session_palette(session),
        "title_lines": title_lines,
        "mode_lines": mode_lines,
        "pill_h": pill_h,
        "time_lines": time_lines,
        "note_lines": note_lines,
        "height": total_h,
    }


def _draw_card(c: canvas.Canvas, x: float, top_y: float, w: float, card: dict, font_reg: str, font_bold: str):
    pal = card["palette"]
    h = card["height"]
    bottom_y = top_y - h

    # Card background & soft border
    c.setFillColor(colors.HexColor(pal["bg"]))
    c.setStrokeColor(colors.HexColor(pal["border"]))
    c.setLineWidth(0.8)
    c.roundRect(x, bottom_y, w, h, 6, stroke=1, fill=1)

    # Thick right-side RTL accent stripe
    c.setFillColor(colors.HexColor(pal["accent"]))
    c.roundRect(x + w - 3.6, bottom_y + 1.5, 2.8, max(2, h - 3), 1.5, stroke=0, fill=1)

    right_x = x + w - 8.5
    cursor_y = top_y - 13.5

    # Subject title
    c.setFillColor(colors.HexColor(pal["title"]))
    c.setFont(font_bold, 8.5)
    for line in card["title_lines"]:
        c.drawRightString(right_x, cursor_y, line)
        cursor_y -= 11.2

    cursor_y += 2.0
    # Mode & tests pill (wrapped safely inside card bounds)
    mode_lines = card["mode_lines"]
    pill_h = card["pill_h"]
    max_line_w = max((pdfmetrics.stringWidth(ml, font_bold, 6.8) for ml in mode_lines), default=30.0)
    pill_w = min(w - 15.0, max(38.0, max_line_w + 11.0))
    pill_y = cursor_y - pill_h + 2.5
    c.setFillColor(colors.HexColor(pal["pill_bg"]))
    c.roundRect(right_x - pill_w, pill_y, pill_w, pill_h, 4, stroke=0, fill=1)
    c.setFillColor(colors.HexColor(pal["pill_fg"]))
    c.setFont(font_bold, 6.8)
    ml_y = pill_y + pill_h - 9.0
    for ml in mode_lines:
        c.drawRightString(right_x - 5.0, ml_y, ml)
        ml_y -= 9.5
    cursor_y = pill_y - 10.5

    # Duration lines
    c.setFillColor(colors.HexColor("#29352d"))
    c.setFont(font_bold, 7.3)
    for tline in card["time_lines"]:
        c.drawRightString(right_x, cursor_y, tline)
        cursor_y -= 10.0

    # Instructions / topics
    if card["note_lines"]:
        cursor_y -= 1.0
        c.setFillColor(colors.HexColor("#30445a"))
        c.setFont(font_reg, 7.2)
        for nline in card["note_lines"]:
            c.drawRightString(right_x, cursor_y, nline)
            cursor_y -= 9.8


def generate_weekly_plan_pdf(
    *,
    student,
    consultant_name: str,
    week_start: date,
    sessions,
    exam_type: str = "",
    exam_note: str = "",
) -> bytes:
    """Render a landscape A4 Persian RTL weekly planner PDF with exact card colors, analytics charts, Heyva timings, and exam strategic plan."""
    font_reg, font_bold = _ensure_fonts()
    page_w, page_h = landscape(A4)
    margin_x = 20.0
    margin_top = 18.0
    margin_bottom = 18.0
    usable_w = page_w - 2 * margin_x

    col_gap = 6.0
    col_w = (usable_w - col_gap * 6) / 7.0
    card_inner_w = col_w - 22.0

    # Bucket sessions by weekday (0=Saturday .. 6=Friday)
    day_sessions = [[] for _ in range(7)]
    for sess in sessions:
        wd = int(getattr(sess, "weekday", 0) or 0)
        if 0 <= wd <= 6:
            day_sessions[wd].append(sess)

    prepared_by_day = [
        [_prepare_card(sess, card_inner_w, font_reg, font_bold) for sess in day_sessions[wd]]
        for wd in range(7)
    ]

    total_minutes = sum(int(getattr(s, "planned_minutes", 0) or 0) for s in sessions)
    total_tests = sum(int(getattr(s, "test_count", 0) or 0) for s in sessions)
    total_count = len(sessions)

    week_end = week_start + timedelta(days=6)
    week_range_text = f"شنبه {format_jalali_day(week_start)} تا جمعه {format_jalali_day(week_end, with_year=True)}"

    grade_labels = dict(getattr(student, "GRADE_CHOICES", ()))
    major_labels = dict(getattr(student, "MAJOR_CHOICES", ()))
    student_name = (getattr(student, "full_name", "") or getattr(student, "phone", "") or "دانش‌آموز").strip()
    meta_parts = [f"دانش‌آموز: {student_name}"]
    if getattr(student, "grade", ""):
        meta_parts.append(grade_labels.get(student.grade, student.grade))
    if getattr(student, "major", ""):
        meta_parts.append(f"رشته {major_labels.get(student.major, student.major)}")
    if consultant_name:
        meta_parts.append(f"مشاور: {consultant_name}")
    student_meta_line = "  |  ".join(meta_parts)

    summary_line = (
        f"مجموع مطالعه: {format_duration_persian(total_minutes)}   ·   "
        f"هدف کل تست: {to_persian_digits(total_tests)} تست   ·   "
        f"تعداد دروس: {to_persian_digits(total_count)}"
    )

    logo_path = Path(settings.BASE_DIR).parent / "assets" / "images" / "logo.png"
    logo_reader = None
    if logo_path.is_file():
        try:
            logo_reader = ImageReader(str(logo_path))
        except Exception:
            logo_reader = None

    # Pre-paginate columns cleanly
    header_h = 62.0
    col_header_h = 34.0
    footer_h = 18.0
    grid_top_y = page_h - margin_top - header_h - 8.0
    grid_bottom_y = margin_bottom + footer_h + 4.0
    cards_top_y = grid_top_y - col_header_h - 6.0
    cards_avail_h = cards_top_y - grid_bottom_y

    pages = []
    cursors = [0] * 7
    while True:
        page_slices = [[] for _ in range(7)]
        any_placed = False
        more_left = False

        for wd in range(7):
            used_h = 0.0
            day_cards = prepared_by_day[wd]
            idx = cursors[wd]
            while idx < len(day_cards):
                card = day_cards[idx]
                needed = card["height"] + (5.0 if page_slices[wd] else 0.0)
                # Ensure at least one card always fits per column even if extraordinarily tall
                if page_slices[wd] and (used_h + needed > cards_avail_h):
                    more_left = True
                    break
                page_slices[wd].append(card)
                used_h += needed
                idx += 1
                any_placed = True
            cursors[wd] = idx
            if idx < len(day_cards):
                more_left = True

        pages.append(page_slices)
        if not more_left or not any_placed:
            break

    now_local = timezone.localtime(timezone.now())
    generated_str = f"تاریخ دریافت: {format_jalali_day(now_local.date(), with_year=True)}  |  paye.academy"

    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=landscape(A4))
    c.setTitle(f"برنامه هفتگی {student_name}")
    c.setAuthor("آکادمی پایه")

    effective_exam = (exam_type or getattr(student, "target_exam", "") or "").strip().lower()
    exam_plan = get_exam_strategic_plan(
        effective_exam,
        grade=(getattr(student, "grade", "") or "").strip(),
        major=(getattr(student, "major", "") or "").strip(),
        week_start=week_start,
        custom_note=exam_note,
    )
    analytics = compute_weekly_analytics(sessions, student)
    subjects_list = analytics["subjects"]
    strategy_on_separate_page = len(subjects_list) > 6

    # Compute exact total pages (weekly grid pages + analytics page + optional strategy page)
    total_pages = len(pages) + 1 + (1 if strategy_on_separate_page else 0)
    for page_idx, page_slices in enumerate(pages, start=1):
        # Outer subtle page backdrop card header
        hdr_y = page_h - margin_top - header_h
        c.setFillColor(colors.HexColor("#f8fafc"))
        c.setStrokeColor(colors.HexColor("#dbe5f0"))
        c.setLineWidth(1)
        c.roundRect(margin_x, hdr_y, usable_w, header_h, 10, stroke=1, fill=1)

        # Brand accent bar on the right
        c.setFillColor(colors.HexColor("#0b3dff"))
        c.roundRect(margin_x + usable_w - 5.0, hdr_y + 6.0, 4.0, header_h - 12.0, 2, stroke=0, fill=1)

        text_right_edge = margin_x + usable_w - 14.0
        if logo_reader is not None:
            iw, ih = logo_reader.getSize()
            target_h = 36.0
            target_w = (iw / ih) * target_h if ih else 60.0
            logo_x = margin_x + usable_w - 14.0 - target_w
            logo_y = hdr_y + (header_h - target_h) / 2.0
            c.drawImage(logo_reader, logo_x, logo_y, width=target_w, height=target_h, mask="auto")
            text_right_edge = logo_x - 10.0

        # Main title & student/consultant info on right
        title_str = "برنامه زمانی هفتگی · آکادمی مشاوره تحصیلی پایه"
        if total_pages > 1 and page_idx > 1:
            title_str += f" (صفحه {to_persian_digits(page_idx)})"
        c.setFillColor(colors.HexColor("#0f172a"))
        c.setFont(font_bold, 13.0)
        c.drawRightString(text_right_edge, hdr_y + header_h - 22.0, shape_rtl(title_str))

        c.setFillColor(colors.HexColor("#334155"))
        c.setFont(font_reg, 9.2)
        c.drawRightString(text_right_edge, hdr_y + header_h - 40.0, shape_rtl(student_meta_line))

        # Week date pill & weekly totals on left side of header
        left_x = margin_x + 12.0
        week_pill_text = shape_rtl(week_range_text)
        week_pill_w = min(295.0, max(170.0, pdfmetrics.stringWidth(week_pill_text, font_bold, 8.8) + 20.0))
        c.setFillColor(colors.HexColor("#eaf1ff"))
        c.setStrokeColor(colors.HexColor("#bfdbfe"))
        c.setLineWidth(0.8)
        c.roundRect(left_x, hdr_y + header_h - 27.0, week_pill_w, 19.0, 6, stroke=1, fill=1)
        c.setFillColor(colors.HexColor("#0834d6"))
        c.setFont(font_bold, 8.8)
        c.drawCentredString(left_x + week_pill_w / 2.0, hdr_y + header_h - 20.5, week_pill_text)

        c.setFillColor(colors.HexColor("#1e293b"))
        c.setFont(font_bold, 8.5)
        c.drawString(left_x, hdr_y + 12.5, shape_rtl(summary_line))

        # Draw 7 RTL columns (weekday 0 on rightmost column .. weekday 6 on leftmost)
        for wd in range(7):
            col_x = margin_x + (6 - wd) * (col_w + col_gap)
            col_h = grid_top_y - grid_bottom_y

            # Column container
            c.setFillColor(colors.HexColor("#fcfdfd"))
            c.setStrokeColor(colors.HexColor("#dfe6ec"))
            c.setLineWidth(0.8)
            c.roundRect(col_x, grid_bottom_y, col_w, col_h, 8, stroke=1, fill=1)

            # Column header banner
            ch_y = grid_top_y - col_header_h
            c.setFillColor(colors.HexColor("#eef4ff"))
            c.roundRect(col_x + 1.0, ch_y, col_w - 2.0, col_header_h - 1.0, 7, stroke=0, fill=1)
            c.setStrokeColor(colors.HexColor("#dbe4ef"))
            c.line(col_x, ch_y, col_x + col_w, ch_y)

            day_date = week_start + timedelta(days=wd)
            day_rows = day_sessions[wd]
            day_mins = sum(int(getattr(r, "planned_minutes", 0) or 0) for r in day_rows)
            day_tests = sum(int(getattr(r, "test_count", 0) or 0) for r in day_rows)

            c.setFillColor(colors.HexColor("#0f172a"))
            c.setFont(font_bold, 9.5)
            c.drawRightString(col_x + col_w - 7.0, ch_y + 19.5, shape_rtl(WEEKDAY_NAMES[wd]))

            c.setFillColor(colors.HexColor("#475569"))
            c.setFont(font_reg, 7.6)
            c.drawString(col_x + 7.0, ch_y + 20.0, shape_rtl(format_jalali_day(day_date)))

            day_stat = (
                f"{format_duration_persian(day_mins)}" + (f" · {to_persian_digits(day_tests)} تست" if day_tests else "")
                if day_rows
                else "بدون برنامه"
            )
            c.setFillColor(colors.HexColor("#1d4ed8" if day_rows else "#94a3b8"))
            c.setFont(font_bold, 7.0)
            c.drawCentredString(col_x + col_w / 2.0, ch_y + 6.0, shape_rtl(day_stat))

            # Draw cards for this day on this page
            cards = page_slices[wd]
            if not cards and page_idx == 1:
                c.setFillColor(colors.HexColor("#94a3b8"))
                c.setFont(font_reg, 8.0)
                c.drawCentredString(col_x + col_w / 2.0, cards_top_y - 26.0, shape_rtl("برنامه‌ای ثبت نشده"))
            else:
                curr_top = cards_top_y
                for card in cards:
                    _draw_card(c, col_x + 4.5, curr_top, col_w - 9.0, card, font_reg, font_bold)
                    curr_top -= card["height"] + 5.0

        # Footer
        _draw_page_footer(c, page_w, margin_x, margin_bottom, generated_str, page_idx, total_pages, font_reg)
        c.showPage()

    # ============================================================
    # PAGE 2: ANALYTICS CHARTS, QUESTION COUNTS & KONKOOR TIMINGS
    # ============================================================
    analytics_page_idx = len(pages) + 1
    hdr_h_p2 = 52.0
    hdr_y_p2 = _draw_analytics_header(
        c,
        page_w,
        page_h,
        margin_x,
        margin_top,
        usable_w,
        hdr_h_p2,
        logo_reader,
        "تحلیل هوشمند برنامه هفتگی و آمار دروس",
        student_meta_line,
        week_range_text,
        exam_plan.get("exam_name", "") if effective_exam else "",
        font_reg,
        font_bold,
    )

    # Row 1: 4 KPI Cards
    kpi_h = 39.0
    kpi_y = hdr_y_p2 - 7.0 - kpi_h
    kpi_gap = 8.0
    kpi_w = (usable_w - kpi_gap * 3) / 4.0
    kpi_items = [
        (
            "مجموع زمان برنامه",
            format_duration_persian(analytics["total_minutes"]) if analytics["total_minutes"] > 0 else "۰ دقیقه",
            "#e4efff",
            "#bfd6ff",
            "#1e40af",
        ),
        (
            "کل سوالات تستی",
            f"{to_persian_digits(analytics['total_tests'])} سوال",
            "#e3f7ec",
            "#b7e4ca",
            "#14532d",
        ),
        (
            "کل سوالات تشریحی",
            f"{to_persian_digits(analytics['total_written'])} سوال",
            "#ffeadc",
            "#f9cba8",
            "#7c2d12",
        ),
        (
            "میانگین زمان هر سوال در برنامه",
            analytics["avg_time_display"],
            "#efe7ff",
            "#d6c2ff",
            "#4c1d95",
        ),
    ]
    for ki, (label, val, bg_hex, bd_hex, fg_hex) in enumerate(kpi_items):
        kx = margin_x + (3 - ki) * (kpi_w + kpi_gap)
        c.setFillColor(colors.HexColor(bg_hex))
        c.setStrokeColor(colors.HexColor(bd_hex))
        c.setLineWidth(0.75)
        c.roundRect(kx, kpi_y, kpi_w, kpi_h, 8, stroke=1, fill=1)
        c.setFillColor(colors.HexColor("#475569"))
        c.setFont(font_reg, 7.5)
        c.drawCentredString(kx + kpi_w / 2.0, kpi_y + kpi_h - 13.5, shape_rtl(label))
        c.setFillColor(colors.HexColor(fg_hex))
        c.setFont(font_bold, 10.0)
        c.drawCentredString(kx + kpi_w / 2.0, kpi_y + 9.0, shape_rtl(val))

    # Row 2: Two side-by-side vector donut chart cards
    chart_h = 136.0
    chart_top_y = kpi_y - 7.0
    chart_y = chart_top_y - chart_h
    chart_gap = 10.0
    right_card_w = (usable_w - chart_gap) * 0.58
    left_card_w = (usable_w - chart_gap) * 0.42
    right_card_x = margin_x + left_card_w + chart_gap
    left_card_x = margin_x

    # Right Card: Subject Share Donut Chart
    c.setFillColor(colors.white)
    c.setStrokeColor(colors.HexColor("#dbe5f0"))
    c.setLineWidth(0.9)
    c.roundRect(right_card_x, chart_y, right_card_w, chart_h, 9, stroke=1, fill=1)
    c.setFillColor(colors.HexColor("#0f172a"))
    c.setFont(font_bold, 9.2)
    c.drawRightString(right_card_x + right_card_w - 12.0, chart_top_y - 16.0, shape_rtl("سهم هر درس از کل برنامه هفتگی"))

    # Group subjects > 6 into "سایر دروس" for crisp donut
    if len(subjects_list) > 6:
        top_slices = subjects_list[:5]
        other_mins = sum(s["minutes"] for s in subjects_list[5:])
        other_pct = (other_mins * 100.0 / analytics["total_minutes"]) if analytics["total_minutes"] > 0 else 0.0
        legend_items = [
            (s["subject"], s["minutes"], s["percent"], s["palette"]["accent"])
            for s in top_slices
        ] + [("سایر دروس", other_mins, other_pct, "#64748b")]
    else:
        legend_items = [
            (s["subject"], s["minutes"], s["percent"], s["palette"]["accent"])
            for s in subjects_list
        ]

    donut1_cx = right_card_x + 74.0
    donut1_cy = chart_y + (chart_h - 16.0) / 2.0
    _draw_donut_chart(
        c,
        donut1_cx,
        donut1_cy,
        outer_r=46.0,
        inner_r=25.0,
        segments=[(m, col) for _, m, _, col in legend_items],
        center_top=_format_duration_short(analytics["total_minutes"]).replace(" ساعت", ""),
        center_sub="کل برنامه" if analytics["total_minutes"] > 0 else "خالی",
        font_reg=font_reg,
        font_bold=font_bold,
    )

    # Legend on the right side of the card
    leg_right = right_card_x + right_card_w - 14.0
    leg_left = donut1_cx + 60.0
    leg_y = chart_top_y - 31.0
    if not legend_items:
        c.setFillColor(colors.HexColor("#94a3b8"))
        c.setFont(font_reg, 8.2)
        c.drawRightString(leg_right, leg_y - 20.0, shape_rtl("هنوز درسی ثبت نشده است."))
    else:
        row_pitch = min(16.5, 98.0 / max(1, len(legend_items)))
        full_bar_w = max(80.0, (leg_right - 13.0) - leg_left)
        for s_name, s_mins, s_pct, col_hex in legend_items:
            # Color swatch square
            c.setFillColor(colors.HexColor(col_hex))
            c.roundRect(leg_right - 8.0, leg_y - 1.5, 8.0, 8.0, 2, stroke=0, fill=1)
            # Shortened subject name
            display_name = s_name if len(s_name) <= 24 else (s_name[:23] + "…")
            c.setFillColor(colors.HexColor("#1e293b"))
            c.setFont(font_bold, 7.6)
            c.drawRightString(leg_right - 12.5, leg_y, shape_rtl(display_name))
            # Duration + percent on left of top row
            c.setFillColor(colors.HexColor("#475569"))
            c.setFont(font_reg, 7.0)
            c.drawString(leg_left, leg_y, shape_rtl(f"{_format_pct_persian(s_pct)}  |  {_format_duration_short(s_mins)}"))
            # Full-width thin progress bar cleanly underneath text row
            bar_y = leg_y - 5.2
            c.setFillColor(colors.HexColor("#f1f5f9"))
            c.roundRect(leg_left, bar_y, full_bar_w, 2.8, 1.4, stroke=0, fill=1)
            fill_w = max(2.0, full_bar_w * min(1.0, s_pct / 100.0)) if s_pct > 0 else 0.0
            if fill_w > 0:
                c.setFillColor(colors.HexColor(col_hex))
                c.roundRect(leg_left + full_bar_w - fill_w, bar_y, fill_w, 2.8, 1.4, stroke=0, fill=1)
            leg_y -= row_pitch

    # Left Card: Video vs Non-Video Donut Chart
    c.setFillColor(colors.white)
    c.setStrokeColor(colors.HexColor("#dbe5f0"))
    c.setLineWidth(0.9)
    c.roundRect(left_card_x, chart_y, left_card_w, chart_h, 9, stroke=1, fill=1)
    c.setFillColor(colors.HexColor("#0f172a"))
    c.setFont(font_bold, 9.2)
    c.drawRightString(left_card_x + left_card_w - 12.0, chart_top_y - 16.0, shape_rtl("نسبت ویدیو به غیر ویدیو در برنامه"))

    donut2_cx = left_card_x + 68.0
    donut2_cy = chart_y + (chart_h - 16.0) / 2.0
    _draw_donut_chart(
        c,
        donut2_cx,
        donut2_cy,
        outer_r=44.0,
        inner_r=24.0,
        segments=[
            (analytics["video_minutes"], "#8352ca"),
            (analytics["non_video_minutes"], "#3475d1"),
        ],
        center_top=_format_pct_persian(analytics["video_pct"]),
        center_sub="ویدیو",
        font_reg=font_reg,
        font_bold=font_bold,
    )

    info_x = donut2_cx + 58.0
    info_right = left_card_x + left_card_w - 12.0
    info_w = info_right - info_x

    # Two summary badges: Video vs Non-Video
    for idx_b, (title_b, pct_b, mins_b, bg_b, fg_b, dot_b) in enumerate((
        ("ویدیو / کلاس", analytics["video_pct"], analytics["video_minutes"], "#efe7ff", "#4c1d95", "#8352ca"),
        ("غیر ویدیویی", analytics["non_video_pct"], analytics["non_video_minutes"], "#e4efff", "#1e3a8a", "#3475d1"),
    )):
        by_b = chart_top_y - 50.0 - idx_b * 32.0
        c.setFillColor(colors.HexColor(bg_b))
        c.roundRect(info_x, by_b, info_w, 26.0, 6, stroke=0, fill=1)
        c.setFillColor(colors.HexColor(dot_b))
        c.circle(info_right - 9.0, by_b + 13.5, 3.6, stroke=0, fill=1)
        c.setFillColor(colors.HexColor(fg_b))
        c.setFont(font_bold, 8.0)
        c.drawRightString(info_right - 16.5, by_b + 15.0, shape_rtl(title_b))
        c.setFont(font_reg, 7.1)
        c.drawRightString(info_right - 16.5, by_b + 5.2, shape_rtl(format_duration_persian(mins_b) if mins_b else "۰ دقیقه"))
        c.setFont(font_bold, 9.2)
        c.drawString(info_x + 8.0, by_b + 9.5, shape_rtl(_format_pct_persian(pct_b)))

    # Sub-breakdown of non-video modes
    mm = analytics["mode_minutes"]
    sub_y = chart_y + 9.0
    c.setFillColor(colors.HexColor("#f8fafc"))
    c.setStrokeColor(colors.HexColor("#e2e8f0"))
    c.setLineWidth(0.6)
    c.roundRect(info_x, sub_y, info_w, 20.0, 5, stroke=1, fill=1)
    c.setFillColor(colors.HexColor("#334155"))
    c.setFont(font_reg, 6.7)
    sub_line = (
        f"تست: {_format_duration_short(mm['test'])}  |  "
        f"تشریحی: {_format_duration_short(mm['written'])}  |  "
        f"مطالعه: {_format_duration_short(mm['study'])}"
    )
    c.drawCentredString(info_x + info_w / 2.0, sub_y + 7.2, shape_rtl(sub_line))

    # Row 3: Per-Subject Breakdown & Heyva Konkoor Standard Time Table
    tbl_top_y = chart_y - 10.0
    col_widths = [206.0, 134.0, 82.0, 82.0, 134.0, usable_w - (206.0 + 134.0 + 82.0 + 82.0 + 134.0)]
    col_headers = [
        "نام درس",
        "سهم و زمان",
        "سوالات تستی",
        "سوالات تشریحی",
        "زمان هر سوال در برنامه",
        "زمان کنکور (سایت هیوا)",
    ]
    # Limit table rows on Page 2 cleanly; overflow subjects go on Page 3
    p2_subjects = subjects_list[:10]
    overflow_subjects = subjects_list[10:]
    row_h = 17.5
    tbl_title_h = 19.0
    tbl_head_h = 19.0
    tbl_body_h = max(1, len(p2_subjects)) * row_h
    tbl_total_h = tbl_title_h + tbl_head_h + tbl_body_h + 14.0
    tbl_bottom_y = tbl_top_y - tbl_total_h

    c.setFillColor(colors.white)
    c.setStrokeColor(colors.HexColor("#dbe5f0"))
    c.setLineWidth(0.9)
    c.roundRect(margin_x, tbl_bottom_y, usable_w, tbl_total_h, 9, stroke=1, fill=1)

    c.setFillColor(colors.HexColor("#0f172a"))
    c.setFont(font_bold, 9.0)
    c.drawRightString(margin_x + usable_w - 12.0, tbl_top_y - 14.0, shape_rtl("تفکیک دروس: تعداد سوالات تستی و تشریحی و مقایسه با زمان استاندارد کنکور"))

    # Column header band
    th_y = tbl_top_y - tbl_title_h - tbl_head_h
    c.setFillColor(colors.HexColor("#eef4ff"))
    c.rect(margin_x + 0.8, th_y, usable_w - 1.6, tbl_head_h, stroke=0, fill=1)
    curr_right = margin_x + usable_w
    for cw, hlabel in zip(col_widths, col_headers):
        cx_center = curr_right - cw / 2.0
        c.setFillColor(colors.HexColor("#1e3a8a"))
        c.setFont(font_bold, 7.6)
        c.drawCentredString(cx_center, th_y + 7.0, shape_rtl(hlabel))
        curr_right -= cw

    # Data rows
    ry = th_y
    if not p2_subjects:
        ry -= row_h
        c.setFillColor(colors.HexColor("#94a3b8"))
        c.setFont(font_reg, 8.2)
        c.drawCentredString(margin_x + usable_w / 2.0, ry + 6.5, shape_rtl("هنوز درسی برای تحلیل در این هفته ثبت نشده است."))
    else:
        for r_idx, item in enumerate(p2_subjects):
            ry -= row_h
            if r_idx % 2 == 1:
                c.setFillColor(colors.HexColor("#f8fafc"))
                c.rect(margin_x + 0.8, ry, usable_w - 1.6, row_h, stroke=0, fill=1)
            c.setStrokeColor(colors.HexColor("#e2e8f0"))
            c.setLineWidth(0.45)
            c.line(margin_x + 2.0, ry, margin_x + usable_w - 2.0, ry)

            konkoor_info = item["konkoor"]
            konkoor_txt = konkoor_info["display"] if konkoor_info else "عمومی / غیراختصاصی"
            vals = [
                item["subject"] if len(item["subject"]) <= 30 else item["subject"][:29] + "…",
                f"{_format_pct_persian(item['percent'])} ({_format_duration_short(item['minutes'])})",
                f"{to_persian_digits(item['test_count'])} تست" if item["test_count"] > 0 else "—",
                f"{to_persian_digits(item['written_count'])} سوال" if item["written_count"] > 0 else "—",
                item["planned_time_display"],
                konkoor_txt,
            ]
            curr_right = margin_x + usable_w
            for c_i, (cw, v_txt) in enumerate(zip(col_widths, vals)):
                if c_i == 0:
                    c.setFillColor(colors.HexColor(item["palette"]["accent"]))
                    c.roundRect(curr_right - 13.0, ry + 6.5, 6.0, 6.0, 1.5, stroke=0, fill=1)
                    c.setFillColor(colors.HexColor("#0f172a"))
                    c.setFont(font_bold, 7.6)
                    c.drawRightString(curr_right - 17.5, ry + 6.5, shape_rtl(v_txt))
                elif c_i == 5 and konkoor_info:
                    c.setFillColor(colors.HexColor("#0f766e"))
                    c.setFont(font_bold, 7.3)
                    c.drawCentredString(curr_right - cw / 2.0, ry + 6.5, shape_rtl(v_txt))
                else:
                    c.setFillColor(colors.HexColor("#334155"))
                    c.setFont(font_reg if c_i in (2, 3) and v_txt == "—" else font_bold, 7.4)
                    c.drawCentredString(curr_right - cw / 2.0, ry + 6.5, shape_rtl(v_txt))
                curr_right -= cw

    # Citation note inside table footer
    c.setFillColor(colors.HexColor("#64748b"))
    c.setFont(font_reg, 6.8)
    c.drawRightString(
        margin_x + usable_w - 10.0,
        tbl_bottom_y + 4.5,
        shape_rtl(f"منبع زمان استاندارد هر سوال در کنکور سراسری: سایت مشاوره تحصیلی {HEYVA_SOURCE_LABEL}"),
    )

    # Row 4: Exam Strategic Plan Card on Page 2 if space allows, otherwise Page 3
    if not strategy_on_separate_page:
        strat_top = tbl_bottom_y - 9.0
        _draw_exam_strategy_card(c, margin_x, strat_top, usable_w, exam_plan, font_reg, font_bold)
        _draw_page_footer(c, page_w, margin_x, margin_bottom, generated_str, analytics_page_idx, total_pages, font_reg)
    else:
        _draw_page_footer(c, page_w, margin_x, margin_bottom, generated_str, analytics_page_idx, total_pages, font_reg)
        c.showPage()

        # Page 3: Overflow subjects (if any) + Full Strategic Exam Plan
        p3_idx = analytics_page_idx + 1
        p3_hdr_y = _draw_analytics_header(
            c,
            page_w,
            page_h,
            margin_x,
            margin_top,
            usable_w,
            hdr_h_p2,
            logo_reader,
            "ادامه آمار دروس و برنامه راهبردی آزمون",
            student_meta_line,
            week_range_text,
            exam_plan.get("exam_name", "") if effective_exam else "",
            font_reg,
            font_bold,
        )
        curr_top = p3_hdr_y - 12.0
        if overflow_subjects:
            ov_h = 20.0 + 21.0 + len(overflow_subjects) * row_h + 12.0
            ov_bot = curr_top - ov_h
            c.setFillColor(colors.white)
            c.setStrokeColor(colors.HexColor("#dbe5f0"))
            c.roundRect(margin_x, ov_bot, usable_w, ov_h, 9, stroke=1, fill=1)
            c.setFillColor(colors.HexColor("#0f172a"))
            c.setFont(font_bold, 8.8)
            c.drawRightString(margin_x + usable_w - 12.0, curr_top - 14.0, shape_rtl("ادامه تفکیک دروس هفته"))
            th_y = curr_top - 20.0 - 21.0
            c.setFillColor(colors.HexColor("#eef4ff"))
            c.rect(margin_x + 0.8, th_y, usable_w - 1.6, 21.0, stroke=0, fill=1)
            cr = margin_x + usable_w
            for cw, hlabel in zip(col_widths, col_headers):
                c.setFillColor(colors.HexColor("#1e3a8a"))
                c.setFont(font_bold, 7.6)
                c.drawCentredString(cr - cw / 2.0, th_y + 7.0, shape_rtl(hlabel))
                cr -= cw
            ry = th_y
            for r_idx, item in enumerate(overflow_subjects):
                ry -= row_h
                if r_idx % 2 == 1:
                    c.setFillColor(colors.HexColor("#f8fafc"))
                    c.rect(margin_x + 0.8, ry, usable_w - 1.6, row_h, stroke=0, fill=1)
                konkoor_info = item["konkoor"]
                vals = [
                    item["subject"],
                    f"{_format_pct_persian(item['percent'])} ({_format_duration_short(item['minutes'])})",
                    f"{to_persian_digits(item['test_count'])} تست" if item["test_count"] > 0 else "—",
                    f"{to_persian_digits(item['written_count'])} سوال" if item["written_count"] > 0 else "—",
                    item["planned_time_display"],
                    konkoor_info["display"] if konkoor_info else "عمومی / غیراختصاصی",
                ]
                cr = margin_x + usable_w
                for c_i, (cw, v_txt) in enumerate(zip(col_widths, vals)):
                    c.setFillColor(colors.HexColor("#0f766e" if c_i == 5 and konkoor_info else "#334155"))
                    c.setFont(font_bold if c_i in (0, 5) else font_reg, 7.4)
                    if c_i == 0:
                        c.drawRightString(cr - 14.0, ry + 6.5, shape_rtl(v_txt))
                    else:
                        c.drawCentredString(cr - cw / 2.0, ry + 6.5, shape_rtl(v_txt))
                    cr -= cw
            curr_top = ov_bot - 14.0

        _draw_exam_strategy_card(c, margin_x, curr_top, usable_w, exam_plan, font_reg, font_bold)
        _draw_page_footer(c, page_w, margin_x, margin_bottom, generated_str, p3_idx, total_pages, font_reg)

    c.save()
    return buffer.getvalue()


def generate_study_report_pdf(
    *,
    student,
    consultant_name: str,
    reports,
    period_label: str = "",
    feedbacks=None,
) -> bytes:
    """Render a portrait A4 Persian RTL study report PDF grouped by date with KPI summary and optional feedback."""
    font_reg, font_bold = _ensure_fonts()
    page_w, page_h = A4  # portrait (595.28 x 841.89 pt) - ideal for Telegram mobile viewing
    margin_x = 24.0
    margin_top = 22.0
    margin_bottom = 22.0
    usable_w = page_w - 2 * margin_x
    footer_h = 18.0
    content_bottom_y = margin_bottom + footer_h + 6.0

    reports_list = list(reports or [])
    feedbacks_list = list(feedbacks or [])

    feedbacks_by_date: dict[date, list] = {}
    for fb in feedbacks_list:
        d = getattr(fb, "study_date", None)
        if d:
            feedbacks_by_date.setdefault(d, []).append(fb)

    grouped_by_date: dict[date, list] = {}
    for r in reports_list:
        d = getattr(r, "study_date", None)
        if d:
            grouped_by_date.setdefault(d, []).append(r)

    sorted_dates = sorted(grouped_by_date.keys(), reverse=True)
    total_minutes = sum(int(getattr(r, "minutes", 0) or 0) for r in reports_list)
    total_tests = sum(int(getattr(r, "test_count", 0) or 0) for r in reports_list)
    total_records = len(reports_list)
    total_days = len(sorted_dates)

    grade_labels = dict(getattr(student, "GRADE_CHOICES", ()))
    major_labels = dict(getattr(student, "MAJOR_CHOICES", ()))
    student_name = (getattr(student, "full_name", "") or getattr(student, "phone", "") or "دانش‌آموز").strip()
    student_phone = (getattr(student, "phone", "") or "").strip()

    meta_parts = [f"دانش‌آموز: {student_name}"]
    if student_phone:
        meta_parts.append(f"شماره: {student_phone}")
    if getattr(student, "grade", ""):
        meta_parts.append(grade_labels.get(student.grade, student.grade))
    if getattr(student, "major", ""):
        meta_parts.append(f"رشته {major_labels.get(student.major, student.major)}")
    if consultant_name:
        meta_parts.append(f"مشاور: {consultant_name}")
    student_meta_line = "  |  ".join(meta_parts)

    if not period_label:
        if len(sorted_dates) == 1:
            d0 = sorted_dates[0]
            wd_name = WEEKDAY_NAMES[(d0.weekday() + 2) % 7]
            period_label = f"{wd_name} {format_jalali_day(d0, with_year=True)}"
        elif len(sorted_dates) > 1:
            period_label = (
                f"از {format_jalali_day(sorted_dates[-1], with_year=True)} "
                f"تا {format_jalali_day(sorted_dates[0], with_year=True)}"
            )
        else:
            period_label = "بدون گزارش ثبت‌شده"

    logo_path = Path(settings.BASE_DIR).parent / "assets" / "images" / "logo.png"
    logo_reader = None
    if logo_path.is_file():
        try:
            logo_reader = ImageReader(str(logo_path))
        except Exception:
            logo_reader = None

    # Pre-build vertical blocks (day header, report row cards, feedback cards)
    blocks = []
    inner_w = usable_w - 28.0
    color_idx = 0
    if not sorted_dates:
        blocks.append({"kind": "empty", "height": 58.0})
    else:
        for d in sorted_dates:
            day_rows = grouped_by_date[d]
            day_mins = sum(int(getattr(r, "minutes", 0) or 0) for r in day_rows)
            day_tests = sum(int(getattr(r, "test_count", 0) or 0) for r in day_rows)
            wd_name = WEEKDAY_NAMES[(d.weekday() + 2) % 7]
            blocks.append({
                "kind": "day_header",
                "height": 28.0,
                "date_label": f"{wd_name}  —  {format_jalali_day(d, with_year=True)}",
                "summary": (
                    f"{format_duration_persian(day_mins)}"
                    + (f"  |  {to_persian_digits(day_tests)} تست" if day_tests else "")
                    + f"  |  {to_persian_digits(len(day_rows))} مورد"
                ),
            })
            for r in day_rows:
                palette = PLANNER_COLORS[COLOR_KEYS[color_idx % len(COLOR_KEYS)]]
                color_idx += 1
                subj = (getattr(r, "subject", "") or "درس").strip()
                topic = (getattr(r, "topic", "") or "").strip()
                title_txt = f"{subj} — {topic}" if topic else subj
                if int(getattr(r, "manual_edits", 0) or 0) > 0:
                    title_txt += " (اصلاح دستی)"
                title_lines = wrap_rtl_lines(title_txt, font_bold, 9.6, inner_w - 140.0, max_lines=3)
                note_lines = wrap_rtl_lines(getattr(r, "notes", "") or "", font_reg, 8.2, inner_w, max_lines=10)
                title_h = max(1, len(title_lines)) * 13.0
                note_h = (len(note_lines) * 11.2 + 5.0) if note_lines else 0.0
                card_h = 8.0 + max(title_h, 16.0) + note_h + 8.0
                blocks.append({
                    "kind": "report_card",
                    "height": card_h,
                    "palette": palette,
                    "title_lines": title_lines,
                    "note_lines": note_lines,
                    "duration": format_duration_persian(int(getattr(r, "minutes", 0) or 0)),
                    "tests": int(getattr(r, "test_count", 0) or 0),
                })
            for fb in feedbacks_by_date.get(d, []):
                fb_text = (getattr(fb, "feedback_text", "") or "").strip()
                if getattr(fb, "voice_file", None):
                    dur = int(getattr(fb, "voice_duration", 0) or 0)
                    fb_text = (fb_text + f" [پیام صوتی: {to_persian_digits(dur)} ثانیه]").strip()
                fb_lines = wrap_rtl_lines(f"بازخورد مشاور: {fb_text}", font_reg, 8.1, inner_w, max_lines=8)
                fb_h = 6.0 + max(1, len(fb_lines)) * 11.2 + 6.0
                blocks.append({
                    "kind": "feedback",
                    "height": fb_h,
                    "lines": fb_lines,
                })

    # Paginate blocks
    full_header_h = 74.0
    kpi_h = 46.0
    compact_header_h = 40.0

    pages = []
    idx = 0
    page_num = 1
    while idx < len(blocks):
        top_offset = (full_header_h + 10.0 + kpi_h + 12.0) if page_num == 1 else (compact_header_h + 12.0)
        avail_h = (page_h - margin_top - top_offset) - content_bottom_y
        page_blocks = []
        used_h = 0.0
        while idx < len(blocks):
            blk = blocks[idx]
            gap = 6.0 if page_blocks else 0.0
            if blk["kind"] == "day_header" and page_blocks and idx + 1 < len(blocks):
                # Keep day header with at least its first card
                if used_h + gap + blk["height"] + 6.0 + blocks[idx + 1]["height"] > avail_h:
                    break
            if page_blocks and used_h + gap + blk["height"] > avail_h:
                break
            page_blocks.append(blk)
            used_h += gap + blk["height"]
            idx += 1
        pages.append(page_blocks)
        page_num += 1

    now_local = timezone.localtime(timezone.now())
    generated_str = f"تاریخ دریافت: {format_jalali_day(now_local.date(), with_year=True)}  |  paye.academy"

    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=A4)
    c.setTitle(f"گزارش کار مطالعه {student_name}")
    c.setAuthor("آکادمی پایه")

    total_pages = len(pages)
    for p_idx, page_blocks in enumerate(pages, start=1):
        if p_idx == 1:
            hdr_y = page_h - margin_top - full_header_h
            c.setFillColor(colors.HexColor("#f8fafc"))
            c.setStrokeColor(colors.HexColor("#dbe5f0"))
            c.setLineWidth(1)
            c.roundRect(margin_x, hdr_y, usable_w, full_header_h, 10, stroke=1, fill=1)

            c.setFillColor(colors.HexColor("#0b3dff"))
            c.roundRect(margin_x + usable_w - 5.0, hdr_y + 7.0, 4.0, full_header_h - 14.0, 2, stroke=0, fill=1)

            right_edge = margin_x + usable_w - 14.0
            if logo_reader is not None:
                iw, ih = logo_reader.getSize()
                target_h = 34.0
                target_w = (iw / ih) * target_h if ih else 56.0
                logo_x = right_edge - target_w
                logo_y = hdr_y + (full_header_h - target_h) / 2.0
                c.drawImage(logo_reader, logo_x, logo_y, width=target_w, height=target_h, mask="auto")
                right_edge = logo_x - 10.0

            c.setFillColor(colors.HexColor("#0f172a"))
            c.setFont(font_bold, 13.0)
            c.drawRightString(right_edge, hdr_y + full_header_h - 24.0, shape_rtl("گزارش کار مطالعهٔ دانش‌آموز"))

            meta_lines = wrap_rtl_lines(student_meta_line, font_reg, 8.6, right_edge - margin_x - 16.0, max_lines=2)
            for li, line in enumerate(meta_lines):
                c.setFillColor(colors.HexColor("#334155"))
                c.setFont(font_reg, 8.6)
                c.drawRightString(right_edge, hdr_y + full_header_h - 42.0 - li * 12.0, line)

            # Period pill on bottom-left of header? Wait: keep crisp row below title
            period_txt = shape_rtl(f"بازه: {period_label}")
            pw = min(220.0, max(120.0, pdfmetrics.stringWidth(period_txt, font_bold, 8.0) + 18.0))
            c.setFillColor(colors.HexColor("#eaf1ff"))
            c.setStrokeColor(colors.HexColor("#bfdbfe"))
            c.setLineWidth(0.7)
            c.roundRect(margin_x + 12.0, hdr_y + full_header_h - 26.0, pw, 18.0, 6, stroke=1, fill=1)
            c.setFillColor(colors.HexColor("#0834d6"))
            c.setFont(font_bold, 8.0)
            c.drawCentredString(margin_x + 12.0 + pw / 2.0, hdr_y + full_header_h - 19.5, period_txt)

            # KPI summary strip
            kpi_y = hdr_y - 10.0 - kpi_h
            kpis = [
                ("مجموع زمان مطالعه", format_duration_persian(total_minutes), "#e4efff", "#1e40af"),
                ("مجموع تست‌ها", f"{to_persian_digits(total_tests)} تست", "#e3f7ec", "#14532d"),
                ("تعداد گزارش‌ها", f"{to_persian_digits(total_records)} مورد", "#efe7ff", "#4c1d95"),
                ("روزهای دارای گزارش", f"{to_persian_digits(total_days)} روز", "#fff4c9", "#713f12"),
            ]
            gap = 8.0
            kw = (usable_w - gap * 3) / 4.0
            for ki, (label, val, bg_hex, fg_hex) in enumerate(kpis):
                kx = margin_x + (3 - ki) * (kw + gap)
                c.setFillColor(colors.HexColor(bg_hex))
                c.setStrokeColor(colors.HexColor("#dbe5f0"))
                c.setLineWidth(0.6)
                c.roundRect(kx, kpi_y, kw, kpi_h, 8, stroke=1, fill=1)
                c.setFillColor(colors.HexColor("#475569"))
                c.setFont(font_reg, 7.6)
                c.drawCentredString(kx + kw / 2.0, kpi_y + kpi_h - 15.0, shape_rtl(label))
                c.setFillColor(colors.HexColor(fg_hex))
                c.setFont(font_bold, 10.2)
                c.drawCentredString(kx + kw / 2.0, kpi_y + 11.5, shape_rtl(val))

            curr_y = kpi_y - 12.0
        else:
            hdr_y = page_h - margin_top - compact_header_h
            c.setFillColor(colors.HexColor("#f8fafc"))
            c.setStrokeColor(colors.HexColor("#dbe5f0"))
            c.setLineWidth(0.8)
            c.roundRect(margin_x, hdr_y, usable_w, compact_header_h, 8, stroke=1, fill=1)
            c.setFillColor(colors.HexColor("#0f172a"))
            c.setFont(font_bold, 10.2)
            c.drawRightString(
                margin_x + usable_w - 14.0,
                hdr_y + 15.0,
                shape_rtl(f"ادامه گزارش کار مطالعه · {student_name} (صفحه {to_persian_digits(p_idx)})"),
            )
            c.setFillColor(colors.HexColor("#475569"))
            c.setFont(font_reg, 8.2)
            c.drawString(margin_x + 14.0, hdr_y + 15.5, shape_rtl(period_label))
            curr_y = hdr_y - 12.0

        for blk in page_blocks:
            bh = blk["height"]
            by = curr_y - bh
            kind = blk["kind"]

            if kind == "empty":
                c.setFillColor(colors.HexColor("#f8fafc"))
                c.setStrokeColor(colors.HexColor("#cbd5e1"))
                c.roundRect(margin_x, by, usable_w, bh, 8, stroke=1, fill=1)
                c.setFillColor(colors.HexColor("#64748b"))
                c.setFont(font_reg, 10.0)
                c.drawCentredString(margin_x + usable_w / 2.0, by + 25.0, shape_rtl("هنوز گزارشی در این بازه ثبت نشده است."))
            elif kind == "day_header":
                c.setFillColor(colors.HexColor("#eef4ff"))
                c.setStrokeColor(colors.HexColor("#c7d9ff"))
                c.setLineWidth(0.7)
                c.roundRect(margin_x, by, usable_w, bh, 6, stroke=1, fill=1)
                c.setFillColor(colors.HexColor("#0f172a"))
                c.setFont(font_bold, 9.6)
                c.drawRightString(margin_x + usable_w - 12.0, by + 9.5, shape_rtl(blk["date_label"]))
                c.setFillColor(colors.HexColor("#1d4ed8"))
                c.setFont(font_bold, 8.4)
                c.drawString(margin_x + 12.0, by + 9.8, shape_rtl(blk["summary"]))
            elif kind == "report_card":
                pal = blk["palette"]
                c.setFillColor(colors.HexColor(pal["bg"]))
                c.setStrokeColor(colors.HexColor(pal["border"]))
                c.setLineWidth(0.75)
                c.roundRect(margin_x, by, usable_w, bh, 7, stroke=1, fill=1)
                # Right accent stripe
                c.setFillColor(colors.HexColor(pal["accent"]))
                c.roundRect(margin_x + usable_w - 4.5, by + 4.0, 3.5, bh - 8.0, 1.5, stroke=0, fill=1)

                # Duration & test pill on the left
                stat_str = blk["duration"] + (f" | {to_persian_digits(blk['tests'])} تست" if blk["tests"] else "")
                stat_rtl = shape_rtl(stat_str)
                pill_w = min(155.0, max(82.0, pdfmetrics.stringWidth(stat_rtl, font_bold, 7.6) + 16.0))
                pill_x = margin_x + 10.0
                pill_y = curr_y - 23.0
                c.setFillColor(colors.HexColor(pal["pill_bg"]))
                c.roundRect(pill_x, pill_y, pill_w, 16.0, 5, stroke=0, fill=1)
                c.setFillColor(colors.HexColor(pal["pill_fg"]))
                c.setFont(font_bold, 7.6)
                c.drawCentredString(pill_x + pill_w / 2.0, pill_y + 4.8, stat_rtl)

                # Title lines on the right
                tx = margin_x + usable_w - 13.0
                ty = curr_y - 17.5
                c.setFillColor(colors.HexColor(pal["title"]))
                c.setFont(font_bold, 9.6)
                for line in blk["title_lines"]:
                    c.drawRightString(tx, ty, line)
                    ty -= 13.0

                if blk["note_lines"]:
                    ty -= 2.0
                    c.setFillColor(colors.HexColor("#334155"))
                    c.setFont(font_reg, 8.2)
                    for line in blk["note_lines"]:
                        c.drawRightString(tx, ty, line)
                        ty -= 11.2
            elif kind == "feedback":
                c.setFillColor(colors.HexColor("#f0fdf4"))
                c.setStrokeColor(colors.HexColor("#bbf7d0"))
                c.setLineWidth(0.7)
                c.roundRect(margin_x + 10.0, by, usable_w - 10.0, bh, 6, stroke=1, fill=1)
                ty = curr_y - 14.0
                c.setFillColor(colors.HexColor("#166534"))
                c.setFont(font_reg, 8.1)
                for line in blk["lines"]:
                    c.drawRightString(margin_x + usable_w - 12.0, ty, line)
                    ty -= 11.2

            curr_y = by - 6.0

        # Footer
        c.setFillColor(colors.HexColor("#64748b"))
        c.setFont(font_reg, 7.8)
        c.drawRightString(page_w - margin_x, margin_bottom, shape_rtl(generated_str))
        c.drawString(
            margin_x,
            margin_bottom,
            shape_rtl(f"صفحه {to_persian_digits(p_idx)} از {to_persian_digits(total_pages)}"),
        )

        if p_idx < total_pages:
            c.showPage()

    c.save()
    return buffer.getvalue()

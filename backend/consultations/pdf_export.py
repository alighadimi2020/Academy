"""Vector RTL Persian PDF exporter for weekly study schedules."""
from datetime import date, timedelta
from io import BytesIO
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
    if mode == "test":
        return f"حل تست ({to_persian_digits(tests)} تست)"
    if mode == "written":
        label = "حل تشریحی"
    else:
        label = "مطالعهٔ درس‌نامه"
    if tests > 0:
        label += f" · {to_persian_digits(tests)} تست"
    return label


def _session_palette(session):
    color_key = getattr(session, "color", "") or ""
    if color_key in PLANNER_COLORS:
        return PLANNER_COLORS[color_key]
    fallback_key = COLOR_KEYS[(getattr(session, "id", 0) or 0) % len(COLOR_KEYS)]
    return PLANNER_COLORS[fallback_key]


def _prepare_card(session, inner_width: float, font_reg: str, font_bold: str):
    title_lines = wrap_rtl_lines(session.subject or "درس بدون عنوان", font_bold, 8.5, inner_width, max_lines=4)
    mode_text = shape_rtl(_session_mode_label(session))
    time_text = format_duration_persian(getattr(session, "planned_minutes", 0))
    if getattr(session, "start_time", None) and getattr(session, "end_time", None):
        time_text += f" ({session.start_time.strftime('%H:%M')} تا {session.end_time.strftime('%H:%M')})"
    time_lines = wrap_rtl_lines(f"زمان: {time_text}", font_bold, 7.3, inner_width, max_lines=2)
    note_lines = wrap_rtl_lines(getattr(session, "instructions", "") or "", font_reg, 7.2, inner_width, max_lines=8)

    # Compute exact visual height for card layout
    top_pad = 6.5
    bottom_pad = 6.5
    title_h = max(1, len(title_lines)) * 11.2
    pill_h = 14.5
    time_h = max(1, len(time_lines)) * 10.0
    note_h = (len(note_lines) * 9.8 + 3.0) if note_lines else 0.0
    gaps = 3.5 + 3.5 + (2.5 if note_lines else 0.0)
    total_h = top_pad + title_h + gaps + pill_h + time_h + note_h + bottom_pad

    return {
        "palette": _session_palette(session),
        "title_lines": title_lines,
        "mode_text": mode_text,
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

    cursor_y += 1.5
    # Mode & tests pill
    pill_w = min(w - 16.0, max(38.0, pdfmetrics.stringWidth(card["mode_text"], font_bold, 7.3) + 12.0))
    pill_y = cursor_y - 10.5
    c.setFillColor(colors.HexColor(pal["pill_bg"]))
    c.roundRect(right_x - pill_w, pill_y, pill_w, 13.0, 4, stroke=0, fill=1)
    c.setFillColor(colors.HexColor(pal["pill_fg"]))
    c.setFont(font_bold, 7.3)
    c.drawRightString(right_x - 5.5, pill_y + 3.6, card["mode_text"])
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
) -> bytes:
    """Render a landscape A4 Persian RTL weekly planner PDF with exact card colors and metadata."""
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
    generated_str = f"تاریخ دریافت: {format_jalali_day(now_local.date(), with_year=True)} · paye.academy"

    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=landscape(A4))
    c.setTitle(f"برنامه هفتگی {student_name}")
    c.setAuthor("آکادمی پایه")

    total_pages = len(pages)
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
        c.setFillColor(colors.HexColor("#64748b"))
        c.setFont(font_reg, 7.8)
        c.drawRightString(page_w - margin_x, margin_bottom, shape_rtl(generated_str))
        c.drawString(
            margin_x,
            margin_bottom,
            shape_rtl(f"صفحه {to_persian_digits(page_idx)} از {to_persian_digits(total_pages)}"),
        )

        if page_idx < total_pages:
            c.showPage()

    c.save()
    return buffer.getvalue()

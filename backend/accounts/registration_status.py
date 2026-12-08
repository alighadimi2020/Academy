"""Helpers for inspecting student registration and profile completeness."""
from .models import User

MAJOR_GRADES = {"10", "11", "12", "graduate"}


def _evaluate_fields(grade_val: str, field_defs):
    filled_fields = []
    missing_fields = []
    for key, label, raw_val, display_val in field_defs:
        if key == "major" and grade_val not in MAJOR_GRADES:
            continue
        cleaned = str(raw_val or "").strip()
        if cleaned:
            filled_fields.append({
                "key": key,
                "label": label,
                "value": str(display_val if display_val is not None else cleaned),
            })
        else:
            missing_fields.append({
                "key": key,
                "label": label,
            })
    return filled_fields, missing_fields


def get_student_profile_status(user) -> dict:
    """Return filled/missing profile fields and completion stats for a registered student."""
    grade_labels = dict(User.GRADE_CHOICES)
    major_labels = dict(User.MAJOR_CHOICES)
    gender_labels = dict(User.GENDER_CHOICES)

    grade_val = (user.grade or "").strip()
    major_val = (user.major or "").strip()
    gender_val = (user.gender or "").strip()

    field_defs = [
        ("full_name", "نام و نام خانوادگی", user.full_name, user.full_name),
        ("phone", "شماره موبایل", user.phone, user.phone),
        ("grade", "پایه تحصیلی", grade_val, grade_labels.get(grade_val, grade_val)),
        ("major", "رشته تحصیلی", major_val, major_labels.get(major_val, major_val)),
        ("gender", "جنسیت", gender_val, gender_labels.get(gender_val, gender_val)),
        ("parent_phone", "شماره موبایل والد", user.parent_phone, user.parent_phone),
        ("national_id", "کد ملی", user.national_id, user.national_id),
        ("email", "ایمیل", user.email, user.email),
    ]

    filled_fields, missing_fields = _evaluate_fields(grade_val, field_defs)
    total_fields = len(filled_fields) + len(missing_fields)
    completion_percent = int(round((len(filled_fields) / total_fields) * 100)) if total_fields else 100
    is_complete = len(missing_fields) == 0

    return {
        "filled_fields": filled_fields,
        "missing_fields": missing_fields,
        "total_fields": total_fields,
        "filled_count": len(filled_fields),
        "completion_percent": completion_percent,
        "registration_status": "complete" if is_complete else "incomplete_profile",
        "registration_status_label": "تکمیل شده" if is_complete else "پروفایل ناقص",
    }


def get_unverified_signup_status(otp) -> dict:
    """Return filled/missing fields for a SignupOTP record that never verified SMS OTP."""
    grade_labels = dict(User.GRADE_CHOICES)
    major_labels = dict(User.MAJOR_CHOICES)
    gender_labels = dict(User.GENDER_CHOICES)

    grade_val = (otp.grade or "").strip()
    major_val = (otp.major or "").strip()
    gender_val = (otp.gender or "").strip()

    field_defs = [
        ("full_name", "نام و نام خانوادگی", otp.full_name, otp.full_name),
        ("phone", "شماره موبایل", otp.phone, otp.phone),
        ("grade", "پایه تحصیلی", grade_val, grade_labels.get(grade_val, grade_val)),
        ("major", "رشته تحصیلی", major_val, major_labels.get(major_val, major_val)),
        ("gender", "جنسیت", gender_val, gender_labels.get(gender_val, gender_val)),
        ("parent_phone", "شماره موبایل والد", otp.parent_phone, otp.parent_phone),
        ("national_id", "کد ملی", otp.national_id, otp.national_id),
        ("email", "ایمیل", otp.email, otp.email),
    ]

    filled_fields, missing_fields = _evaluate_fields(grade_val, field_defs)
    missing_fields.insert(0, {"key": "otp_verified", "label": "تایید کد پیامکی (OTP)"})

    total_fields = len(filled_fields) + len(missing_fields)
    completion_percent = int(round((len(filled_fields) / total_fields) * 100)) if total_fields else 0

    return {
        "filled_fields": filled_fields,
        "missing_fields": missing_fields,
        "total_fields": total_fields,
        "filled_count": len(filled_fields),
        "completion_percent": completion_percent,
        "registration_status": "unverified_otp",
        "registration_status_label": "تایید پیامکی نشده (ثبت‌نام نیمه‌کاره)",
    }

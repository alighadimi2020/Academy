import json

from django import forms
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import ReadOnlyPasswordHashField
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils.html import format_html

from .models import AuditEvent, LoginAttemptLog, PasswordResetOTP, SignupOTP, SignupSMSLog, User
from .registration_status import MAJOR_GRADES, get_student_profile_status, get_unverified_signup_status


def _can_view_security_logs(user) -> bool:
    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and (user.is_superuser or (user.is_staff and getattr(user, "role", "") in {"manager", "admin"}))
    )


class RegistrationCompletionFilter(admin.SimpleListFilter):
    title = "وضعیت تکمیل ثبت‌نام"
    parameter_name = "registration_status"

    def lookups(self, request, model_admin):
        return (
            ("incomplete", "پروفایل ناقص (نیاز به تماس)"),
            ("complete", "ثبت‌نام کامل"),
        )

    def queryset(self, request, queryset):
        incomplete_q = (
            Q(full_name="")
            | Q(phone="")
            | Q(grade="")
            | Q(gender="")
            | Q(parent_phone="")
            | Q(national_id="")
            | Q(email="")
            | (Q(grade__in=MAJOR_GRADES) & Q(major=""))
        )
        if self.value() == "incomplete":
            return queryset.filter(role="student").filter(incomplete_q)
        if self.value() == "complete":
            return queryset.filter(role="student").exclude(incomplete_q)
        return queryset


class UnverifiedLeadFilter(admin.SimpleListFilter):
    title = "وضعیت تایید پیامکی"
    parameter_name = "lead_status"

    def lookups(self, request, model_admin):
        return (
            ("unverified_lead", "تایید پیامکی نشده / بدون حساب (نیاز به تماس)"),
            ("completed", "تایید و ثبت‌نام‌شده"),
        )

    def queryset(self, request, queryset):
        registered_phones = User.objects.values_list("phone", flat=True)
        if self.value() == "unverified_lead":
            return queryset.filter(consumed_at__isnull=True).exclude(phone__in=registered_phones)
        if self.value() == "completed":
            return queryset.filter(Q(consumed_at__isnull=False) | Q(phone__in=registered_phones))
        return queryset


class CustomUserCreationForm(forms.ModelForm):
    password1 = forms.CharField(label="رمز عبور", widget=forms.PasswordInput)
    password2 = forms.CharField(label="تکرار رمز عبور", widget=forms.PasswordInput)

    class Meta:
        model = User
        fields = ("phone", "full_name", "role", "email", "is_staff", "is_active")

    def clean_password2(self):
        p1 = self.cleaned_data.get("password1")
        p2 = self.cleaned_data.get("password2")
        if p1 and p2 and p1 != p2:
            raise ValidationError("تکرار رمز عبور یکسان نیست.")
        return p2

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password1"])
        if commit:
            user.save()
        return user


class CustomUserChangeForm(forms.ModelForm):
    password = ReadOnlyPasswordHashField(
        label="رمز عبور",
        help_text="رمزهای عبور با الگوریتم امن هش ذخیره شده‌اند.",
    )

    class Meta:
        model = User
        fields = "__all__"


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    add_form = CustomUserCreationForm
    form = CustomUserChangeForm
    ordering = ("-date_joined", "phone")

    list_display = (
        "phone",
        "full_name",
        "role",
        "parent_phone",
        "registration_status_badge",
        "completion_percent_display",
        "missing_fields_summary",
        "is_active",
        "date_joined",
    )

    list_filter = (
        RegistrationCompletionFilter,
        "role",
        "is_active",
        "grade",
        "major",
        "is_staff",
        "is_superuser",
    )

    search_fields = (
        "phone",
        "full_name",
        "parent_phone",
        "national_id",
        "email",
    )

    readonly_fields = (
        "last_login",
        "date_joined",
        "registration_status_badge",
        "completion_percent_display",
        "filled_fields_summary",
        "missing_fields_summary",
    )

    fieldsets = (
        (
            "اطلاعات ورود",
            {
                "fields": (
                    "phone",
                    "password",
                )
            },
        ),
        (
            "اطلاعات شخصی",
            {
                "fields": (
                    "full_name",
                    "parent_phone",
                    "email",
                    "national_id",
                    "gender",
                )
            },
        ),
        (
            "اطلاعات تحصیلی",
            {
                "fields": (
                    "grade",
                    "major",
                )
            },
        ),
        (
            "وضعیت تکمیل ثبت‌نام",
            {
                "fields": (
                    "registration_status_badge",
                    "completion_percent_display",
                    "filled_fields_summary",
                    "missing_fields_summary",
                )
            },
        ),
        (
            "نقش و دسترسی",
            {
                "fields": (
                    "role",
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                )
            },
        ),
        (
            "اطلاعات زمانی",
            {
                "fields": (
                    "last_login",
                    "date_joined",
                )
            },
        ),
    )

    add_fieldsets = (
        (
            "ایجاد کاربر جدید",
            {
                "classes": ("wide",),
                "fields": (
                    "phone",
                    "full_name",
                    "role",
                    "email",
                    "password1",
                    "password2",
                    "is_staff",
                    "is_active",
                ),
            },
        ),
    )

    def has_module_permission(self, request):
        return super().has_module_permission(request) or _can_view_security_logs(request.user)

    def has_view_permission(self, request, obj=None):
        return super().has_view_permission(request, obj=obj) or _can_view_security_logs(request.user)

    @admin.display(description="وضعیت ثبت‌نام")
    def registration_status_badge(self, obj):
        if obj.role != "student":
            return format_html(
                '<span style="color:#64748b;font-weight:600;">{}</span>',
                obj.get_role_display(),
            )
        status = get_student_profile_status(obj)
        if status["registration_status"] == "complete":
            return format_html(
                '<span style="background:#dcfce7;color:#15803d;padding:2px 8px;border-radius:99px;font-weight:700;">{}</span>',
                status["registration_status_label"],
            )
        return format_html(
            '<span style="background:#fef3c7;color:#b45309;padding:2px 8px;border-radius:99px;font-weight:700;">{}</span>',
            status["registration_status_label"],
        )

    @admin.display(description="درصد تکمیل")
    def completion_percent_display(self, obj):
        if obj.role != "student":
            return "-"
        status = get_student_profile_status(obj)
        return f"{status['completion_percent']}%"

    @admin.display(description="اطلاعات پرشده")
    def filled_fields_summary(self, obj):
        if obj.role != "student":
            return "-"
        status = get_student_profile_status(obj)
        return " | ".join(f"{item['label']}: {item['value']}" for item in status["filled_fields"]) or "موردی ثبت نشده"

    @admin.display(description="اطلاعات ناقص")
    def missing_fields_summary(self, obj):
        if obj.role != "student":
            return "-"
        status = get_student_profile_status(obj)
        if not status["missing_fields"]:
            return "کامل است"
        return "، ".join(item["label"] for item in status["missing_fields"])


class ReadOnlySecurityAdmin(admin.ModelAdmin):
    actions = None

    def has_module_permission(self, request):
        return _can_view_security_logs(request.user)

    def has_view_permission(self, request, obj=None):
        return _can_view_security_logs(request.user)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuditEvent)
class AuditEventAdmin(ReadOnlySecurityAdmin):
    list_display = (
        "created_at",
        "actor_display",
        "actor_role_display",
        "category",
        "action",
        "outcome",
        "subject",
        "ip_address",
        "details_summary",
    )
    list_filter = ("category", "outcome", "actor__role", "created_at")
    search_fields = ("actor__full_name", "actor__phone", "subject", "action", "ip_address", "user_agent")
    date_hierarchy = "created_at"
    ordering = ("-created_at", "-id")
    list_select_related = ("actor",)
    readonly_fields = (
        "created_at",
        "actor",
        "category",
        "action",
        "outcome",
        "subject",
        "ip_address",
        "user_agent",
        "details",
    )
    fields = readonly_fields

    @admin.display(description="کاربر")
    def actor_display(self, obj):
        if not obj.actor:
            return obj.subject or "ناشناس"
        name = obj.actor.full_name or obj.actor.phone
        return f"{name} ({obj.actor.phone})"

    @admin.display(description="نقش")
    def actor_role_display(self, obj):
        if not obj.actor:
            return obj.details.get("actor_role", "anonymous") if isinstance(obj.details, dict) else "anonymous"
        return obj.actor.get_role_display()

    @admin.display(description="جزئیات درخواست")
    def details_summary(self, obj):
        if not isinstance(obj.details, dict) or not obj.details:
            return "-"
        method = obj.details.get("method", "")
        path = obj.details.get("path", "")
        status = obj.details.get("status", "")
        if path:
            summary = f"{method} {path} [{status}]".strip()
            return summary[:120]
        return json.dumps(obj.details, ensure_ascii=False)[:120]


@admin.register(SignupSMSLog)
class SignupSMSLogAdmin(ReadOnlySecurityAdmin):
    list_display = ("created_at", "purpose", "phone", "ip_address", "succeeded", "provider_rec_id")
    list_filter = ("purpose", "succeeded", "created_at")
    search_fields = ("phone", "ip_address", "provider_rec_id", "ip_hash", "phone_hash")
    date_hierarchy = "created_at"
    readonly_fields = ("purpose", "phone", "ip_address", "ip_hash", "phone_hash", "provider_rec_id", "succeeded", "created_at")


@admin.register(LoginAttemptLog)
class LoginAttemptLogAdmin(ReadOnlySecurityAdmin):
    list_display = ("created_at", "identifier", "user", "ip_address", "succeeded", "blocked_reason", "locked_until")
    list_filter = ("succeeded", "blocked_reason", "created_at")
    search_fields = ("identifier", "ip_address", "user__phone", "user__full_name")
    date_hierarchy = "created_at"
    list_select_related = ("user",)
    readonly_fields = ("identifier", "identifier_hash", "user", "ip_hash", "ip_address", "succeeded", "blocked_reason", "locked_until", "created_at")


@admin.register(SignupOTP)
class SignupOTPAdmin(ReadOnlySecurityAdmin):
    list_display = (
        "created_at",
        "phone",
        "full_name",
        "lead_status_badge",
        "missing_fields_summary",
        "ip_address",
        "attempts",
        "last_sent_at",
        "expires_at",
        "consumed_at",
    )
    list_filter = (UnverifiedLeadFilter, "created_at", "consumed_at")
    search_fields = ("phone", "full_name", "ip_address", "parent_phone")
    date_hierarchy = "created_at"
    exclude = ("code_hash", "password_hash")
    readonly_fields = (
        "token",
        "phone",
        "full_name",
        "national_id",
        "parent_phone",
        "grade",
        "major",
        "gender",
        "email",
        "ip_hash",
        "ip_address",
        "attempts",
        "last_sent_at",
        "expires_at",
        "consumed_at",
        "created_at",
        "lead_status_badge",
        "missing_fields_summary",
    )

    @admin.display(description="وضعیت ثبت‌نام")
    def lead_status_badge(self, obj):
        if obj.consumed_at or User.objects.filter(phone=obj.phone).exists():
            return format_html(
                '<span style="background:#dcfce7;color:#15803d;padding:2px 8px;border-radius:99px;font-weight:700;">{}</span>',
                "تکمیل و ثبت‌نام‌شده",
            )
        return format_html(
            '<span style="background:#fee2e2;color:#b91c1c;padding:2px 8px;border-radius:99px;font-weight:700;">{}</span>',
            "تایید پیامکی نشده (نیاز به تماس)",
        )

    @admin.display(description="موارد ناقص")
    def missing_fields_summary(self, obj):
        status = get_unverified_signup_status(obj)
        return "، ".join(item["label"] for item in status["missing_fields"])


@admin.register(PasswordResetOTP)
class PasswordResetOTPAdmin(ReadOnlySecurityAdmin):
    list_display = ("created_at", "phone", "user", "ip_address", "attempts", "verified_at", "consumed_at", "expires_at")
    list_filter = ("created_at", "verified_at", "consumed_at")
    search_fields = ("phone", "ip_address", "user__phone")
    date_hierarchy = "created_at"
    list_select_related = ("user",)
    exclude = ("code_hash",)
    readonly_fields = ("token", "user", "phone", "ip_hash", "ip_address", "attempts", "last_sent_at", "expires_at", "verified_at", "consumed_at", "created_at")

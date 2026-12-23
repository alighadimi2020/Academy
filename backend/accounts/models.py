import uuid

from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.conf import settings
from django.db import models


class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, phone, password=None, **extra_fields):
        if not phone:
            raise ValueError("شماره موبایل الزامی است")

        extra_fields.setdefault("full_name", "")
        user = self.model(phone=phone, **extra_fields)
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(self, phone, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_active", True)
        extra_fields.setdefault("role", "admin")

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser باید is_staff=True باشد")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser باید is_superuser=True باشد")

        return self.create_user(phone=phone, password=password, **extra_fields)


class User(AbstractUser):
    username = None

    GRADE_CHOICES = tuple((str(grade), f"پایه {grade}") for grade in range(2, 13)) + (("graduate", "فارغ‌التحصیل"),)
    MAJOR_CHOICES = (
        ("math", "ریاضی فیزیک"),
        ("experimental", "تجربی"),
        ("humanities", "انسانی"),
        ("technical", "فنی"),
    )
    GENDER_CHOICES = (("female", "دختر"), ("male", "پسر"))
    EXAM_CHOICES = (
        ("", "انتخاب نشده"),
        ("kanoon", "آزمون قلم‌چی (کانون)"),
        ("maze", "آزمون ماز"),
        ("both", "هر دو (قلم‌چی و ماز)"),
        ("none", "بدون آزمون آزمایشی"),
    )

    phone = models.CharField(max_length=50, unique=True, verbose_name="نام کاربری یا شماره موبایل")
    full_name = models.CharField(max_length=100, verbose_name="نام و نام خانوادگی")
    national_id = models.CharField(max_length=20, blank=True, verbose_name="کد ملی")
    parent_phone = models.CharField(max_length=11, blank=True, verbose_name="شماره والد")
    grade = models.CharField(max_length=10, choices=GRADE_CHOICES, blank=True, verbose_name="پایه تحصیلی")
    major = models.CharField(max_length=20, choices=MAJOR_CHOICES, blank=True, verbose_name="رشته تحصیلی")
    gender = models.CharField(max_length=10, choices=GENDER_CHOICES, blank=True, verbose_name="جنسیت")
    target_exam = models.CharField(max_length=20, choices=EXAM_CHOICES, blank=True, default="", verbose_name="آزمون آزمایشی هدف")
    avatar = models.ImageField(upload_to="avatars/", null=True, blank=True, verbose_name="تصویر پروفایل")

    ROLE_CHOICES = (
        ("student", "دانش‌آموز"),
        ("instructor", "مدرس"),
        ("consultant", "مشاور"),
        ("applicant", "متقاضی مشاوره"),
        ("manager", "مدیر مجموعه"),
        ("admin", "ادمین سایت"),
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default="student", verbose_name="نقش")

    USERNAME_FIELD = "phone"
    REQUIRED_FIELDS = []
    objects = UserManager()

    def __str__(self):
        return self.phone


class PendingRegistration(models.Model):
    phone = models.CharField(max_length=11, unique=True)
    full_name = models.CharField(max_length=100)
    national_id = models.CharField(max_length=20, blank=True)
    parent_phone = models.CharField(max_length=11, blank=True)
    grade = models.CharField(max_length=10, blank=True)
    major = models.CharField(max_length=20, blank=True)
    gender = models.CharField(max_length=10, blank=True)
    password_hash = models.CharField(max_length=128)
    verification_code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.phone


class AuditEvent(models.Model):
    CATEGORY_CHOICES = (
        ("auth", "ورود و حساب"),
        ("users", "کاربران"),
        ("consultation", "مشاوره"),
        ("schedule", "برنامه درسی"),
        ("content", "محتوا"),
        ("navigation", "بازدید صفحات"),
        ("security", "امنیت"),
        ("system", "سیستم"),
    )
    OUTCOME_CHOICES = (("success", "موفق"), ("denied", "ردشده"), ("error", "خطا"))
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="audit_events")
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, db_index=True)
    action = models.CharField(max_length=80, db_index=True)
    outcome = models.CharField(max_length=12, choices=OUTCOME_CHOICES, db_index=True)
    subject = models.CharField(max_length=100, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=400, blank=True)
    details = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ("-created_at", "-id")
        verbose_name = "لاگ فعالیت کاربر"
        verbose_name_plural = "لاگ‌های فعالیت کاربران (۳۰ روزه)"
        indexes = [models.Index(fields=("category", "created_at"), name="audit_category_date_idx"), models.Index(fields=("actor", "created_at"), name="audit_actor_date_idx")]

    def __str__(self):
        return f"{self.action} · {self.created_at:%Y-%m-%d %H:%M:%S}"


class SignupOTP(models.Model):
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    phone = models.CharField("شماره موبایل", max_length=15, db_index=True)
    code_hash = models.CharField(max_length=128)
    full_name = models.CharField("نام و نام خانوادگی", max_length=100)
    national_id = models.CharField(max_length=20, blank=True, default="")
    parent_phone = models.CharField(max_length=11, blank=True, default="")
    grade = models.CharField(max_length=10, blank=True, default="")
    major = models.CharField(max_length=20, blank=True, default="")
    gender = models.CharField(max_length=10, blank=True, default="")
    email = models.CharField(max_length=100, blank=True, default="")
    password_hash = models.CharField(max_length=256)
    ip_hash = models.CharField(max_length=64, db_index=True)
    ip_address = models.GenericIPAddressField("آدرس IP", null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_sent_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")
        verbose_name = "کد تایید ثبت‌نام"
        verbose_name_plural = "کدهای تایید ثبت‌نام"

    def __str__(self):
        return f"OTP {self.phone} ({self.created_at:%Y-%m-%d %H:%M})"


class SignupSMSLog(models.Model):
    class Purpose(models.TextChoices):
        SIGNUP = "signup", "ثبت‌نام"
        PASSWORD_RESET = "password_reset", "فراموشی رمز عبور"
        LOGIN = "login", "ورود پیامکی"

    purpose = models.CharField(
        "نوع درخواست",
        max_length=20,
        choices=Purpose.choices,
        default=Purpose.SIGNUP,
        db_index=True,
    )
    phone = models.CharField("شماره موبایل", max_length=20, blank=True, default="", db_index=True)
    ip_address = models.GenericIPAddressField("آدرس IP", null=True, blank=True)
    ip_hash = models.CharField(max_length=64, db_index=True)
    phone_hash = models.CharField(max_length=64, db_index=True)
    provider_rec_id = models.CharField("شناسه پیگیری پیامک", max_length=64, blank=True)
    succeeded = models.BooleanField("ارسال موفق", default=True)
    created_at = models.DateTimeField("زمان ارسال", auto_now_add=True, db_index=True)

    class Meta:
        ordering = ("-created_at", "-id")
        verbose_name = "گزارش پیامک احراز هویت"
        verbose_name_plural = "گزارش پیامک‌های احراز هویت"

    def __str__(self):
        return f"SMS {self.purpose} {self.phone or '-'} ({'OK' if self.succeeded else 'ERR'})"


class PasswordResetOTP(models.Model):
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="password_reset_otps")
    phone = models.CharField("شماره موبایل", max_length=15, db_index=True)
    code_hash = models.CharField(max_length=128)
    ip_hash = models.CharField(max_length=64, db_index=True)
    ip_address = models.GenericIPAddressField("آدرس IP", null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_sent_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    verified_at = models.DateTimeField(null=True, blank=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")
        verbose_name = "کد بازیابی رمز عبور"
        verbose_name_plural = "کدهای بازیابی رمز عبور"

    def __str__(self):
        return f"ResetOTP {self.phone} ({self.created_at:%Y-%m-%d %H:%M})"


class LoginAttemptLog(models.Model):
    identifier = models.CharField("شناسه ورودی (موبایل / نام کاربری)", max_length=150, db_index=True)
    identifier_hash = models.CharField(max_length=64, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="login_attempt_logs",
        verbose_name="کاربر",
    )
    ip_hash = models.CharField(max_length=64, db_index=True)
    ip_address = models.GenericIPAddressField("آدرس IP", null=True, blank=True)
    succeeded = models.BooleanField("موفق", default=False, db_index=True)
    blocked_reason = models.CharField("دلیل مسدودی", max_length=120, blank=True)
    locked_until = models.DateTimeField("قفل‌شده تا", null=True, blank=True, db_index=True)
    created_at = models.DateTimeField("زمان تلاش", auto_now_add=True, db_index=True)

    class Meta:
        ordering = ("-created_at", "-id")
        indexes = [
            models.Index(fields=("ip_hash", "succeeded", "created_at"), name="login_ip_stat_time_idx"),
            models.Index(fields=("identifier_hash", "succeeded", "created_at"), name="login_id_stat_time_idx"),
        ]
        verbose_name = "گزارش تلاش ورود"
        verbose_name_plural = "گزارش تلاش‌های ورود"

    def __str__(self):
        status = "OK" if self.succeeded else ("BLOCKED" if self.blocked_reason else "FAIL")
        return f"Login {status} {self.identifier} ({self.created_at:%Y-%m-%d %H:%M})"

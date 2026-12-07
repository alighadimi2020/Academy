# محدودیت‌های امنیتی، ضد بمباران پیامکی (Anti-SMS Bombing) و استقرار چندسروری Docker

این سند تمامی کنترل‌های امنیتی احراز هویت پیامکی ملی‌پیامک، محدودیت‌های نرخ‌سنجی (Rate Limiting)، رفع نواقص امنیتی و معماری استقرار قابل حمل Docker و Nginx را در سامانه **آکادمی پایه (`paye.academy`)** مستند می‌کند.

> **نکته امنیتی:** هیچ توکن واقعی (توکن کنسول ملی‌پیامک، توکن ربات تلگرام، `SECRET_KEY` یا رمز دیتابیس) در این فایل یا مخزن گیت ذخیره نمی‌شود. تمامی مقادیر محرمانه صرفاً در فایل `.env` خارج از گیت روی سرور تنظیم می‌شوند.

---

## ۱. حفاظت ضد بمباران پیامکی (Anti-SMS Bombing) و OTP ملی‌پیامک

پیاده‌سازی‌شده در `backend/accounts/sms.py` و `backend/accounts/views.py` برای ثبت‌نام دانش‌آموز (`/api/auth/register/`)، ارسال مجدد (`/api/auth/register/resend/`) و بازیابی رمز عبور پیامکی (`/api/auth/password-reset/start/`):

| محدودیت / متغیر تنظیمات | مقدار پیش‌فرض | توضیح و رفتار |
|---|---:|---|
| `MELIPAYAMAK_OTP_BODY_ID` | `607324` | کد الگوی تاییدشده در خط خدماتی اشتراکی ملی‌پیامک (`https://console.melipayamak.com/api/send/shared/{token}`) |
| `SIGNUP_OTP_COOLDOWN_SECONDS` | `120` ثانیه (۲ دقیقه) | حداقل فاصله زمانی بین هر دو پیامک به ازای **هر IP یا هر شماره موبایل** (HTTP `429`) |
| `SIGNUP_OTP_EXPIRY_SECONDS` | `300` ثانیه (۵ دقیقه) | مدت اعتبار هر کد ۶ رقمی OTP |
| `SIGNUP_OTP_MAX_VERIFY_ATTEMPTS` | `10` تلاش | حداکثر تعداد دفعات وارد کردن کد اشتباه برای یک توکن OTP |
| `SIGNUP_OTP_MAX_PHONE_PER_DAY` | `10` پیامک | سقف روزانه به ازای **هر شماره موبایل** (ریست ساعت `00:00` به وقت `Asia/Tehran`) |
| `SIGNUP_OTP_MAX_IP_PER_DAY` | `20` پیامک | سقف روزانه به ازای **هر آدرس IP** (ریست ساعت `00:00` به وقت `Asia/Tehran`) |
| `SIGNUP_OTP_GLOBAL_PER_10MIN` | `15` پیامک | مدارشکن سراسری کل سامانه در بازه ۱۰ دقیقه‌ای در حملات توزیع‌شده |
| `SIGNUP_OTP_GLOBAL_PER_HOUR` | `40` پیامک | مدارشکن سراسری کل سامانه در بازه ۱ ساعته |
| `SIGNUP_OTP_GLOBAL_PER_DAY` | `120` پیامک | مدارشکن سراسری کل سامانه در بازه روزانه (`Asia/Tehran`) |
| `SIGNUP_OTP_MIN_FORM_SECONDS` | `2` ثانیه | حداقل زمان مکث فرم به همراه توکن امضاشده HMAC یک‌بارمصرف (`signup_guard`) و فیلد تله `website` |

### لایه‌های محافظتی تکمیلی در برابر حملات SMS Bombing
1. **رزرو اتمیک و قفل توزیع‌شده در دیتابیس (`pg_advisory_xact_lock`):** پیش از برقراری ارتباط HTTP با ملی‌پیامک، تابع `reserve_signup_sms_slot` با قفل تراکنشی PostgreSQL روی کلیدهای `global_signup_sms`، `ip:{ip_hash}` و `phone:{phone_hash}` ردیف را رزرو می‌کند تا ارسال هم‌زمان ده‌ها درخواست (Race Condition / TOCTOU) در چند ورکر یا چند سرور نتواند محدودیت‌ها را دور بزند.
2. **مقاومت در برابر جعل IP و CDN:** تابع `get_client_ip` هدرهای قابل جعل `Ar-Real-Ip`، `CF-Connecting-IP` و `True-Client-IP` را نادیده گرفته و IP واقعی را از تنظیمات امن Nginx استخراج می‌کند.
3. **مسدودسازی بای‌پس حساب و اجبار OTP واقعی:** امکان ورود بدون کد به حساب‌های موجود حذف شده و کل جریان به CSRF محافظت‌شده (`@csrf_protect`) مجهز گردید.

---

## ۲. حفاظت ضد Brute-Force ورود و امنیت حساب‌ها

- **قفل ورود (`login_user` در `backend/accounts/views.py`):**
  - `LOGIN_MAX_ATTEMPTS = 8` تلاش ناموفق در پنجره `LOGIN_ATTEMPT_WINDOW_SECONDS = 120` ثانیه به ازای هر IP یا شناسه کاربری $\leftarrow$ قفل موقت به مدت `LOGIN_LOCKOUT_SECONDS = 600` ثانیه (۱۰ دقیقه) با کد HTTP `429`.
  - با بازیابی موفق رمز عبور از طریق OTP پیامکی (`clear_login_lockout`) قفل حساب برداشته می‌شود.
- **سخت‌گیری رمز عبور و حفاظت مدیران:**
  - حساب‌های ثبت‌نامی جدید ملزم به تعیین رمز عبور قوی حداقل ۸ کاراکتری غیرعددی تحت `AUTH_PASSWORD_VALIDATORS` هستند.
  - بازیابی رمز عبور پیامکی برای مدیران و سوپرادمین‌ها (`manager` / `admin` / `is_staff` / `is_superuser`) به‌طور کامل غیرفعال است (HTTP `403` بدون ارسال پیامک).
- **محدودیت نرخ لبه Nginx (`deploy/nginx/paye-academy.conf`):**
  - `paye_otp_limit` (۶ درخواست در دقیقه + burst=3) روی اندپوینت‌های OTP و بازیابی رمز
  - `paye_auth_limit` (۱۵ درخواست در دقیقه + burst=8) روی ورود و فرم همکاری مشاور

---

## ۳. استقرار Docker و جابه‌جایی یا مقیاس‌پذیری چندسروری

تمامی تنظیمات حساس و مقادیر اتصال به دیتابیس/ردیس از طریق `.env` تزریق می‌شوند (الگو در `.env.example`).

### روی تک‌سرور (Docker Compose):
```bash
cp .env.example .env
# مقادیر واقعی را در .env قرار دهید
docker compose up -d --build
```

### اتصال یک سرور یا نود وب جدید به دیتابیس و ردیس مرکزی:
1. کد پروژه را کلون و `.env` را تنظیم کنید.
2. آدرس دیتابیس و ردیس مشترک را در `.env` نود جدید ست کنید و از اجرای هم‌زمان مایگریشن جلوگیری کنید:
   ```env
   WEB_DB_HOST=<CENTRAL_POSTGRES_IP>
   WEB_DB_PORT=5433
   WEB_REDIS_URL=redis://<CENTRAL_REDIS_IP>:6379/1
   RUN_MIGRATIONS=false
   COLLECT_STATIC=true
   ```
3. تنها سرویس وب را بالا بیاورید:
   ```bash
   docker compose up -d --build web
   ```
چون قفل‌های `pg_advisory_xact_lock` و لاگ‌های `SignupSMSLog` و `LoginAttemptLog` روی PostgreSQL مرکزی نگهداری می‌شوند، تمامی نودهای وب به صورت یکپارچه محدودیت‌های ۲ دقیقه و سقف‌های روزانه را اعمال می‌کنند.

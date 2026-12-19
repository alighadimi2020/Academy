# Academy
طراحی دوم آکادمی پایه

## ارسال گزارش روزانهٔ مطالعه

گزارش‌ها پس از زدن «اتمام» در صف می‌مانند. برای ارسال خودکار به مشاور در ساعت ۰۰:۰۰ به وقت تهران، زمان‌بند میزبان باید هر شب فرمان زیر را اجرا کند:

```cron
CRON_TZ=Asia/Tehran
0 0 * * * cd /path/to/Academy/backend && /path/to/Academy/backend/venv/bin/python manage.py send_daily_study_reports
```

مسیرها را با مسیر نصب پروژه جایگزین کنید. پیش از اجرا، مهاجرت‌های Django را با `python manage.py migrate` اعمال کنید. فرمان ارسال تکرارپذیر است و گزارش هر تایمر را فقط یک بار ثبت می‌کند.

## PostgreSQL و اجرای تست‌ها

برنامه و تست‌ها از PostgreSQL استفاده می‌کنند. برای اجرای محلی، متغیرهای `DB_NAME`، `DB_USER`، `DB_PASSWORD`، `DB_HOST` و `DB_PORT` را در محیط یا فایل خصوصی `backend/.env` تنظیم کنید. اگر `DB_NAME` خالی باشد، برنامه با خطای پیکربندی متوقف می‌شود. در Docker Compose از فایل `.env` ریشهٔ پروژه استفاده می‌شود.

برای اجرای تست‌ها در اوبونتو با PostgreSQL 16 و ابزار `pg_virtualenv` از بستهٔ `postgresql-common`، متغیر `TEST_PG_VIRTUALENV=1` را در `backend/.env` قرار دهید. فرمان تست یک نمونهٔ موقت PostgreSQL می‌سازد و در پایان آن را پاک می‌کند. این حالت به مجوز ایجاد دیتابیس برای کاربر برنامه نیاز ندارد.

```bash
cd backend
python manage.py migrate
python manage.py test --noinput
```

در محیطی که `TEST_PG_VIRTUALENV` فعال نیست، Django دیتابیس تست را روی سرور PostgreSQL تنظیم‌شده می‌سازد. برای این حالت از یک محیط آزمایشی با دسترسی ایجاد دیتابیس استفاده کنید.

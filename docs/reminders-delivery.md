# ارسال یادآوری سررسید — ایمیل (فعال)، بله (فعال) و پیامک (آماده، غیرفعال)

دستور `due_reminders` خلاصهٔ روزانهٔ سررسیدها (فاکتورهای سررسیدگذشته و نزدیک
سررسید، چک‌ها و چک‌های برگشتی) را می‌سازد و می‌تواند آن را علاوه بر چاپ و
Webhook، از سه کانال دیگر هم بفرستد:

```powershell
python manage.py due_reminders --days 7 --email
python manage.py due_reminders --days 7 --bale
python manage.py due_reminders --days 7 --sms   # فعلاً غیرفعال است؛ پایین را ببینید
```

همهٔ تنظیمات با متغیر محیطی انجام می‌شود و هیچ‌کدام اجباری نیست؛ اگر چیزی
تنظیم نشده باشد، آن کانال رد می‌شود و دستور بدون خطا ادامه می‌دهد.

## کانال ایمیل (فعال)

| متغیر | پیش‌فرض | توضیح |
|---|---|---|
| `DJANGO_REMINDER_EMAIL_TO` | خالی | ایمیل گیرندهٔ خلاصه (مالک کسب‌وکار)؛ خالی = کانال خاموش |
| `DJANGO_EMAIL_HOST` | خالی | آدرس سرور SMTP ارائه‌دهنده |
| `DJANGO_EMAIL_PORT` | `587` | پورت SMTP |
| `DJANGO_EMAIL_HOST_USER` | خالی | نام کاربری SMTP |
| `DJANGO_EMAIL_HOST_PASSWORD` | خالی | رمز / کلید SMTP |
| `DJANGO_EMAIL_USE_TLS` | `true` | اتصال امن STARTTLS |
| `DJANGO_DEFAULT_FROM_EMAIL` | `mohaseb-pro@localhost` | نشانی فرستنده |

تا وقتی `DJANGO_EMAIL_HOST` تنظیم نشده، بک‌اند پیش‌فرض Django «کنسول» است و
ایمیل فقط روی خروجی چاپ می‌شود — یعنی هیچ ایمیلی تصادفاً از دستگاه بیرون
نمی‌رود.

### ارائه‌دهنده‌های رایگان

**Brevo (پیشنهادی)** — پلن رایگان دائمی: روزانه ۳۰۰ ایمیل، بدون کارت بانکی.

1. در [brevo.com](https://www.brevo.com/) ثبت‌نام کنید و حساب ارسال را تأیید کنید.
2. از بخش Settings → SMTP & API یک کلید SMTP بسازید.
3. تنظیمات:

```text
DJANGO_EMAIL_HOST=smtp-relay.brevo.com
DJANGO_EMAIL_PORT=587
DJANGO_EMAIL_HOST_USER=<SMTP login در پنل Brevo>
DJANGO_EMAIL_HOST_PASSWORD=<کلید SMTP>
DJANGO_DEFAULT_FROM_EMAIL=<ایمیل فرستندهٔ تأییدشده در Brevo>
DJANGO_REMINDER_EMAIL_TO=<ایمیل خودتان>
```

**Gmail** — با رمز برنامه (App Password)، سقف روزانهٔ گوگل حدود ۵۰۰ ایمیل:

1. برای حساب گوگل، ورود دومرحله‌ای را فعال کنید و از بخش App passwords یک
   رمز برنامه بسازید (رمز اصلی حساب کار نمی‌کند).
2. تنظیمات:

```text
DJANGO_EMAIL_HOST=smtp.gmail.com
DJANGO_EMAIL_PORT=587
DJANGO_EMAIL_HOST_USER=<آدرس Gmail>
DJANGO_EMAIL_HOST_PASSWORD=<رمز برنامهٔ ۱۶ حرفی>
DJANGO_DEFAULT_FROM_EMAIL=<همان آدرس Gmail>
DJANGO_REMINDER_EMAIL_TO=<ایمیل خودتان>
```

## کانال پیامک (آمادهٔ فعال‌سازی، فعلاً خاموش)

تنظیمات پیامک از همین حالا در کد هست تا فعال‌سازی بعداً فقط یک تغییر
پیکربندی باشد، نه تغییر کد. تا وقتی `DJANGO_SMS_PROVIDER` خالی است (پیش‌فرض)،
کانال پیامک کاملاً خاموش است و حتی با فلگ `--sms` هیچ درخواستی به هیچ
ارائه‌دهنده‌ای ارسال نمی‌شود.

| متغیر | پیش‌فرض | توضیح |
|---|---|---|
| `DJANGO_SMS_PROVIDER` | خالی (خاموش) | نام ارائه‌دهنده؛ فعلاً `kavenegar` پیاده‌سازی شده |
| `DJANGO_SMS_API_KEY` | خالی | کلید API ارائه‌دهنده |
| `DJANGO_SMS_SENDER` | خالی | شمارهٔ فرستنده (خط اختصاصی) — اختیاری |
| `DJANGO_REMINDER_SMS_TO` | خالی | شمارهٔ موبایل گیرندهٔ خلاصه |

فعال‌سازی آینده (کاوه‌نگار):

```text
DJANGO_SMS_PROVIDER=kavenegar
DJANGO_SMS_API_KEY=<کلید API کاوه‌نگار>
DJANGO_REMINDER_SMS_TO=09xxxxxxxxx
```

نکته: متن خلاصه معمولاً چند بخش پیامکی می‌شود و هزینهٔ ارسال بر اساس تعداد
بخش‌ها محاسبه می‌شود؛ برای همین این کانال تا تصمیم جداگانه فعال نمی‌شود.

## کانال بله (فعال — رایگان)

ربات بله خلاصه را به چت مالک در پیام‌رسان بله می‌فرستد؛ بدون هزینهٔ هر پیام.
راه‌اندازی:

1. در بله، حساب `@botfather` را باز کنید، با `/newbot` یک ربات بسازید و
   توکن را بردارید. توکن را مثل رمز نگه دارید و فقط در متغیر محیطی بگذارید.
2. یک بار به ربات خودتان پیام بدهید (ربات نمی‌تواند قبل از شما شروع کند) و
   شناسهٔ چت را بردارید.
3. متغیرها را تنظیم کنید:

```text
DJANGO_BALE_BOT_TOKEN=<توکن ربات>
DJANGO_REMINDER_BALE_CHAT_ID=<شناسهٔ چت مالک>
```

4. ارسال با فلگ `--bale` انجام می‌شود. تا وقتی توکن تنظیم نشده باشد، کانال
   خاموش است و هیچ درخواستی به بله فرستاده نمی‌شود.

همین ربات می‌تواند روی فاکتور چاپی هم معرفی شود: در «تنظیمات ← فاکتور»،
آدرس ربات (مثل `https://ble.ir/shopbot`) را وارد کنید و گزینهٔ «چاپ QR
ربات بله روی فاکتور» را روشن کنید تا پایین فاکتور، QR ربات همراه با متن
راهنمای نصب بله چاپ شود و مشتری با اسکن آن به ربات برسد.

## نمونهٔ زمان‌بندی روزانه (ویندوز)

```text
schtasks /create /tn "MohasebPro Reminders" /sc daily /st 08:00 ^
  /tr "powershell -Command \"cd C:\mohaseb-pro\backend; .\.venv\Scripts\python.exe manage.py due_reminders --email\""
```

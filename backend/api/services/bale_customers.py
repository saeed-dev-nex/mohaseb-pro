"""Customer-facing Bale bot: binding, notifications, invoice copies.

Implements phases 2 and 3 of the Bale channel design
(docs/reminders-delivery.md, ~/workspace/bale-channel-design.md):

- Binding (§5.1): the customer starts the shop's bot and either shares
  their phone through Bale's contact button — matched against
  Customer.phone after normalization — or sends a 6-digit pairing code
  the shop issued from the admin. Ownership proof always comes from
  outside the chat itself.
- Notifications (§5.2): proactive messages only go to chats with an
  active binding, and only while DJANGO_BALE_NOTIFY_CUSTOMERS is on.
- Invoice copies (§5.3): a bound chat sends an invoice number; the copy
  is delivered only when the invoice belongs to that same customer.
  Missing and foreign invoices get one identical reply, and every
  attempt is logged in BaleInvoiceRequest, which also feeds the hourly
  per-chat rate limit.

The transport handler ``handle_update`` is pure with respect to the
network: every send goes through api.services.bale_bot, so tests mock
that boundary. Delivery functions return (status, detail) and never
raise — the contract of api.services.reminder_delivery.
"""

import logging
import re
import secrets
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from api.jalali import JALALI_MONTH_NAMES, gregorian_to_jalali
from api.models import (
    BaleBinding,
    BaleInvoiceRequest,
    BusinessProfile,
    Customer,
    Invoice,
)
from api.services import bale_bot
from api.validators import normalize_digits

logger = logging.getLogger(__name__)

PAIRING_CODE_TTL = timedelta(hours=24)
INVOICE_REQUEST_LIMIT = 10  # per chat per rolling hour (§5.3)
INVOICE_REQUEST_WINDOW = timedelta(hours=1)

CONTACT_KEYBOARD = {
    'keyboard': [[{'text': '📱 اشتراک شماره تماس', 'request_contact': True}]],
    'resize_keyboard': True,
    'one_time_keyboard': True,
}

ASK_CONTACT_TEXT = (
    'سلام! برای اتصال حساب شما به این فروشگاه، لطفاً با دکمهٔ زیر '
    'شمارهٔ تماس‌تان را به اشتراک بگذارید.'
)
PAIRING_ASK_TEXT = (
    'شمارهٔ شما در پرونده‌های فروشگاه پیدا نشد. اگر کد جفت‌سازی دارید، '
    'همان کد ۶ رقمی را بفرستید. این کد را می‌توانید از فروشگاه بگیرید؛ '
    'در بعضی فروشگاه‌ها روی فاکتور چاپی هم درج می‌شود.'
)
PAIRING_FAIL_TEXT = (
    'کد جفت‌سازی درست نیست یا منقضی شده است. لطفاً کد تازه را از '
    'فروشگاه بگیرید و دوباره بفرستید.'
)
STOP_CONFIRM_TEXT = (
    'اتصال شما لغو شد و دیگر پیامی از این ربات دریافت نمی‌کنید. '
    'برای اتصال دوباره /start را بفرستید.'
)
STOP_NONE_TEXT = 'اتصال فعالی برای این چت ثبت نشده است.'
UNBOUND_HELP_TEXT = (
    'برای استفاده از ربات، اول باید حساب شما وصل شود: /start را '
    'بفرستید و شماره‌تان را به اشتراک بگذارید، یا کد جفت‌سازی ۶ رقمی '
    'فروشگاه را همین‌جا بفرستید.'
)
BOUND_HELP_TEXT = (
    'شمارهٔ فاکتور را بفرستید تا نسخهٔ آن را برایتان ارسال کنم. '
    'برای لغو اتصال /stop را بفرستید.'
)
INVOICE_NOT_FOUND_TEXT = 'فاکتوری با این شماره برای شما یافت نشد.'
RATE_LIMIT_TEXT = (
    'تعداد درخواست‌های شما در یک ساعت گذشته به سقف مجاز رسیده است. '
    'لطفاً کمی بعد دوباره تلاش کنید.'
)


# ---------------------------------------------------------------------------
# Phone normalization
# ---------------------------------------------------------------------------

def normalize_phone(raw):
    """Canonical Iranian mobile form ``09xxxxxxxxx``, or '' if unusable.

    Persian/Arabic digits become Latin, separators are stripped, and
    the +98 / 0098 / bare-98 international forms collapse onto the
    domestic 0-prefixed form. Stored Customer.phone values go through
    the same function when matching, so staff typing habits on either
    side do not matter.
    """
    if raw is None:
        return ''
    digits = normalize_digits(raw).replace('+', '').replace('(', '').replace(')', '')
    if digits.startswith('0098'):
        digits = '0' + digits[4:]
    elif digits.startswith('98') and len(digits) == 12:
        digits = '0' + digits[2:]
    if re.fullmatch(r'09\d{9}', digits):
        return digits
    return ''


# ---------------------------------------------------------------------------
# Formatting helpers (Persian digits / Jalali), reusing api.jalali
# ---------------------------------------------------------------------------

_FA_DIGITS = str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹')


def _fa(value):
    return str(value).translate(_FA_DIGITS)


def _fa_money(value):
    grouped = f'{int(Decimal(value or 0)):,}'.replace(',', '٬')
    return _fa(grouped)


def _jalali_date(value):
    if value is None:
        return '—'
    local = timezone.localtime(value) if timezone.is_aware(value) else value
    day = local.date() if hasattr(local, 'date') else local
    jy, jm, jd = gregorian_to_jalali(day.year, day.month, day.day)
    return f'{_fa(jd)} {JALALI_MONTH_NAMES[jm - 1]} {_fa(jy)}'


def _shop_name():
    return BusinessProfile.load().name


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------

def _send(chat_id, text, reply_markup=None):
    """Best-effort send through bale_bot; returns True on acceptance."""
    try:
        body = bale_bot.send_message(chat_id, text, reply_markup=reply_markup)
    except Exception:  # the bot must never crash the poller loop
        logger.warning('bale send failed for chat %s', chat_id, exc_info=True)
        return False
    return not (isinstance(body, dict) and body.get('ok') is False)


def send_to_customer(customer, text):
    """Send ``text`` to a customer's bound Bale chat.

    Returns (status, detail) like the other delivery functions and
    never raises. The outcome is written to the (file-based) app log —
    the light send log chosen for this phase.
    """
    token = (getattr(settings, 'BALE_BOT_TOKEN', '') or '').strip()
    if not token:
        return 'disabled', 'DJANGO_BALE_BOT_TOKEN is empty — the Bale channel is off'
    binding = (
        BaleBinding.objects.filter(customer=customer, status='active')
        .exclude(chat_id__isnull=True)
        .first()
    )
    if binding is None:
        return 'skipped', 'customer has no active Bale binding'
    try:
        body = bale_bot.send_message(binding.chat_id, text, token=token)
    except Exception as exc:
        logger.warning('bale send_to_customer failed for customer %s: %s', customer.pk, exc)
        return 'failed', str(exc)
    if isinstance(body, dict) and body.get('ok') is False:
        logger.warning(
            'bale send_to_customer rejected for customer %s: %s',
            customer.pk, body.get('description', 'unknown error'),
        )
        return 'failed', f"Bale API answered ok=false: {body.get('description', 'unknown error')}"
    logger.info('bale message sent to customer %s (chat %s)', customer.pk, binding.chat_id)
    return 'sent', str(binding.chat_id)


def notify_invoice_issued(invoice):
    """Tell the customer their new invoice exists — opt-in per install.

    While DJANGO_BALE_NOTIFY_CUSTOMERS is off (the default) nothing is
    sent, even to actively bound customers. Never raises: it is called
    from the invoice creation flow.
    """
    if not getattr(settings, 'BALE_NOTIFY_CUSTOMERS', False):
        return 'disabled', 'DJANGO_BALE_NOTIFY_CUSTOMERS is off — customer notifications are opt-in'
    if invoice.customer_id is None:
        return 'skipped', 'invoice has no customer'
    try:
        text = (
            f'فاکتور جدید شما در {_shop_name()} صادر شد.\n'
            f'شماره فاکتور: {invoice.invoice_number}\n'
            f'تاریخ: {_jalali_date(invoice.date)}\n'
            f'مبلغ: {_fa_money(invoice.final_amount)} تومان\n'
            'برای دریافت نسخهٔ فاکتور، شمارهٔ آن را همین‌جا بفرستید.'
        )
        return send_to_customer(invoice.customer, text)
    except Exception as exc:  # a notification must never break invoicing
        logger.warning('bale notify_invoice_issued failed for invoice %s: %s', invoice.pk, exc)
        return 'failed', str(exc)


# ---------------------------------------------------------------------------
# Binding
# ---------------------------------------------------------------------------

def generate_pairing_code(customer):
    """Create/refresh the customer's pending binding; returns the code.

    The shop reads the code to the customer (or it reaches them on a
    printed invoice): the out-of-band proof that this chat belongs to
    this customer.
    """
    binding = (
        BaleBinding.objects.filter(customer=customer, status='pending').first()
        or BaleBinding(customer=customer)
    )
    binding.phone = normalize_phone(customer.phone) or (customer.phone or '').strip()
    binding.pairing_code = f'{secrets.randbelow(1_000_000):06d}'
    binding.pairing_expires_at = timezone.now() + PAIRING_CODE_TTL
    binding.save()
    return binding.pairing_code


def _active_binding(chat_id):
    return (
        BaleBinding.objects.filter(chat_id=chat_id, status='active')
        .select_related('customer')
        .first()
    )


def _activate_binding(customer, chat_id, phone):
    """Attach ``chat_id`` to ``customer`` as an active binding."""
    binding = BaleBinding.objects.filter(chat_id=chat_id).first()
    if binding is None:
        binding = BaleBinding()
    binding.customer = customer
    binding.chat_id = chat_id
    binding.phone = phone
    binding.status = 'active'
    binding.verified_at = timezone.now()
    binding.pairing_code = ''
    binding.pairing_expires_at = None
    binding.save()
    return binding


def _handle_contact(chat_id, raw_phone):
    phone = normalize_phone(raw_phone)
    matches = []
    if phone:
        matches = [
            customer for customer in Customer.objects.exclude(phone__isnull=True).exclude(phone='')
            if normalize_phone(customer.phone) == phone
        ]
    if len(matches) == 1:
        customer = matches[0]
        _activate_binding(customer, chat_id, phone)
        _send(
            chat_id,
            f'سلام {customer.name} عزیز! اتصال شما به ربات {_shop_name()} فعال شد. '
            'از این پس با فرستادن شمارهٔ فاکتور، نسخهٔ آن را همین‌جا می‌گیرید.',
        )
    else:
        # Zero or several files share the number: fall back to the
        # pairing code — the same reply either way (§5.1).
        _send(chat_id, PAIRING_ASK_TEXT)


def _handle_pairing_code(chat_id, code):
    binding = (
        BaleBinding.objects.filter(
            status='pending',
            pairing_code=code,
            pairing_expires_at__gt=timezone.now(),
        )
        .select_related('customer')
        .first()
    )
    if binding is None:
        # Wrong and expired codes get the identical reply.
        _send(chat_id, PAIRING_FAIL_TEXT)
        return
    # A chat id can sit on only one row: free it from any stale row
    # (e.g. a revoked binding) before attaching it here.
    stale = BaleBinding.objects.filter(chat_id=chat_id).exclude(pk=binding.pk).first()
    if stale is not None:
        stale.chat_id = None
        if stale.status == 'active':
            stale.status = 'revoked'
        stale.save(update_fields=['chat_id', 'status'])
    binding.chat_id = chat_id
    binding.status = 'active'
    binding.verified_at = timezone.now()
    binding.pairing_code = ''
    binding.pairing_expires_at = None
    binding.save()
    _send(
        chat_id,
        f'سلام {binding.customer.name} عزیز! اتصال شما به ربات {_shop_name()} فعال شد. '
        'از این پس با فرستادن شمارهٔ فاکتور، نسخهٔ آن را همین‌جا می‌گیرید.',
    )


def _handle_stop(chat_id):
    binding = _active_binding(chat_id)
    if binding is None:
        _send(chat_id, STOP_NONE_TEXT)
        return
    binding.status = 'revoked'
    binding.save(update_fields=['status'])
    _send(chat_id, STOP_CONFIRM_TEXT)


# ---------------------------------------------------------------------------
# Invoice copies (phase 3)
# ---------------------------------------------------------------------------

def _parse_invoice_number(text):
    """Numeric suffix of an invoice-number message, or None.

    Accepts pure digits (Latin or Persian/Arabic script) and the
    INV-##### form.
    """
    compact = normalize_digits(text).replace(' ', '').upper()
    # normalize_digits strips dashes, so INV-00042 may arrive as INV00042.
    match = re.fullmatch(r'INV-?(\d+)', compact)
    if match:
        return match.group(1)
    if compact.isdigit():
        return compact
    return None


def _find_invoice(digits):
    number = int(digits)
    candidates = {f'INV-{number:05d}', f'INV-{number}', str(number)}
    return Invoice.objects.filter(invoice_number__in=candidates).first()


def build_invoice_summary(invoice):
    """Structured Persian summary of an invoice (§5.3).

    This text is the fallback copy: deliver_invoice_copy sends the
    real PDF document and falls back to this summary only when the
    PDF cannot be built or sent.
    """
    lines = [
        f'فاکتور {invoice.invoice_number}',
        _shop_name(),
        f'تاریخ صدور: {_jalali_date(invoice.date)}',
        '—',
    ]
    for item in invoice.items.all():
        lines.append(f'{item.service_title} × {_fa(item.quantity)} — {_fa_money(item.line_total)} تومان')
    if invoice.discount:
        lines.append(f'تخفیف: {_fa_money(invoice.discount)} تومان')
    if invoice.tax:
        tax_amount = (Decimal(invoice.total_amount or 0) * Decimal(invoice.tax)) / Decimal(100)
        lines.append(f'مالیات: {_fa_money(tax_amount)} تومان')
    lines.append(f'جمع کل: {_fa_money(invoice.final_amount)} تومان')
    status_line = f'وضعیت: {invoice.get_status_display()}'
    if invoice.status == 'paid' and invoice.paid_at:
        status_line += f' — تاریخ پرداخت: {_jalali_date(invoice.paid_at)}'
    lines.append(status_line)
    return '\n'.join(lines)


def deliver_invoice_copy(binding, invoice):
    """Deliver one invoice copy to its bound owner; returns success.

    The copy is the real server-side PDF (api.services.invoice_pdf)
    sent through bale_bot.send_document with a one-line caption. If
    the PDF cannot be built or sent, the structured text summary goes
    instead — a customer entitled to the copy must not lose it to a
    rendering or transport problem.
    """
    from api.services import invoice_pdf

    caption = (
        f'فاکتور {invoice.invoice_number} — '
        f'جمع کل: {_fa_money(invoice.final_amount)} تومان'
    )
    filename = f'invoice-{invoice.invoice_number}.pdf'
    try:
        pdf_bytes = invoice_pdf.build_invoice_pdf(invoice)
        body = bale_bot.send_document(binding.chat_id, pdf_bytes, filename, caption=caption)
        if isinstance(body, dict) and body.get('ok') is False:
            raise RuntimeError(
                f"Bale API answered ok=false: {body.get('description', 'unknown error')}"
            )
        return True
    except Exception:
        logger.warning(
            'bale invoice PDF delivery failed for invoice %s; sending text summary instead',
            invoice.pk, exc_info=True,
        )
        return _send(binding.chat_id, build_invoice_summary(invoice))


def _handle_invoice_request(binding, digits):
    chat_id = binding.chat_id
    now = timezone.now()
    recent = BaleInvoiceRequest.objects.filter(
        chat_id=chat_id, created_at__gte=now - INVOICE_REQUEST_WINDOW
    ).count()
    # Every attempt is logged first — the log is the rate-limit source.
    attempt = BaleInvoiceRequest.objects.create(
        chat_id=chat_id, requested_number=digits, granted=False
    )
    if recent >= INVOICE_REQUEST_LIMIT:
        _send(chat_id, RATE_LIMIT_TEXT)
        return
    invoice = _find_invoice(digits)
    if invoice is None or invoice.customer_id != binding.customer_id:
        # One uniform reply whether the invoice is missing or belongs
        # to someone else — no enumeration (§6).
        _send(chat_id, INVOICE_NOT_FOUND_TEXT)
        return
    if deliver_invoice_copy(binding, invoice):
        attempt.granted = True
        attempt.save(update_fields=['granted'])


# ---------------------------------------------------------------------------
# Update handler (transport-independent)
# ---------------------------------------------------------------------------

def handle_update(update):
    """Handle one Bale update dict; sends go through bale_bot only."""
    message = (update or {}).get('message') or {}
    chat = message.get('chat') or {}
    chat_id = chat.get('id', message.get('chat_id'))
    if chat_id is None:
        return

    contact = message.get('contact') or {}
    if contact.get('phone_number'):
        _handle_contact(chat_id, contact['phone_number'])
        return

    text = (message.get('text') or '').strip()
    if not text:
        return

    if text.startswith('/stop'):
        _handle_stop(chat_id)
        return

    binding = _active_binding(chat_id)

    if text.startswith('/start'):
        if binding is not None:
            _send(
                chat_id,
                f'سلام {binding.customer.name} عزیز! حساب شما به {_shop_name()} متصل است. '
                'برای دریافت نسخهٔ فاکتور، شمارهٔ آن را بفرستید.',
            )
        else:
            _send(chat_id, ASK_CONTACT_TEXT, reply_markup=CONTACT_KEYBOARD)
        return

    if binding is not None:
        digits = _parse_invoice_number(text)
        if digits is not None:
            _handle_invoice_request(binding, digits)
        else:
            _send(chat_id, BOUND_HELP_TEXT)
        return

    code = normalize_digits(text)
    if re.fullmatch(r'\d{6}', code):
        _handle_pairing_code(chat_id, code)
        return

    _send(chat_id, UNBOUND_HELP_TEXT)

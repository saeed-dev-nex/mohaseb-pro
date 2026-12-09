"""Delivery channels for the due-date reminders digest.

The digest itself is built in api.services.reminders; this module only
carries it out of the app:

- Email — the active channel. Sent through Django's mail settings (the
  SMTP provider is configured with the DJANGO_EMAIL_* env vars; see
  docs/reminders-delivery.md for free providers).
- SMS — configured but NOT active. While settings.SMS_PROVIDER is empty
  (the default) send_digest_sms() reports the channel as disabled and
  never touches the network. Kavenegar is wired for the day the channel
  is switched on; further providers slot into _SMS_SENDERS.
- Bale — a free messenger channel. While settings.BALE_BOT_TOKEN is
  empty (the default) send_digest_bale() reports the channel as disabled
  and never touches the network. The client lives in api.services.bale_bot.

Every function returns a (status, detail) pair and never raises, so a
dead channel cannot break the caller's schedule — the same contract the
webhook delivery in the due_reminders command already follows.
"""

import json
import urllib.parse
import urllib.request

from django.conf import settings
from django.core.mail import send_mail

from api.services import bale_bot


def send_digest_email(text, digest):
    """Email the digest to settings.REMINDER_EMAIL_TO."""
    recipient = (getattr(settings, 'REMINDER_EMAIL_TO', '') or '').strip()
    if not recipient:
        return 'skipped', 'DJANGO_REMINDER_EMAIL_TO is not set'
    subject = f"یادآوری سررسید محاسب پرو — {digest.get('today', '')}"
    try:
        sent = send_mail(subject, text, settings.DEFAULT_FROM_EMAIL, [recipient])
    except Exception as exc:  # a dead SMTP server must not break the schedule
        return 'failed', str(exc)
    if sent:
        return 'sent', recipient
    return 'failed', 'mail backend accepted nothing'


def _kavenegar_send(text):
    url = f'https://api.kavenegar.com/v1/{settings.SMS_API_KEY}/sms/send.json'
    params = {'receptor': settings.REMINDER_SMS_TO, 'message': text}
    if settings.SMS_SENDER:
        params['sender'] = settings.SMS_SENDER
    data = urllib.parse.urlencode(params).encode('utf-8')
    request = urllib.request.Request(url, data=data, method='POST')
    with urllib.request.urlopen(request, timeout=15) as response:
        body = json.loads(response.read().decode('utf-8'))
    status = (body.get('return') or {}).get('status')
    if status != 200:
        raise RuntimeError(f'Kavenegar returned status {status}')
    return settings.REMINDER_SMS_TO


_SMS_SENDERS = {
    'kavenegar': _kavenegar_send,
}


def send_digest_sms(text):
    """SMS the digest to settings.REMINDER_SMS_TO via the configured provider.

    Inactive until DJANGO_SMS_PROVIDER names a provider.
    """
    provider = (getattr(settings, 'SMS_PROVIDER', '') or '').strip().lower()
    if not provider:
        return 'disabled', 'DJANGO_SMS_PROVIDER is empty — the SMS channel is off'
    sender = _SMS_SENDERS.get(provider)
    if sender is None:
        return 'failed', f'SMS provider {provider!r} is not implemented yet'
    if not settings.SMS_API_KEY or not settings.REMINDER_SMS_TO:
        return 'skipped', 'DJANGO_SMS_API_KEY / DJANGO_REMINDER_SMS_TO are not set'
    try:
        receptor = sender(text)
    except Exception as exc:  # a dead provider must not break the schedule
        return 'failed', str(exc)
    return 'sent', receptor


def send_digest_bale(text, digest):
    """Send the digest to the owner's Bale chat via the install's bot.

    Inactive until DJANGO_BALE_BOT_TOKEN is set. The owner must have
    started the bot once — Bale bots cannot message first.
    """
    token = (getattr(settings, 'BALE_BOT_TOKEN', '') or '').strip()
    if not token:
        return 'disabled', 'DJANGO_BALE_BOT_TOKEN is empty — the Bale channel is off'
    chat_id = (getattr(settings, 'REMINDER_BALE_CHAT_ID', '') or '').strip()
    if not chat_id:
        return 'skipped', 'DJANGO_REMINDER_BALE_CHAT_ID is not set'
    try:
        body = bale_bot.send_message(chat_id, text, token=token)
    except Exception as exc:  # a dead channel must not break the schedule
        return 'failed', str(exc)
    if not body.get('ok'):
        return 'failed', f"Bale API answered ok=false: {body.get('description', 'unknown error')}"
    return 'sent', chat_id

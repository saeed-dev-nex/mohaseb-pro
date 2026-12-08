"""Print (and optionally deliver) the due-date reminders digest.

Designed for schedulers: run it daily from cron or Windows Task Scheduler.

    python manage.py due_reminders [--days 7] [--webhook-url URL] [--email] [--sms] [--bale]

When no --webhook-url is given, the REMINDER_WEBHOOK_URL environment variable
is used. The webhook receives JSON: {"text": <persian digest>, "digest": {...}}
so any bot or messenger bridge (including the owner's own bot) can forward it.

--email sends the digest through the configured mail settings (see
docs/reminders-delivery.md). --sms is wired but inactive until
DJANGO_SMS_PROVIDER is set. --bale sends it to the owner's Bale chat and is
inactive until DJANGO_BALE_BOT_TOKEN is set.
"""

import json
import os
import urllib.request

from django.core.management.base import BaseCommand

from api.services.reminder_delivery import send_digest_bale, send_digest_email, send_digest_sms
from api.services.reminders import build_reminders, format_digest


class Command(BaseCommand):
    help = 'Show invoices/cheques that are overdue or due soon, optionally delivering the digest by webhook, email or SMS.'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=7, help='Look-ahead window in days (default 7).')
        parser.add_argument('--webhook-url', default='', help='POST the digest JSON to this URL (or set REMINDER_WEBHOOK_URL).')
        parser.add_argument('--email', action='store_true', help='Email the digest (DJANGO_REMINDER_EMAIL_TO + DJANGO_EMAIL_* settings).')
        parser.add_argument('--sms', action='store_true', help='SMS the digest — inactive until DJANGO_SMS_PROVIDER is set.')
        parser.add_argument('--bale', action='store_true', help='Send the digest to the owner on Bale — inactive until DJANGO_BALE_BOT_TOKEN is set.')

    def handle(self, *args, **options):
        digest = build_reminders(within_days=options['days'])
        text = format_digest(digest)
        self.stdout.write(text)

        webhook_url = options['webhook_url'] or os.environ.get('REMINDER_WEBHOOK_URL', '')
        if webhook_url:
            payload = json.dumps({'text': text, 'digest': digest}, ensure_ascii=False, default=str).encode('utf-8')
            request = urllib.request.Request(
                webhook_url, data=payload,
                headers={'Content-Type': 'application/json'}, method='POST')
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    self.stdout.write(self.style.SUCCESS(f'Webhook delivered (HTTP {response.status}).'))
            except Exception as exc:  # a dead webhook must not break the schedule
                self.stderr.write(self.style.ERROR(f'Webhook delivery failed: {exc}'))

        if options['email']:
            status, detail = send_digest_email(text, digest)
            if status == 'sent':
                self.stdout.write(self.style.SUCCESS(f'Email delivered to {detail}.'))
            elif status == 'skipped':
                self.stdout.write(f'Email skipped: {detail}.')
            else:
                self.stderr.write(self.style.ERROR(f'Email delivery failed: {detail}'))

        if options['sms']:
            status, detail = send_digest_sms(text)
            if status == 'sent':
                self.stdout.write(self.style.SUCCESS(f'SMS delivered to {detail}.'))
            elif status in ('skipped', 'disabled'):
                self.stdout.write(f'SMS skipped: {detail}.')
            else:
                self.stderr.write(self.style.ERROR(f'SMS delivery failed: {detail}'))

        if options['bale']:
            status, detail = send_digest_bale(text, digest)
            if status == 'sent':
                self.stdout.write(self.style.SUCCESS(f'Bale delivered to chat {detail}.'))
            elif status in ('skipped', 'disabled'):
                self.stdout.write(f'Bale skipped: {detail}.')
            else:
                self.stderr.write(self.style.ERROR(f'Bale delivery failed: {detail}'))

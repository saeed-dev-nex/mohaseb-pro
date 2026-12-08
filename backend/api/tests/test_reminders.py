"""Stage 4: due-date reminders digest, command, webhook and tax-id validation."""

import io
import json
import urllib.error
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import override_settings
from rest_framework.test import APITestCase

from api.models import Cheque, Customer, Invoice, InvoicePayment
from api.services.reminders import build_reminders, format_digest

TODAY = date.today()


class RemindersSeed(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='reminder', password='test-pass-123')
        token = self.client.post('/api/token/', {'username': 'reminder', 'password': 'test-pass-123'}, format='json')
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.data['access']}")
        self.customer = Customer.objects.create(name='مشتری تست')

        self.overdue = Invoice.objects.create(
            customer=self.customer, status='pending', total_amount=Decimal('100000'),
            due_date=TODAY - timedelta(days=5))
        InvoicePayment.objects.create(invoice=self.overdue, amount=Decimal('30000'), created_by=self.user)
        self.due_soon = Invoice.objects.create(
            customer=self.customer, status='pending', total_amount=Decimal('40000'),
            due_date=TODAY + timedelta(days=3))
        self.far = Invoice.objects.create(
            customer=self.customer, status='pending', total_amount=Decimal('90000'),
            due_date=TODAY + timedelta(days=40))
        Invoice.objects.create(
            customer=self.customer, status='paid', total_amount=Decimal('10000'),
            due_date=TODAY - timedelta(days=30))

        Cheque.objects.create(customer=self.customer, cheque_number='111', bank_name='ملی',
                              amount=Decimal('50000'), due_date=TODAY + timedelta(days=2), status='pending')
        Cheque.objects.create(customer=self.customer, cheque_number='222', bank_name='ملت',
                              amount=Decimal('70000'), due_date=TODAY - timedelta(days=1), status='pending')
        Cheque.objects.create(customer=self.customer, cheque_number='333', bank_name='صادرات',
                              amount=Decimal('80000'), due_date=TODAY - timedelta(days=20), status='bounced')
        Cheque.objects.create(customer=self.customer, cheque_number='444', bank_name='ملی',
                              amount=Decimal('60000'), due_date=TODAY + timedelta(days=1), status='passed')


class RemindersServiceTests(RemindersSeed):
    def test_digest_grouping_and_totals(self):
        digest = build_reminders(today=TODAY, within_days=7)
        totals = digest['totals']
        self.assertEqual(totals['overdue_invoices_count'], 1)
        self.assertEqual(totals['overdue_invoices_amount'], 70000)  # 100000 - 30000 paid
        self.assertEqual(digest['overdue_invoices'][0]['days'], -5)
        self.assertEqual(totals['due_soon_invoices_count'], 1)
        self.assertEqual(totals['due_soon_invoices_amount'], 40000)
        self.assertEqual(totals['cheques_due_count'], 1)
        self.assertEqual(totals['cheques_due_amount'], 50000)
        self.assertEqual(totals['cheques_overdue_count'], 1)
        self.assertEqual(totals['bounced_cheques_count'], 1)
        self.assertEqual(totals['bounced_cheques_amount'], 80000)

    def test_digest_text_mentions_key_items(self):
        text = format_digest(build_reminders(today=TODAY, within_days=7))
        self.assertIn('سررسیدگذشته', text)
        self.assertIn(self.overdue.invoice_number, text)
        self.assertIn('برگشتی', text)

    def test_endpoint(self):
        response = self.client.get('/api/dashboard/reminders/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['totals']['overdue_invoices_count'], 1)
        narrowed = self.client.get('/api/dashboard/reminders/?days=1')
        self.assertEqual(narrowed.data['totals']['due_soon_invoices_count'], 0)
        self.assertEqual(narrowed.data['totals']['cheques_due_count'], 0)


class DueRemindersCommandTests(RemindersSeed):
    def test_command_prints_digest(self):
        out = io.StringIO()
        call_command('due_reminders', stdout=out)
        text = out.getvalue()
        self.assertIn('یادآوری سررسید', text)
        self.assertIn(self.due_soon.invoice_number, text)

    def test_command_posts_webhook(self):
        out = io.StringIO()

        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch('api.management.commands.due_reminders.urllib.request.urlopen', return_value=FakeResponse()) as opener:
            call_command('due_reminders', webhook_url='https://example.test/hook', stdout=out)
        self.assertTrue(opener.called)
        payload = opener.call_args[0][0].data.decode('utf-8')
        self.assertIn('یادآوری سررسید', payload)
        self.assertIn('Webhook delivered', out.getvalue())

    def test_command_survives_dead_webhook(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch('api.management.commands.due_reminders.urllib.request.urlopen', side_effect=OSError('down')):
            call_command('due_reminders', webhook_url='https://example.test/hook', stdout=out, stderr=err)
        self.assertIn('یادآوری سررسید', out.getvalue())
        self.assertIn('Webhook delivery failed', err.getvalue())


class TaxIdValidationTests(APITestCase):
    def setUp(self):
        cache.clear()
        User.objects.create_user(username='taxer', password='test-pass-123', is_staff=True)
        token = self.client.post('/api/token/', {'username': 'taxer', 'password': 'test-pass-123'}, format='json')
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.data['access']}")

    def test_valid_national_code_accepted(self):
        response = self.client.post('/api/customers/', {'name': 'الف', 'national_id': '0499370899'}, format='json')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.data['national_id'], '0499370899')

    def test_persian_digits_normalized_and_accepted(self):
        response = self.client.post('/api/customers/', {'name': 'ب', 'national_id': '۰۴۹۹۳۷۰۸۹۹'}, format='json')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.data['national_id'], '0499370899')

    def test_bad_checksum_rejected(self):
        response = self.client.post('/api/customers/', {'name': 'ج', 'national_id': '0499370890'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('national_id', response.data)

    def test_repeated_digits_rejected(self):
        response = self.client.post('/api/customers/', {'name': 'د', 'national_id': '1111111111'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_legal_identifier_format(self):
        ok = self.client.post('/api/customers/', {'name': 'شرکت', 'national_id': '14003194286'}, format='json')
        self.assertEqual(ok.status_code, 201, ok.content)
        bad = self.client.post('/api/customers/', {'name': 'شرکت۲', 'national_id': '12345'}, format='json')
        self.assertEqual(bad.status_code, 400)

    def test_blank_identifier_still_allowed(self):
        response = self.client.post('/api/customers/', {'name': 'بدون شناسه', 'national_id': ''}, format='json')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertIsNone(response.data['national_id'])


class ReminderDeliveryTests(RemindersSeed):
    """Email is the active delivery channel; SMS stays off until configured."""

    def test_email_delivered_via_locmem(self):
        out = io.StringIO()
        with override_settings(
            REMINDER_EMAIL_TO='owner@example.test',
            EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
        ):
            call_command('due_reminders', '--email', stdout=out)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ['owner@example.test'])
        self.assertIn('یادآوری سررسید', message.subject)
        self.assertIn(self.due_soon.invoice_number, message.body)
        self.assertIn('Email delivered', out.getvalue())

    def test_email_skipped_without_recipient(self):
        out = io.StringIO()
        with override_settings(
            REMINDER_EMAIL_TO='',
            EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
        ):
            call_command('due_reminders', '--email', stdout=out)
        self.assertEqual(len(mail.outbox), 0)
        self.assertIn('Email skipped', out.getvalue())

    def test_email_failure_does_not_break_command(self):
        out, err = io.StringIO(), io.StringIO()
        with override_settings(REMINDER_EMAIL_TO='owner@example.test'):
            with mock.patch(
                'api.services.reminder_delivery.send_mail', side_effect=OSError('smtp down')
            ):
                call_command('due_reminders', '--email', stdout=out, stderr=err)
        self.assertIn('یادآوری سررسید', out.getvalue())
        self.assertIn('Email delivery failed', err.getvalue())

    def test_sms_disabled_by_default(self):
        out = io.StringIO()
        with mock.patch('api.services.reminder_delivery.urllib.request.urlopen') as opener:
            call_command('due_reminders', '--sms', stdout=out)
        self.assertFalse(opener.called)
        self.assertIn('SMS skipped', out.getvalue())
        self.assertIn('SMS channel is off', out.getvalue())

    def test_sms_kavenegar_when_configured(self):
        out = io.StringIO()

        class FakeSmsResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({'return': {'status': 200}}).encode('utf-8')

        with override_settings(
            SMS_PROVIDER='kavenegar', SMS_API_KEY='test-key',
            SMS_SENDER='', REMINDER_SMS_TO='09120000000',
        ):
            with mock.patch(
                'api.services.reminder_delivery.urllib.request.urlopen',
                return_value=FakeSmsResponse(),
            ) as opener:
                call_command('due_reminders', '--sms', stdout=out)
        self.assertTrue(opener.called)
        request = opener.call_args[0][0]
        self.assertIn('api.kavenegar.com/v1/test-key/sms/send.json', request.full_url)
        self.assertIn('SMS delivered', out.getvalue())

    def test_sms_failure_does_not_break_command(self):
        out, err = io.StringIO(), io.StringIO()
        with override_settings(
            SMS_PROVIDER='kavenegar', SMS_API_KEY='test-key',
            SMS_SENDER='', REMINDER_SMS_TO='09120000000',
        ):
            with mock.patch(
                'api.services.reminder_delivery.urllib.request.urlopen',
                side_effect=OSError('down'),
            ):
                call_command('due_reminders', '--sms', stdout=out, stderr=err)
        self.assertIn('یادآوری سررسید', out.getvalue())
        self.assertIn('SMS delivery failed', err.getvalue())

    def test_bale_disabled_without_token(self):
        out = io.StringIO()
        with override_settings(BALE_BOT_TOKEN='', REMINDER_BALE_CHAT_ID='2079'):
            with mock.patch('api.services.bale_bot.urllib.request.urlopen') as opener:
                call_command('due_reminders', '--bale', stdout=out)
        self.assertFalse(opener.called)
        self.assertIn('Bale skipped', out.getvalue())
        self.assertIn('Bale channel is off', out.getvalue())

    def test_bale_skipped_without_chat_id(self):
        out = io.StringIO()
        with override_settings(BALE_BOT_TOKEN='test-token', REMINDER_BALE_CHAT_ID=''):
            with mock.patch('api.services.bale_bot.urllib.request.urlopen') as opener:
                call_command('due_reminders', '--bale', stdout=out)
        self.assertFalse(opener.called)
        self.assertIn('Bale skipped', out.getvalue())
        self.assertIn('DJANGO_REMINDER_BALE_CHAT_ID', out.getvalue())

    def test_bale_delivered_when_configured(self):
        out = io.StringIO()

        class FakeBaleResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({'ok': True, 'result': {'message_id': 1}}).encode('utf-8')

        with override_settings(BALE_BOT_TOKEN='test-token', REMINDER_BALE_CHAT_ID='2079'):
            with mock.patch(
                'api.services.bale_bot.urllib.request.urlopen',
                return_value=FakeBaleResponse(),
            ) as opener:
                call_command('due_reminders', '--bale', stdout=out)
        self.assertTrue(opener.called)
        request = opener.call_args[0][0]
        self.assertTrue(request.full_url.endswith('/sendMessage'))
        self.assertIn('tapi.bale.ai/bot', request.full_url)
        payload = json.loads(request.data.decode('utf-8'))
        self.assertEqual(payload['chat_id'], '2079')
        self.assertIn('یادآوری سررسید', payload['text'])
        self.assertIn('Bale delivered', out.getvalue())

    def test_bale_failure_does_not_break_command_or_leak_token(self):
        out, err = io.StringIO(), io.StringIO()
        http_error = urllib.error.HTTPError(
            'https://tapi.bale.ai/bottest-token/sendMessage', 404, 'Not Found', None, None
        )
        with override_settings(BALE_BOT_TOKEN='test-token', REMINDER_BALE_CHAT_ID='2079'):
            with mock.patch(
                'api.services.bale_bot.urllib.request.urlopen', side_effect=http_error
            ):
                call_command('due_reminders', '--bale', stdout=out, stderr=err)
        self.assertIn('یادآوری سررسید', out.getvalue())
        self.assertIn('Bale delivery failed', err.getvalue())
        self.assertIn('HTTP 404', err.getvalue())
        self.assertNotIn('test-token', err.getvalue())

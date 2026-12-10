"""Phases 2–3 of the Bale channel: binding, notifications, invoice copies.

All sends are mocked at the api.services.bale_bot boundary — no real
network is touched.
"""

import io
import json
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from api.models import (
    BaleBinding,
    BaleBotState,
    BaleInvoiceRequest,
    Customer,
    Invoice,
    InvoiceItem,
)
from api.services import bale_customers
from api.services.bale_customers import (
    ASK_CONTACT_TEXT,
    INVOICE_NOT_FOUND_TEXT,
    PAIRING_ASK_TEXT,
    PAIRING_FAIL_TEXT,
    RATE_LIMIT_TEXT,
    UNBOUND_HELP_TEXT,
    generate_pairing_code,
    handle_update,
    normalize_phone,
    notify_invoice_issued,
    send_to_customer,
)

CHAT_ID = 555001
OTHER_CHAT_ID = 555002


def make_update(text=None, chat_id=CHAT_ID, contact_phone=None, update_id=1):
    message = {'chat': {'id': chat_id}}
    if text is not None:
        message['text'] = text
    if contact_phone is not None:
        message['contact'] = {'phone_number': contact_phone}
    return {'update_id': update_id, 'message': message}


class SendRecorder:
    """Fake bale_bot.send_message recording every call."""

    def __init__(self):
        self.calls = []

    def __call__(self, chat_id, text, token=None, reply_markup=None):
        self.calls.append(
            {'chat_id': chat_id, 'text': text, 'token': token, 'reply_markup': reply_markup}
        )
        return {'ok': True, 'result': {'message_id': len(self.calls)}}

    @property
    def texts(self):
        return [call['text'] for call in self.calls]

    @property
    def last_text(self):
        return self.calls[-1]['text'] if self.calls else None


class BaleCustomersBase(TestCase):
    def setUp(self):
        self.recorder = SendRecorder()
        patcher = mock.patch(
            'api.services.bale_customers.bale_bot.send_message', self.recorder
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.customer = Customer.objects.create(name='علی رضایی', phone='09121112233')

    def bind_active(self, customer=None, chat_id=CHAT_ID):
        customer = customer or self.customer
        return BaleBinding.objects.create(
            customer=customer, chat_id=chat_id, phone=normalize_phone(customer.phone),
            status='active', verified_at=timezone.now(),
        )


class NormalizePhoneTests(TestCase):
    def test_persian_digits(self):
        self.assertEqual(normalize_phone('۰۹۱۲۱۱۱۲۲۳۳'), '09121112233')

    def test_arabic_digits(self):
        self.assertEqual(normalize_phone('٠٩١٢١١١٢٢٣٣'), '09121112233')

    def test_plus_98(self):
        self.assertEqual(normalize_phone('+989121112233'), '09121112233')

    def test_0098(self):
        self.assertEqual(normalize_phone('00989121112233'), '09121112233')

    def test_bare_98(self):
        self.assertEqual(normalize_phone('989121112233'), '09121112233')

    def test_spaces_and_dashes(self):
        self.assertEqual(normalize_phone('0912 111-2233'), '09121112233')
        self.assertEqual(normalize_phone('(0912) 111 2233'), '09121112233')

    def test_already_canonical(self):
        self.assertEqual(normalize_phone('09121112233'), '09121112233')

    def test_garbage(self):
        self.assertEqual(normalize_phone('abc'), '')
        self.assertEqual(normalize_phone('123'), '')
        self.assertEqual(normalize_phone(''), '')
        self.assertEqual(normalize_phone(None), '')


class ContactBindingTests(BaleCustomersBase):
    def test_start_asks_for_contact_with_keyboard(self):
        handle_update(make_update(text='/start'))
        self.assertEqual(self.recorder.last_text, ASK_CONTACT_TEXT)
        markup = self.recorder.calls[-1]['reply_markup']
        button = markup['keyboard'][0][0]
        self.assertTrue(button['request_contact'])

    def test_single_match_activates_binding_and_welcomes(self):
        handle_update(make_update(contact_phone='+989121112233'))
        binding = BaleBinding.objects.get(chat_id=CHAT_ID)
        self.assertEqual(binding.status, 'active')
        self.assertEqual(binding.customer, self.customer)
        self.assertEqual(binding.phone, '09121112233')
        self.assertIsNotNone(binding.verified_at)
        self.assertIn('علی رضایی', self.recorder.last_text)

    def test_stored_phone_in_messy_format_still_matches(self):
        self.customer.phone = '+98 912 111-2233'
        self.customer.save()
        handle_update(make_update(contact_phone='09121112233'))
        self.assertEqual(BaleBinding.objects.get(chat_id=CHAT_ID).status, 'active')

    def test_zero_matches_asks_for_pairing_code(self):
        handle_update(make_update(contact_phone='09359998877'))
        self.assertEqual(self.recorder.last_text, PAIRING_ASK_TEXT)
        self.assertFalse(BaleBinding.objects.filter(chat_id=CHAT_ID).exists())

    def test_two_customers_sharing_phone_ask_for_pairing_code(self):
        Customer.objects.create(name='مشتری دوم', phone='+98 912 111 2233')
        handle_update(make_update(contact_phone='09121112233'))
        self.assertEqual(self.recorder.last_text, PAIRING_ASK_TEXT)
        self.assertFalse(
            BaleBinding.objects.filter(chat_id=CHAT_ID, status='active').exists()
        )


class PairingCodeTests(BaleCustomersBase):
    def test_valid_code_binds_chat_and_clears_code(self):
        code = generate_pairing_code(self.customer)
        handle_update(make_update(text=code, chat_id=OTHER_CHAT_ID))
        binding = BaleBinding.objects.get(customer=self.customer, status='active')
        self.assertEqual(binding.chat_id, OTHER_CHAT_ID)
        self.assertEqual(binding.pairing_code, '')
        self.assertIsNotNone(binding.verified_at)
        self.assertIn('علی رضایی', self.recorder.last_text)

    def test_persian_digit_code_accepted(self):
        code = generate_pairing_code(self.customer)
        persian = code.translate(str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹'))
        handle_update(make_update(text=persian, chat_id=OTHER_CHAT_ID))
        self.assertTrue(
            BaleBinding.objects.filter(chat_id=OTHER_CHAT_ID, status='active').exists()
        )

    def test_expired_code_fails_politely(self):
        code = generate_pairing_code(self.customer)
        BaleBinding.objects.filter(customer=self.customer).update(
            pairing_expires_at=timezone.now() - timedelta(minutes=1)
        )
        handle_update(make_update(text=code, chat_id=OTHER_CHAT_ID))
        self.assertEqual(self.recorder.last_text, PAIRING_FAIL_TEXT)
        self.assertFalse(
            BaleBinding.objects.filter(chat_id=OTHER_CHAT_ID, status='active').exists()
        )

    def test_wrong_code_fails_with_same_message(self):
        code = generate_pairing_code(self.customer)
        wrong = '000000' if code != '000000' else '111111'
        handle_update(make_update(text=wrong, chat_id=OTHER_CHAT_ID))
        self.assertEqual(self.recorder.last_text, PAIRING_FAIL_TEXT)


class StopTests(BaleCustomersBase):
    def test_stop_revokes_and_blocks_further_sends(self):
        binding = self.bind_active()
        handle_update(make_update(text='/stop'))
        binding.refresh_from_db()
        self.assertEqual(binding.status, 'revoked')
        self.recorder.calls.clear()
        with override_settings(BALE_BOT_TOKEN='test-token'):
            status, _detail = send_to_customer(self.customer, 'پیام تست')
        self.assertEqual(status, 'skipped')
        self.assertEqual(self.recorder.calls, [])


class PollCommandTests(BaleCustomersBase):
    def test_once_processes_updates_and_advances_offset(self):
        updates = [
            make_update(contact_phone='09121112233', update_id=41),
            make_update(text='/start', update_id=42),
        ]
        out = io.StringIO()
        with override_settings(BALE_BOT_TOKEN='test-token'):
            with mock.patch(
                'api.services.bale_bot.get_updates',
                return_value={'ok': True, 'result': updates},
            ) as getter:
                call_command('bale_bot_poll', '--once', stdout=out)
        self.assertTrue(getter.called)
        self.assertEqual(BaleBotState.load().offset, 43)
        self.assertTrue(
            BaleBinding.objects.filter(chat_id=CHAT_ID, status='active').exists()
        )

    def test_disabled_without_token(self):
        out = io.StringIO()
        with override_settings(BALE_BOT_TOKEN=''):
            with mock.patch('api.services.bale_bot.get_updates') as getter:
                call_command('bale_bot_poll', '--once', stdout=out)
        self.assertFalse(getter.called)
        self.assertIn('disabled', out.getvalue())


class InvoiceFlowTests(BaleCustomersBase):
    def setUp(self):
        super().setUp()
        self.other = Customer.objects.create(name='مشتری دیگر', phone='09351112233')
        self.invoice = Invoice.objects.create(
            customer=self.customer, status='paid',
            total_amount=Decimal('150000'), discount=Decimal('20000'),
            paid_at=timezone.now(),
        )
        InvoiceItem.objects.create(
            invoice=self.invoice, service_title_snapshot='سرویس تست',
            quantity=2, main_price=Decimal('50000'), extra_price=Decimal('25000'),
        )
        self.other_invoice = Invoice.objects.create(
            customer=self.other, status='pending', total_amount=Decimal('80000'),
        )
        self.binding = self.bind_active()
        self.digits = str(int(self.invoice.invoice_number.split('-')[1]))

    def test_owner_gets_summary_by_digits(self):
        handle_update(make_update(text=self.digits))
        text = self.recorder.last_text
        self.assertIn(self.invoice.invoice_number, text)
        self.assertIn('۱۳۰٬۰۰۰', text)  # final = 150000 - 20000 discount
        self.assertIn('سرویس تست', text)
        attempt = BaleInvoiceRequest.objects.get(chat_id=CHAT_ID)
        self.assertTrue(attempt.granted)

    def test_owner_gets_summary_by_inv_form(self):
        handle_update(make_update(text=self.invoice.invoice_number))
        self.assertIn('جمع کل', self.recorder.last_text)

    def test_owner_gets_summary_by_persian_digits(self):
        persian = self.digits.translate(str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹'))
        handle_update(make_update(text=persian))
        self.assertIn('جمع کل', self.recorder.last_text)

    def test_other_customers_invoice_gets_uniform_not_found(self):
        other_digits = str(int(self.other_invoice.invoice_number.split('-')[1]))
        handle_update(make_update(text=other_digits))
        self.assertEqual(self.recorder.last_text, INVOICE_NOT_FOUND_TEXT)
        self.assertNotIn('جمع کل', self.recorder.last_text)
        attempt = BaleInvoiceRequest.objects.get(chat_id=CHAT_ID)
        self.assertFalse(attempt.granted)

    def test_nonexistent_number_reply_is_identical(self):
        other_digits = str(int(self.other_invoice.invoice_number.split('-')[1]))
        handle_update(make_update(text=other_digits))
        foreign_reply = self.recorder.last_text
        handle_update(make_update(text='999999'))
        missing_reply = self.recorder.last_text
        self.assertEqual(foreign_reply, missing_reply)
        self.assertEqual(missing_reply, INVOICE_NOT_FOUND_TEXT)

    def test_rate_limit_after_ten_requests(self):
        for _ in range(10):
            handle_update(make_update(text=self.digits))
        self.assertEqual(BaleInvoiceRequest.objects.filter(chat_id=CHAT_ID).count(), 10)
        handle_update(make_update(text=self.digits))
        self.assertEqual(self.recorder.last_text, RATE_LIMIT_TEXT)
        # The blocked attempt is logged too.
        self.assertEqual(BaleInvoiceRequest.objects.filter(chat_id=CHAT_ID).count(), 11)

    def test_unbound_chat_gets_help_not_invoice_data(self):
        handle_update(make_update(text=self.digits, chat_id=OTHER_CHAT_ID))
        self.assertEqual(self.recorder.last_text, UNBOUND_HELP_TEXT)
        self.assertNotIn('جمع کل', self.recorder.last_text or '')
        self.assertFalse(BaleInvoiceRequest.objects.filter(chat_id=OTHER_CHAT_ID).exists())


class NotifyInvoiceIssuedTests(BaleCustomersBase):
    def setUp(self):
        super().setUp()
        self.bind_active()
        self.invoice = Invoice.objects.create(
            customer=self.customer, status='pending', total_amount=Decimal('50000'),
        )

    def test_flag_off_sends_nothing_even_with_active_binding(self):
        with override_settings(BALE_NOTIFY_CUSTOMERS=False, BALE_BOT_TOKEN='test-token'):
            status, _detail = notify_invoice_issued(self.invoice)
        self.assertEqual(status, 'disabled')
        self.assertEqual(self.recorder.calls, [])

    def test_flag_on_sends_one_message(self):
        with override_settings(BALE_NOTIFY_CUSTOMERS=True, BALE_BOT_TOKEN='test-token'):
            status, _detail = notify_invoice_issued(self.invoice)
        self.assertEqual(status, 'sent')
        self.assertEqual(len(self.recorder.calls), 1)
        self.assertIn(self.invoice.invoice_number, self.recorder.last_text)


class BaleBotClientTests(TestCase):
    """get_updates / send_document at the bale_bot module boundary."""

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json.dumps({'ok': True, 'result': []}).encode('utf-8')

    def test_get_updates_payload(self):
        from api.services import bale_bot

        with override_settings(BALE_BOT_TOKEN='test-token'):
            with mock.patch(
                'api.services.bale_bot.urllib.request.urlopen',
                return_value=self.FakeResponse(),
            ) as opener:
                body = bale_bot.get_updates(offset=7, timeout=30)
        self.assertTrue(body['ok'])
        request = opener.call_args[0][0]
        self.assertTrue(request.full_url.endswith('/getUpdates'))
        payload = json.loads(request.data.decode('utf-8'))
        self.assertEqual(payload, {'offset': 7, 'timeout': 30})

    def test_send_document_multipart(self):
        from api.services import bale_bot

        with override_settings(BALE_BOT_TOKEN='test-token'):
            with mock.patch(
                'api.services.bale_bot.urllib.request.urlopen',
                return_value=self.FakeResponse(),
            ) as opener:
                body = bale_bot.send_document(123, b'PDF-BYTES', 'invoice.pdf', caption='فاکتور')
        self.assertTrue(body['ok'])
        request = opener.call_args[0][0]
        self.assertTrue(request.full_url.endswith('/sendDocument'))
        self.assertIn('multipart/form-data', request.headers['Content-type'])
        self.assertIn(b'PDF-BYTES', request.data)
        self.assertIn(b'invoice.pdf', request.data)
        self.assertIn('فاکتور'.encode('utf-8'), request.data)

    def test_send_message_reply_markup_omitted_by_default(self):
        from api.services import bale_bot

        with override_settings(BALE_BOT_TOKEN='test-token'):
            with mock.patch(
                'api.services.bale_bot.urllib.request.urlopen',
                return_value=self.FakeResponse(),
            ) as opener:
                bale_bot.send_message(1, 'سلام')
        payload = json.loads(opener.call_args[0][0].data.decode('utf-8'))
        self.assertNotIn('reply_markup', payload)

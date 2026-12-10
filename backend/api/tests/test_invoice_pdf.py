"""Server-side invoice PDF (Bale phase 3): rendering + delivery.

The PDF builder runs for real (bundled Vazirmatn font, reportlab);
only the bale_bot transport boundary is mocked — no network.
"""

from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from api.models import BaleBinding, Customer, Invoice, InvoiceItem
from api.services import bale_customers
from api.services.bale_customers import deliver_invoice_copy
from api.services.invoice_pdf import build_invoice_pdf, fa

CHAT_ID = 777001


def make_invoice(customer=None, **overrides):
    fields = {
        'customer': customer,
        'status': 'paid',
        'total_amount': Decimal('150000'),
        'discount': Decimal('20000'),
        'tax': Decimal('9'),
        'paid_at': timezone.now(),
    }
    fields.update(overrides)
    invoice = Invoice.objects.create(**fields)
    InvoiceItem.objects.create(
        invoice=invoice, service_title_snapshot='سرویس تست',
        quantity=2, main_price=Decimal('50000'), extra_price=Decimal('25000'),
    )
    return invoice


class FaShapingTests(TestCase):
    def test_persian_word_is_shaped_to_presentation_forms(self):
        shaped = fa('سلام')
        self.assertNotEqual(shaped, 'سلام')
        self.assertTrue(
            any('\ufb50' <= ch <= '\ufeff' for ch in shaped),
            f'no presentation-form characters in {shaped!r}',
        )

    def test_pure_latin_is_unchanged(self):
        self.assertEqual(fa('INV-00123'), 'INV-00123')
        self.assertEqual(fa('12345'), '12345')

    def test_none_and_empty(self):
        self.assertEqual(fa(None), '')
        self.assertEqual(fa(''), '')


class BuildInvoicePdfTests(TestCase):
    def setUp(self):
        self.customer = Customer.objects.create(name='علی رضایی', phone='09121112233')

    def test_full_invoice_renders_a_real_pdf(self):
        invoice = make_invoice(customer=self.customer)
        pdf = build_invoice_pdf(invoice)
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertGreater(len(pdf), 3 * 1024)

    def test_invoice_without_items_or_customer_still_renders(self):
        invoice = Invoice.objects.create(status='pending', total_amount=Decimal('0'))
        pdf = build_invoice_pdf(invoice)
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertGreater(len(pdf), 1024)

    def test_paper_size_is_honoured(self):
        invoice = make_invoice(customer=self.customer, paper_size='a4')
        pdf_a4 = build_invoice_pdf(invoice)
        invoice.paper_size = 'a5'
        pdf_a5 = build_invoice_pdf(invoice)
        self.assertTrue(pdf_a4.startswith(b'%PDF'))
        self.assertTrue(pdf_a5.startswith(b'%PDF'))
        # A4 and A5 documents differ (page geometry is embedded).
        self.assertNotEqual(pdf_a4, pdf_a5)


class DeliverInvoiceCopyPdfTests(TestCase):
    def setUp(self):
        self.customer = Customer.objects.create(name='علی رضایی', phone='09121112233')
        self.binding = BaleBinding.objects.create(
            customer=self.customer, chat_id=CHAT_ID, phone='09121112233',
            status='active', verified_at=timezone.now(),
        )
        self.invoice = make_invoice(customer=self.customer)
        self.documents = []
        self.messages = []

        def fake_send_document(chat_id, file_bytes, filename, caption='', token=None):
            self.documents.append(
                {'chat_id': chat_id, 'bytes': file_bytes, 'filename': filename, 'caption': caption}
            )
            return {'ok': True, 'result': {'message_id': 1}}

        def fake_send_message(chat_id, text, token=None, reply_markup=None):
            self.messages.append({'chat_id': chat_id, 'text': text})
            return {'ok': True, 'result': {'message_id': 2}}

        self.fake_send_document = fake_send_document
        patchers = [
            mock.patch(
                'api.services.bale_customers.bale_bot.send_document', fake_send_document
            ),
            mock.patch(
                'api.services.bale_customers.bale_bot.send_message', fake_send_message
            ),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_owned_invoice_is_sent_as_pdf_document(self):
        self.assertTrue(deliver_invoice_copy(self.binding, self.invoice))
        self.assertEqual(len(self.documents), 1)
        document = self.documents[0]
        self.assertEqual(document['chat_id'], CHAT_ID)
        self.assertTrue(document['bytes'].startswith(b'%PDF'))
        self.assertEqual(document['filename'], f'invoice-{self.invoice.invoice_number}.pdf')
        self.assertIn(self.invoice.invoice_number, document['caption'])
        # The text summary is not sent when the PDF goes out.
        self.assertEqual(self.messages, [])

    def test_pdf_build_failure_falls_back_to_text_summary(self):
        with mock.patch(
            'api.services.invoice_pdf.build_invoice_pdf',
            side_effect=RuntimeError('render boom'),
        ):
            self.assertTrue(deliver_invoice_copy(self.binding, self.invoice))
        self.assertEqual(self.documents, [])
        self.assertEqual(len(self.messages), 1)
        self.assertIn('جمع کل', self.messages[0]['text'])
        self.assertIn(self.invoice.invoice_number, self.messages[0]['text'])

    def test_send_failure_falls_back_to_text_summary(self):
        def failing_send_document(chat_id, file_bytes, filename, caption='', token=None):
            raise RuntimeError('Bale API returned HTTP 500')

        with mock.patch(
            'api.services.bale_customers.bale_bot.send_document', failing_send_document
        ):
            self.assertTrue(deliver_invoice_copy(self.binding, self.invoice))
        self.assertEqual(len(self.messages), 1)
        self.assertIn('جمع کل', self.messages[0]['text'])

    def test_ok_false_document_send_falls_back(self):
        def rejected_send_document(chat_id, file_bytes, filename, caption='', token=None):
            return {'ok': False, 'description': 'chat not found'}

        with mock.patch(
            'api.services.bale_customers.bale_bot.send_document', rejected_send_document
        ):
            self.assertTrue(deliver_invoice_copy(self.binding, self.invoice))
        self.assertEqual(len(self.messages), 1)
        self.assertIn('جمع کل', self.messages[0]['text'])

    def test_summary_builder_still_available(self):
        summary = bale_customers.build_invoice_summary(self.invoice)
        self.assertIn(self.invoice.invoice_number, summary)
        self.assertIn('جمع کل', summary)

"""Receipts book CSV: recorded payments by payment date.

Every other export is keyed by the invoice's issue date, so the
end-of-day question "what came in today, how much cash versus card?"
had no answer — a payment settling last month's invoice today was
invisible in today's report. This export ranges over ``paid_at``
(local dates, inclusive), oldest first, with a subtotal per method
and a grand total for drawer/POS reconciliation. Only recorded
payments appear (a legacy paid invoice with no payment rows has no
known receipt time or method), a payment on a since-cancelled invoice
stays visible with its status, formula-looking text stays literal,
and malformed filters are a 400, not a 500.
"""

import csv
import io
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.core.cache import cache
from rest_framework.test import APITestCase

from api.models import Customer, Invoice, InvoicePayment

TEHRAN = ZoneInfo('Asia/Tehran')


def at(day, hour=10, minute=30):
    return datetime(2026, 12, day, hour, minute, tzinfo=TEHRAN)


class PaymentReceiptsExportTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_superuser(
            username='owner', password='secret-pass-1')
        self.client.force_authenticate(self.user)
        self.customer = Customer.objects.create(name='مشتری نمونه')

        # Issued in November, settled in December: the payment must
        # land in December's receipts, not November's report.
        self.old_invoice = Invoice.objects.create(
            customer=self.customer, total_amount=Decimal(400000),
            status='pending',
            date=datetime(2026, 11, 1, 9, 0, tzinfo=TEHRAN))
        # Legacy paid invoice with no payment rows: no receipt invented.
        Invoice.objects.create(
            customer=self.customer, total_amount=Decimal(999000),
            status='paid',
            date=datetime(2026, 12, 18, 9, 0, tzinfo=TEHRAN))
        self.cancelled = Invoice.objects.create(
            customer=self.customer, total_amount=Decimal(30000),
            status='cancelled',
            date=datetime(2026, 12, 18, 9, 0, tzinfo=TEHRAN))

        def pay(invoice, amount, method, when, **kwargs):
            return InvoicePayment.objects.create(
                invoice=invoice, amount=Decimal(amount), method=method,
                paid_at=when, created_by=self.user, **kwargs)

        # Inserted out of chronological order on purpose.
        pay(self.old_invoice, 200000, 'card', at(18, 12, 0),
            reference='پیگیری ۱۲۳')
        pay(self.old_invoice, 50000, 'transfer', at(17))
        pay(self.old_invoice, 100000, 'cash', at(18, 10, 30),
            note='پرداخت اول')
        pay(self.cancelled, 30000, 'cash', at(18, 13, 0))

    def export_rows(self, params=None):
        response = self.client.get(
            '/api/invoices/payments_export_csv/', params or {})
        self.assertEqual(response.status_code, 200)
        body = response.content.decode('utf-8')
        # BOM for Excel, exactly once at the very start.
        self.assertTrue(body.startswith('\ufeff'))
        self.assertEqual(body.count('\ufeff'), 1)
        return response, list(csv.reader(io.StringIO(body.lstrip('\ufeff'))))

    def test_range_is_by_payment_date_with_method_subtotals(self):
        response, rows = self.export_rows(
            {'date_from': '2026-12-18', 'date_to': '2026-12-18'})
        self.assertIn('text/csv', response['Content-Type'])
        self.assertIn('payments.csv', response['Content-Disposition'])
        self.assertEqual(rows[0], [
            'تاریخ پرداخت', 'شماره فاکتور', 'مشتری', 'روش پرداخت',
            'مبلغ (تومان)', 'مرجع', 'ثبت‌کننده', 'وضعیت فاکتور', 'توضیحات',
        ])
        # The 17th's transfer is out; the November invoice's payments
        # are in, oldest first; the cancelled invoice's cash stays
        # visible with its status instead of silently moving totals.
        data = rows[1:-3]
        self.assertEqual([row[4] for row in data],
                         ['100000', '200000', '30000'])
        self.assertEqual(data[0][0], '1405/09/27 10:30')
        self.assertEqual(data[0][1], self.old_invoice.invoice_number)
        self.assertEqual(data[0][2], 'مشتری نمونه')
        self.assertEqual(data[0][3], 'نقدی')
        self.assertEqual(data[0][8], 'پرداخت اول')
        self.assertEqual(data[1][3], 'کارت‌خوان')
        self.assertEqual(data[1][5], 'پیگیری ۱۲۳')
        self.assertEqual(data[2][7], 'لغو شده')
        # Subtotals in cash/card/transfer order, then the grand total;
        # the legacy paid invoice's 999000 is nowhere in the file.
        self.assertEqual(rows[-3][0], 'جمع نقدی')
        self.assertEqual(rows[-3][4], '130000')
        self.assertEqual(rows[-2][0], 'جمع کارت‌خوان')
        self.assertEqual(rows[-2][4], '200000')
        self.assertEqual(rows[-1][0], 'جمع کل دریافت‌ها')
        self.assertEqual(rows[-1][4], '330000')

    def test_method_filter_narrows_rows_and_totals(self):
        _response, rows = self.export_rows({'method': 'card'})
        self.assertEqual(len(rows), 1 + 1 + 2)
        self.assertEqual(rows[1][3], 'کارت‌خوان')
        self.assertEqual(rows[-2][0], 'جمع کارت‌خوان')
        self.assertEqual(rows[-1][4], '200000')

    def test_unfiltered_export_covers_every_recorded_payment(self):
        _response, rows = self.export_rows()
        self.assertEqual([row[4] for row in rows[1:-4]],
                         ['50000', '100000', '200000', '30000'])
        self.assertEqual([row[0] for row in rows[-4:-1]],
                         ['جمع نقدی', 'جمع کارت‌خوان',
                          'جمع کارت‌به‌کارت / حواله'])
        self.assertEqual(rows[-1][4], '380000')

    def test_empty_range_still_has_header_and_zero_total(self):
        _response, rows = self.export_rows(
            {'date_from': '2027-01-01', 'date_to': '2027-01-31'})
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][0], 'جمع کل دریافت‌ها')
        self.assertEqual(rows[1][4], '0')

    def test_formula_looking_text_stays_literal(self):
        self.customer.name = '=SUM(A1:A9)'
        self.customer.save()
        _response, rows = self.export_rows({'method': 'cash'})
        self.assertTrue(rows[1][2].startswith("'="))

    def test_malformed_filters_are_400_not_500(self):
        for params in ({'date_from': 'not-a-date'},
                       {'date_to': '2026-13-40'},
                       {'method': 'cheque'}):
            response = self.client.get(
                '/api/invoices/payments_export_csv/', params)
            self.assertEqual(response.status_code, 400, params)

    def test_requires_authentication(self):
        self.client.force_authenticate(None)
        response = self.client.get('/api/invoices/payments_export_csv/')
        self.assertIn(response.status_code, (401, 403))

"""Report «مبلغ دریافت‌شده» counts issued invoices only.

A manager can cancel a paid invoice and its recorded payments stay on
the row; a draft can carry a payment row too. The reports page summed
those payments into total received, the per-method breakdown and the
monthly trend, and the monthly amount counted the cancelled invoice's
value again — while «ارزش فاکتورها», the rankings and the customer's
«مجموع پرداختی» already follow the issued scope (pending + paid,
legacy settlement included). These tests lock that one scope on the
report and the Excel summary, with the by-status breakdown, the total
count and the detail sheets still showing every document.
"""

import io
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from api.models import Customer, Invoice, InvoicePayment


class ReportReceivedScopeTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='owner', password='x')
        self.client.force_authenticate(self.user)

        customer = Customer.objects.create(name='مشتری نمونه')
        now = timezone.now()
        # Legacy paid invoice: 20000 recorded of 50000 final counts as
        # the full 50000 (legacy settlement), by cash.
        settled = Invoice.objects.create(
            customer=customer, status='paid', date=now,
            total_amount=Decimal('50000'))
        InvoicePayment.objects.create(
            invoice=settled, amount=Decimal('20000'), method='cash')
        # Pending invoice partly paid by card: 10000 received.
        pending = Invoice.objects.create(
            customer=customer, status='pending', date=now,
            total_amount=Decimal('30000'))
        InvoicePayment.objects.create(
            invoice=pending, amount=Decimal('10000'), method='card')
        # Cancelled after payment and a draft with a payment row:
        # neither was a sale that stands, so neither payment is
        # «مبلغ دریافت‌شده» — however large.
        cancelled = Invoice.objects.create(
            customer=customer, status='cancelled', date=now,
            total_amount=Decimal('900000'))
        InvoicePayment.objects.create(
            invoice=cancelled, amount=Decimal('900000'), method='cash')
        draft = Invoice.objects.create(
            customer=customer, status='draft', date=now,
            total_amount=Decimal('800000'))
        InvoicePayment.objects.create(
            invoice=draft, amount=Decimal('800000'), method='card')

    def test_report_received_and_monthly_only_count_issued(self):
        data = self.client.get('/api/invoices/report/').data
        self.assertEqual(data['total_revenue'], 60000)
        self.assertEqual(data['invoice_amount'], 80000)
        methods = {row['name']: row['amount'] for row in data['payment_methods']}
        self.assertEqual(methods, {'نقدی': 20000, 'کارت‌خوان': 10000})
        # Monthly buckets sum to the headline totals.
        self.assertEqual(sum(row['count'] for row in data['monthly']), 2)
        self.assertEqual(
            sum(row['amount'] for row in data['monthly']),
            data['invoice_amount'])
        self.assertEqual(
            sum(row['received'] for row in data['monthly']),
            data['total_revenue'])

    def test_status_breakdown_and_count_still_show_every_document(self):
        data = self.client.get('/api/invoices/report/').data
        self.assertEqual(data['total_count'], 4)
        self.assertEqual(data['by_status']['cancelled']['count'], 1)
        self.assertEqual(data['by_status']['draft']['count'], 1)
        self.assertEqual(len(data['invoices']), 4)

    def test_excel_summary_received_uses_the_same_scope(self):
        from openpyxl import load_workbook

        response = self.client.get('/api/invoices/export_excel/')
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(io.BytesIO(response.content))
        summary = {row[0].value: row[1].value
                   for row in workbook['خلاصه'].iter_rows() if row[0].value}
        self.assertEqual(summary['تعداد فاکتور'], 4)
        self.assertEqual(summary['مبلغ دریافت‌شده'], 60000)
        # Detail sheets still list every payment, now with the invoice
        # status explicit so the cancelled row is never silent.
        payments = workbook['پرداخت‌ها']
        self.assertEqual(payments.max_row, 5)  # header + 4 payments
        header = [cell.value for cell in payments[1]]
        self.assertEqual(header[-1], 'وضعیت فاکتور')
        statuses = {row[-1].value for row in payments.iter_rows(min_row=2)}
        self.assertIn('لغو شده', statuses)

    def test_only_draft_and_cancelled_report_zero_received(self):
        Invoice.objects.filter(status__in=('pending', 'paid')).delete()
        data = self.client.get('/api/invoices/report/').data
        self.assertEqual(data['total_revenue'], 0)
        self.assertEqual(data['payment_methods'], [])
        self.assertEqual(data['monthly'], [])
        self.assertEqual(data['total_count'], 2)

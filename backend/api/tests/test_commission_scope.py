"""Earned-commission scope: issued invoices only.

Commission income is the office's real revenue, counted when the
invoice is paid or its commission flag is settled while still pending.
A draft or cancelled invoice carrying a stale ``commission_paid`` flag
was never sold, so its commission must not inflate the dashboard
totals/monthly revenue, the report's commission/net profit, the Excel
summary, or the invoices page's "commission paid" tab and filter —
the same issued-invoice rule the staff/dashboard-top fixes applied.
"""

import io
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from api.models import Invoice


class CommissionScopeTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_superuser(
            username='owner', password='owner-pass-123')
        self.client.force_authenticate(self.user)
        now = timezone.now()
        # Earned: paid invoice, and pending with commission settled.
        Invoice.objects.create(
            status='paid', date=now, commission_total=Decimal(7000))
        self.pending_settled = Invoice.objects.create(
            status='pending', date=now, commission_paid=True,
            commission_total=Decimal(3000))
        # Not earned yet: pending, commission not settled.
        Invoice.objects.create(
            status='pending', date=now, commission_total=Decimal(5000))
        # Never sold: a stale flag must not create income, however large.
        Invoice.objects.create(
            status='draft', date=now, commission_paid=True,
            commission_total=Decimal(900000))
        Invoice.objects.create(
            status='cancelled', date=now, commission_paid=True,
            commission_total=Decimal(800000))
        self.earned = 10000

    def test_dashboard_totals_and_monthly_revenue(self):
        data = self.client.get('/api/dashboard/stats/').data
        self.assertEqual(data['total_revenue'], self.earned)
        self.assertEqual(data['total_commission'], self.earned)
        self.assertEqual(data['net_profit'], self.earned)
        # Last bucket is the current Jalali month; all seeds are today.
        self.assertEqual(data['monthly_revenue'][-1]['revenue'], self.earned)
        self.assertEqual(data['monthly_revenue'][-1]['profit'], self.earned)

    def test_report_commission_and_net_profit(self):
        data = self.client.get('/api/invoices/report/').data
        self.assertEqual(data['total_commission'], self.earned)
        self.assertEqual(data['net_profit'], self.earned)

    def test_excel_summary_commission_and_net_profit(self):
        from openpyxl import load_workbook

        response = self.client.get('/api/invoices/export_excel/')
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(io.BytesIO(response.content))
        summary = {row[0].value: row[1].value
                   for row in workbook['خلاصه'].iter_rows() if row[0].value}
        self.assertEqual(summary['کارمزد فاکتورهای پرداخت‌شده'], self.earned)
        self.assertEqual(summary['سود خالص'], self.earned)

    def test_invoice_tab_counts_and_filter(self):
        counts = self.client.get('/api/invoices/stats/').data
        self.assertEqual(counts['all'], 5)
        self.assertEqual(counts['paid'], 1)
        # Pending tab excludes the settled one; the commission tab holds
        # only that pending invoice, never the draft/cancelled flags.
        self.assertEqual(counts['pending'], 1)
        self.assertEqual(counts['commission_paid'], 1)

        rows = self.client.get('/api/invoices/?status=commission_paid').data
        self.assertEqual([row['id'] for row in rows],
                         [self.pending_settled.id])

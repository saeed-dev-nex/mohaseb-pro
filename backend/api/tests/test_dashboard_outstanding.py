"""Dashboard receivables card counts open balances, and links to them.

The «در انتظار پرداخت» card used to count every pending invoice —
including settled-but-pending ones that owe nothing — and showed no
amount, while the invoice list's pending tab hides commission-settled
invoices that still owe their balance. So the card disagreed with both
the tab and the reports/aging pending total. Now the card counts and
sums only open balances, and ``?outstanding=true`` lists exactly those
rows (the filtered CSV export reuses the same queryset).
"""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from api.models import Customer, Invoice, InvoicePayment
from api.services.reports import build_report_data


class DashboardOutstandingTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_superuser(
            username='owner', password='test-pass-123')
        self.client.force_authenticate(self.user)
        self.today = timezone.localdate()
        self.customer = Customer.objects.create(name='مشتری مطالبات')

        # Open, partly paid: 70k of 100k still owed.
        self.open_partial = self._invoice(
            '100000', due=self.today + timedelta(days=10), paid='30000')
        # Commission settled but balance open, no due date: still owed,
        # even though the pending tab hides it.
        self.open_commission = self._invoice('50000', due=None)
        self.open_commission.commission_paid = True
        self.open_commission.save(update_fields=['commission_paid'])
        # Settled / overpaid pending: owe nothing.
        self.settled = self._invoice(
            '900000', due=self.today - timedelta(days=30), paid='900000')
        self.overpaid = self._invoice(
            '800000', due=self.today + timedelta(days=2), paid='810000')
        # Other statuses never enter receivables.
        self._invoice('60000', status='paid')
        self._invoice('70000', status='draft')
        self._invoice('80000', status='cancelled')

    def _invoice(self, total, *, status='pending', due=None, paid=None):
        invoice = Invoice.objects.create(
            customer=self.customer, status=status,
            total_amount=Decimal(total), due_date=due)
        if paid:
            InvoicePayment.objects.create(
                invoice=invoice, amount=Decimal(paid), created_by=self.user)
        return invoice

    def test_dashboard_pending_card_is_open_balances_with_amount(self):
        response = self.client.get('/api/dashboard/stats/')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data['pending_invoices'], 2)
        self.assertEqual(response.data['pending_amount'], 120000)
        # The same money the reports page calls pending.
        report, _rows = build_report_data()
        self.assertEqual(response.data['pending_amount'],
                         report['pending_amount'])

    def test_outstanding_list_matches_the_card(self):
        response = self.client.get('/api/invoices/?outstanding=true')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            {row['id'] for row in response.data},
            {self.open_partial.id, self.open_commission.id})

        paged = self.client.get('/api/invoices/?outstanding=true&page=1')
        self.assertEqual(paged.status_code, 200, paged.content)
        self.assertEqual(paged.data['count'], 2)

    def test_overdue_stays_the_past_due_subset_of_outstanding(self):
        overdue_open = self._invoice(
            '40000', due=self.today - timedelta(days=1))
        response = self.client.get(
            '/api/invoices/?outstanding=true&overdue=true')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            {row['id'] for row in response.data}, {overdue_open.id})

        stats = self.client.get('/api/dashboard/stats/')
        self.assertEqual(stats.data['pending_invoices'], 3)
        self.assertEqual(stats.data['pending_amount'], 160000)
        self.assertEqual(stats.data['overdue_invoices'], 1)
        self.assertEqual(stats.data['overdue_amount'], 40000)

    def test_outstanding_requires_authentication(self):
        self.client.force_authenticate(None)
        response = self.client.get('/api/invoices/?outstanding=true')
        self.assertIn(response.status_code, (401, 403))

"""Receivables aging endpoint: pending balances by days overdue.

The overdue tab listed every late invoice flat; these tests lock the
bucket contract the aging cards depend on: remaining balance (not the
gross total) ages, due today is current rather than overdue, boundary
days land in the right bucket, no due date is its own bucket, and
settled/cancelled/draft or fully-paid-pending invoices owe nothing.
"""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from api.models import Invoice, InvoicePayment


class InvoiceAgingTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='ager', password='x')
        self.client.force_authenticate(self.user)
        self.today = timezone.localdate()

    def make(self, amount, *, status='pending', due_offset=10, paid=0):
        invoice = Invoice.objects.create(
            total_amount=Decimal(amount),
            status=status,
            due_date=(None if due_offset is None
                      else self.today + timedelta(days=due_offset)),
        )
        if paid:
            InvoicePayment.objects.create(
                invoice=invoice, amount=Decimal(paid))
        return invoice

    def aging(self):
        response = self.client.get('/api/invoices/aging/')
        self.assertEqual(response.status_code, 200)
        return response.data

    def test_empty_aging_is_all_zeroes(self):
        data = self.aging()
        self.assertEqual(data['today'], self.today.isoformat())
        for bucket in ('current', 'no_due_date', 'overdue_1_30',
                       'overdue_31_60', 'overdue_61_90',
                       'overdue_over_90', 'overdue_total', 'pending_total'):
            self.assertEqual(data[bucket], {'count': 0, 'total': 0}, bucket)

    def test_bucket_boundaries(self):
        self.make(10000, due_offset=5)       # not due yet
        self.make(20000, due_offset=0)       # due today: current
        self.make(30000, due_offset=None)    # no due date
        self.make(40000, due_offset=-1)      # first overdue day
        self.make(50000, due_offset=-30)     # last day of 1-30
        self.make(60000, due_offset=-31)
        self.make(70000, due_offset=-60)
        self.make(80000, due_offset=-61)
        self.make(90000, due_offset=-90)
        self.make(100000, due_offset=-91)
        data = self.aging()
        self.assertEqual(data['current'], {'count': 2, 'total': 30000})
        self.assertEqual(data['no_due_date'], {'count': 1, 'total': 30000})
        self.assertEqual(data['overdue_1_30'], {'count': 2, 'total': 90000})
        self.assertEqual(data['overdue_31_60'], {'count': 2, 'total': 130000})
        self.assertEqual(data['overdue_61_90'], {'count': 2, 'total': 170000})
        self.assertEqual(data['overdue_over_90'],
                         {'count': 1, 'total': 100000})
        self.assertEqual(data['overdue_total'],
                         {'count': 7, 'total': 490000})
        self.assertEqual(data['pending_total'],
                         {'count': 10, 'total': 550000})

    def test_only_remaining_balance_ages(self):
        # Half paid: only the unpaid half is a receivable.
        self.make(100000, due_offset=-45, paid=40000)
        # Fully covered by payments but still marked pending: owes 0.
        self.make(50000, due_offset=-45, paid=50000)
        # Overpaid pending invoice: remaining floors at zero.
        self.make(50000, due_offset=-45, paid=60000)
        data = self.aging()
        self.assertEqual(data['overdue_31_60'],
                         {'count': 1, 'total': 60000})
        self.assertEqual(data['pending_total'],
                         {'count': 1, 'total': 60000})

    def test_non_pending_invoices_never_age(self):
        for status in ('paid', 'cancelled', 'draft'):
            self.make(100000, status=status, due_offset=-120)
        data = self.aging()
        self.assertEqual(data['pending_total'], {'count': 0, 'total': 0})

    def test_aging_requires_authentication(self):
        self.client.force_authenticate(None)
        response = self.client.get('/api/invoices/aging/')
        self.assertIn(response.status_code, (401, 403))

"""Settled-but-pending invoices are not overdue anywhere.

A pending invoice whose recorded payments already cover its final
amount owes nothing. The aging cards and the overdue chase-list CSV
already excluded it, but the reminders digest, the dashboard overdue
card, the reports overdue tab and the invoice-list ``?overdue=true``
filter still counted and listed it — so the
owner was told to chase a balance that was already paid, and the tab
count disagreed with the aging total right above it.
"""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from api.models import Customer, Invoice, InvoicePayment
from api.services.reminders import build_reminders, format_digest


class OverdueSettledScopeTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_superuser(
            username='owner', password='test-pass-123')
        self.client.force_authenticate(self.user)
        self.today = timezone.localdate()
        self.customer = Customer.objects.create(name='مشتری پیگیری')

        # Real overdue: 100k final, 30k paid, 70k still to chase.
        self.overdue = self._invoice(
            '100000', due=self.today - timedelta(days=5), paid='30000')
        # Settled but still pending, long past due: owes nothing.
        self.settled_overdue = self._invoice(
            '900000', due=self.today - timedelta(days=30), paid='900000')
        # Real due-soon.
        self.due_soon = self._invoice(
            '40000', due=self.today + timedelta(days=3))
        # Overpaid pending due soon: remaining floors at zero.
        self.settled_due_soon = self._invoice(
            '800000', due=self.today + timedelta(days=2), paid='810000')

    def _invoice(self, total, *, due, paid=None):
        invoice = Invoice.objects.create(
            customer=self.customer, status='pending',
            total_amount=Decimal(total), due_date=due)
        if paid:
            InvoicePayment.objects.create(
                invoice=invoice, amount=Decimal(paid), created_by=self.user)
        return invoice

    def test_reminders_digest_only_chases_open_balances(self):
        digest = build_reminders(today=self.today, within_days=7)
        totals = digest['totals']
        self.assertEqual(totals['overdue_invoices_count'], 1)
        self.assertEqual(totals['overdue_invoices_amount'], 70000)
        self.assertEqual(
            [row['id'] for row in digest['overdue_invoices']],
            [self.overdue.id])
        self.assertEqual(totals['due_soon_invoices_count'], 1)
        self.assertEqual(totals['due_soon_invoices_amount'], 40000)
        text = format_digest(digest)
        self.assertNotIn(self.settled_overdue.invoice_number, text)
        self.assertNotIn(self.settled_due_soon.invoice_number, text)

    def test_dashboard_overdue_card_matches_open_balances(self):
        response = self.client.get('/api/dashboard/stats/')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data['overdue_invoices'], 1)
        self.assertEqual(response.data['overdue_amount'], 70000)
        self.assertEqual(
            [row['id'] for row in response.data['overdue_items']],
            [self.overdue.id])

    def test_overdue_tab_list_matches_aging_scope(self):
        response = self.client.get('/api/invoices/overdue/')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            [row['id'] for row in response.data], [self.overdue.id])

    def test_invoice_list_overdue_filter_matches_chase_scope(self):
        # A commission-settled overdue invoice is still chased for its
        # balance; the pending tab hides it, the overdue filter must not.
        commission_overdue = self._invoice(
            '50000', due=self.today - timedelta(days=1))
        commission_overdue.commission_paid = True
        commission_overdue.save(update_fields=['commission_paid'])
        # Due today is not overdue yet, however open the balance.
        self._invoice('60000', due=self.today)

        response = self.client.get('/api/invoices/?overdue=true')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            {row['id'] for row in response.data},
            {self.overdue.id, commission_overdue.id})

        paged = self.client.get('/api/invoices/?overdue=true&page=1')
        self.assertEqual(paged.status_code, 200, paged.content)
        self.assertEqual(paged.data['count'], 2)

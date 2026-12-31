"""The invoice list exports exactly the rows it shows.

Every other list page (customers, services, expenses, cheques, staff)
exports its current filtered view, but the invoice list — the page
with the richest filters — had no export at all, and the only invoice
CSV (from the reports page) understood just a date range, a raw status
and a customer search. Filtering the list down to, say, one vehicle's
unpaid invoices and handing that to the accountant meant screenshots.

``export_csv?filtered=1`` now reuses the list queryset verbatim, so
the pending tab's commission-settled exclusion, the commission_paid
bucket, search and the overdue chase definition all match the screen.
Without ``filtered`` the reports contract is unchanged: there
``status=pending`` means every pending invoice, matching the report
and Excel scope. Both modes end with a totals row summed from the
rows above it.
"""

import csv
import io
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from api.models import Customer, Invoice, InvoicePayment


class InvoiceListExportTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_superuser(
            username='owner', password='test-pass-123')
        self.client.force_authenticate(self.user)
        self.today = timezone.localdate()
        self.customer = Customer.objects.create(name='مشتری خروجی')

        # Pending tab row: 100k final, 30k recorded, 70k remaining.
        self.pending = self._invoice('100000', status='pending', paid='30000')
        # Commission-settled pending: hidden by the pending tab, its
        # own bucket, still owed in full.
        self.commission = self._invoice(
            '50000', status='pending', commission_paid=True)
        self.paid = self._invoice('80000', status='paid', paid='80000')
        self.draft = self._invoice('60000', status='draft')
        self.cancelled = self._invoice('40000', status='cancelled')

    def _invoice(self, total, *, status, paid=None, commission_paid=False,
                 due=None, plate=''):
        invoice = Invoice.objects.create(
            customer=self.customer, status=status,
            total_amount=Decimal(total), commission_paid=commission_paid,
            due_date=due, vehicle_plate=plate)
        if paid:
            InvoicePayment.objects.create(
                invoice=invoice, amount=Decimal(paid), created_by=self.user)
        return invoice

    def _rows(self, params):
        response = self.client.get('/api/invoices/export_csv/', params)
        self.assertEqual(response.status_code, 200, response.content)
        rows = list(csv.reader(io.StringIO(
            response.content.decode('utf-8-sig'))))
        return rows[0], rows[1:-1], rows[-1]

    def test_filtered_pending_tab_excludes_commission_settled(self):
        _header, data, totals = self._rows(
            {'filtered': '1', 'status': 'pending'})
        self.assertEqual([row[0] for row in data],
                         [self.pending.invoice_number])
        # جمع row: total/final 100k, paid 30k, remaining 70k.
        self.assertEqual(totals[0], 'جمع')
        self.assertEqual(
            [totals[3], totals[8], totals[9], totals[10]],
            ['100000', '100000', '30000', '70000'])

    def test_filtered_commission_bucket_and_search(self):
        _header, data, totals = self._rows(
            {'filtered': '1', 'status': 'commission_paid'})
        self.assertEqual([row[0] for row in data],
                         [self.commission.invoice_number])
        self.assertEqual(totals[10], '50000')

        plated = self._invoice(
            '70000', status='pending', plate='12ب345')
        _header, data, _totals = self._rows(
            {'filtered': '1', 'search': '12ب345'})
        self.assertEqual([row[0] for row in data],
                         [plated.invoice_number])

    def test_filtered_overdue_matches_list_definition(self):
        overdue = self._invoice(
            '90000', status='pending',
            due=self.today - timedelta(days=2), paid='10000')
        # Settled-but-pending past due owes nothing; due today is not
        # overdue yet. Neither may appear.
        self._invoice('110000', status='pending',
                      due=self.today - timedelta(days=9), paid='110000')
        self._invoice('120000', status='pending', due=self.today)

        _header, data, totals = self._rows(
            {'filtered': '1', 'overdue': 'true'})
        self.assertEqual([row[0] for row in data],
                         [overdue.invoice_number])
        self.assertEqual(totals[10], '80000')

    def test_reports_contract_without_filtered_is_unchanged(self):
        # Reports scope: status=pending is every pending invoice,
        # commission-settled included, exactly like the Excel export.
        _header, data, totals = self._rows({'status': 'pending'})
        self.assertEqual(
            {row[0] for row in data},
            {self.pending.invoice_number, self.commission.invoice_number})
        self.assertEqual(totals[0], 'جمع')
        self.assertEqual(
            [totals[8], totals[9], totals[10]],
            ['150000', '30000', '120000'])

    def test_export_requires_authentication(self):
        self.client.force_authenticate(None)
        response = self.client.get(
            '/api/invoices/export_csv/', {'filtered': '1'})
        self.assertIn(response.status_code, (401, 403))

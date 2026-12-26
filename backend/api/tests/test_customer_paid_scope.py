"""Customer «مجموع پرداختی» counts issued invoices only.

A manager can cancel a paid invoice, and its recorded payments stay on
the row. ``Customer.total_paid`` summed payments over *every* invoice,
so the customers page (and the receivables CSV) kept crediting the
customer with money paid for a sale that was undone — while the same
customer's account statement, which only ledgers issued invoices,
showed no such credit. Draft invoices had the same leak. These tests
lock the issued scope (pending + paid, legacy settlement included) on
the model, the list/detail payloads, and the receivables export, with
``total_pending`` unchanged.
"""

import csv
import io
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from rest_framework.test import APITestCase

from api.models import Customer, Invoice, InvoicePayment


class CustomerPaidScopeTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='owner', password='x')
        self.client.force_authenticate(self.user)

        self.customer = Customer.objects.create(name='مشتری نمونه')
        # Legacy paid invoice: 20000 recorded of 50000 final counts as
        # the full 50000 (legacy settlement).
        settled = Invoice.objects.create(
            customer=self.customer, status='paid', total_amount=Decimal('50000'))
        InvoicePayment.objects.create(invoice=settled, amount=Decimal('20000'))
        # Pending invoice partly paid: 10000 paid, 20000 still owed.
        pending = Invoice.objects.create(
            customer=self.customer, status='pending', total_amount=Decimal('30000'))
        InvoicePayment.objects.create(invoice=pending, amount=Decimal('10000'))
        # Cancelled after payment and a draft with a payment row: neither
        # was a sale that stands, so neither payment is «مجموع پرداختی».
        cancelled = Invoice.objects.create(
            customer=self.customer, status='cancelled', total_amount=Decimal('900000'))
        InvoicePayment.objects.create(invoice=cancelled, amount=Decimal('900000'))
        draft = Invoice.objects.create(
            customer=self.customer, status='draft', total_amount=Decimal('800000'))
        InvoicePayment.objects.create(invoice=draft, amount=Decimal('800000'))

    def test_model_totals_only_count_issued_invoices(self):
        self.assertEqual(self.customer.total_paid, Decimal('60000'))
        self.assertEqual(self.customer.total_pending, Decimal('20000'))

    def test_list_and_detail_payloads_agree(self):
        rows = self.client.get('/api/customers/').data
        row = next(r for r in rows if r['id'] == self.customer.id)
        self.assertEqual(row['total_paid'], 60000)
        self.assertEqual(row['total_pending'], 20000)

        detail = self.client.get(f'/api/customers/{self.customer.id}/').data
        self.assertEqual(detail['total_paid'], 60000)
        self.assertEqual(detail['total_pending'], 20000)

    def test_receivables_export_uses_the_same_scope(self):
        response = self.client.get('/api/customers/export_csv/')
        self.assertEqual(response.status_code, 200)
        rows = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))
        row = next(r for r in rows[1:] if r[0] == 'مشتری نمونه')
        # Invoice count still counts every invoice document; the money
        # columns follow the issued scope.
        self.assertEqual(row[4:], ['4', '60000', '20000'])

    def test_customer_with_only_draft_and_cancelled_owes_and_paid_nothing(self):
        other = Customer.objects.create(name='فقط پیش‌نویس')
        cancelled = Invoice.objects.create(
            customer=other, status='cancelled', total_amount=Decimal('70000'))
        InvoicePayment.objects.create(invoice=cancelled, amount=Decimal('70000'))
        Invoice.objects.create(
            customer=other, status='draft', total_amount=Decimal('60000'))

        self.assertEqual(other.total_paid, Decimal('0'))
        self.assertEqual(other.total_pending, Decimal('0'))

        response = self.client.get(
            '/api/customers/export_csv/', {'only_debtors': '1'})
        rows = list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))
        self.assertNotIn('فقط پیش‌نویس', [r[0] for r in rows[1:]])

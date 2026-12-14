"""Customer statement CSV: the per-customer ledger (صورتحساب).

The receivables export says what each customer owes in total, but
there was no chronological ledger to hand a customer who asks how
their account got there. These tests lock the statement contract:
issued invoices are debits at their final amount, recorded payments
are credits, the running balance closes on the same outstanding
amount the customers page shows, draft/cancelled invoices never
enter the ledger, and a legacy paid invoice with no (or partial)
recorded payments gets an explicit settlement credit for the
shortfall instead of leaving a phantom balance.
"""

import csv
import io
from datetime import datetime
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from api.models import Customer, Invoice, InvoicePayment


def at(year, month, day):
    return timezone.make_aware(datetime(year, month, day, 12, 0))


class CustomerStatementTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='owner', password='test-pass-123')
        self.client.force_authenticate(self.user)

    def statement(self, customer):
        response = self.client.get(f'/api/customers/{customer.id}/statement_csv/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('text/csv', response['Content-Type'])
        self.assertIn(f'customer-{customer.id}-statement.csv',
                      response['Content-Disposition'])
        # utf-8-sig strips the single BOM Excel needs.
        return list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))

    def test_ledger_order_running_balance_and_totals(self):
        ali = Customer.objects.create(name='علی رضایی', phone='09120000000')
        first = Invoice.objects.create(
            customer=ali, status='pending', total_amount=Decimal('50000'),
            date=at(2026, 12, 1))
        InvoicePayment.objects.create(
            invoice=first, amount=Decimal('20000'), method='card',
            reference='REF-1', paid_at=at(2026, 12, 5), created_by=self.user)
        second = Invoice.objects.create(
            customer=ali, status='pending', total_amount=Decimal('10000'),
            date=at(2026, 12, 10))
        # Another customer's invoice must not leak into this statement.
        other = Customer.objects.create(name='مشتری دیگر')
        Invoice.objects.create(
            customer=other, status='pending', total_amount=Decimal('777000'),
            date=at(2026, 12, 3))

        rows = self.statement(ali)
        self.assertEqual(rows[0], ['تاریخ', 'شرح', 'شماره فاکتور',
                                   'بدهکار (تومان)', 'بستانکار (تومان)',
                                   'مانده (تومان)'])
        data = rows[1:]
        # Jalali dates: 2026-12-01/05/10 -> 1405/09/10, /14, /19.
        self.assertEqual([row[0] for row in data],
                         ['1405/09/10', '1405/09/14', '1405/09/19', ''])
        self.assertEqual([row[2] for row in data],
                         [first.invoice_number, first.invoice_number,
                          second.invoice_number, ''])
        self.assertIn('کارت‌خوان', data[1][1])
        self.assertIn('REF-1', data[1][1])
        # Debit / credit / running balance, then the totals row.
        self.assertEqual([row[3:] for row in data],
                         [['50000', '', '50000'],
                          ['', '20000', '30000'],
                          ['10000', '', '40000'],
                          ['60000', '20000', '40000']])
        self.assertEqual(data[-1][1], 'جمع')

    def test_legacy_paid_settles_and_draft_cancelled_stay_out(self):
        sara = Customer.objects.create(name='سارا محمدی')
        Invoice.objects.create(
            customer=sara, status='paid', total_amount=Decimal('40000'),
            date=at(2026, 11, 20), paid_at=at(2026, 11, 20))
        Invoice.objects.create(
            customer=sara, status='cancelled', total_amount=Decimal('30000'),
            date=at(2026, 11, 21))
        Invoice.objects.create(
            customer=sara, status='draft', total_amount=Decimal('99999'),
            date=at(2026, 11, 22))

        data = self.statement(sara)[1:]
        self.assertEqual(len(data), 3)  # debit, settlement credit, totals
        self.assertEqual(data[0][3:], ['40000', '', '40000'])
        self.assertIn('تسویهٔ فاکتور', data[1][1])
        self.assertEqual(data[1][3:], ['', '40000', '0'])
        self.assertEqual(data[2][3:], ['40000', '40000', '0'])

    def test_partially_recorded_paid_invoice_settles_the_shortfall(self):
        reza = Customer.objects.create(name='رضا کریمی')
        invoice = Invoice.objects.create(
            customer=reza, status='paid', total_amount=Decimal('40000'),
            date=at(2026, 12, 1), paid_at=at(2026, 12, 6))
        InvoicePayment.objects.create(
            invoice=invoice, amount=Decimal('15000'), method='cash',
            paid_at=at(2026, 12, 5), created_by=self.user)

        data = self.statement(reza)[1:]
        self.assertEqual([row[3:] for row in data],
                         [['40000', '', '40000'],
                          ['', '15000', '25000'],
                          ['', '25000', '0'],
                          ['40000', '40000', '0']])

    def test_customer_without_invoices_gets_empty_statement(self):
        fresh = Customer.objects.create(name='مشتری تازه')
        rows = self.statement(fresh)
        self.assertEqual(len(rows), 2)  # header + zero totals
        self.assertEqual(rows[1][1], 'جمع')
        self.assertEqual(rows[1][3:], ['0', '0', '0'])

    def test_statement_requires_authentication_and_known_customer(self):
        ali = Customer.objects.create(name='علی رضایی')
        self.client.force_authenticate(user=None)
        self.assertIn(
            self.client.get(f'/api/customers/{ali.id}/statement_csv/').status_code,
            (401, 403))
        self.client.force_authenticate(self.user)
        self.assertEqual(
            self.client.get('/api/customers/999999/statement_csv/').status_code, 404)

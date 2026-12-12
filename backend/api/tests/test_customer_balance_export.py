"""Customer balance CSV export: the receivables list, biggest debtors first.

The customers page showed what each customer had paid, but the amount
still owed only existed in the API payload (``total_pending``) and
could not be taken out of the app at all. These tests lock the export
contract: balances follow the list serializer's rules (legacy paid
invoices count as settled, cancelled invoices are never debt), rows
are ordered by outstanding balance, and the list search / an
only-debtors flag narrow the file.
"""

import csv
import io
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from rest_framework.test import APITestCase

from api.models import Customer, Invoice, InvoicePayment


class CustomerBalanceExportTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='owner', password='test-pass-123')
        self.client.force_authenticate(self.user)

        # Owes 30000 of a 50000 pending invoice.
        self.ali = Customer.objects.create(name='علی رضایی', phone='09120000000')
        pending = Invoice.objects.create(
            customer=self.ali, status='pending', total_amount=Decimal('50000'))
        InvoicePayment.objects.create(
            invoice=pending, amount=Decimal('20000'), created_by=self.user)

        # Legacy paid invoice with no recorded payment: settled, owes 0.
        # The cancelled invoice must not turn into debt either.
        self.sara = Customer.objects.create(name='سارا محمدی')
        Invoice.objects.create(
            customer=self.sara, status='paid', total_amount=Decimal('40000'))
        Invoice.objects.create(
            customer=self.sara, status='cancelled', total_amount=Decimal('30000'))

        # Owes the full 10000; no payments yet.
        self.reza = Customer.objects.create(name='رضا کریمی')
        Invoice.objects.create(
            customer=self.reza, status='pending', total_amount=Decimal('10000'))

        # No invoices at all.
        self.empty = Customer.objects.create(name='مشتری تازه')

    def export(self, params=None):
        response = self.client.get('/api/customers/export_csv/', params or {})
        self.assertEqual(response.status_code, 200)
        self.assertIn('text/csv', response['Content-Type'])
        # utf-8-sig strips the single BOM Excel needs.
        return list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))

    def test_balances_and_debtor_ordering(self):
        rows = self.export()
        self.assertEqual(rows[0], ['نام', 'تلفن', 'ایمیل', 'کد ملی / شناسه',
                                   'تعداد فاکتور', 'مجموع پرداختی', 'مانده بدهی'])
        data = rows[1:]
        self.assertEqual([row[0] for row in data],
                         ['علی رضایی', 'رضا کریمی', 'سارا محمدی', 'مشتری تازه'])
        self.assertEqual(data[0][1], '09120000000')
        self.assertEqual(data[0][4:], ['1', '20000', '30000'])
        self.assertEqual(data[1][4:], ['1', '0', '10000'])
        # Paid 40000 counts as paid (legacy settlement); cancelled adds
        # neither payment nor debt, but both invoices are counted.
        self.assertEqual(data[2][4:], ['2', '40000', '0'])
        self.assertEqual(data[3][4:], ['0', '0', '0'])

    def test_only_debtors_drops_settled_customers(self):
        rows = self.export({'only_debtors': '1'})
        self.assertEqual([row[0] for row in rows[1:]], ['علی رضایی', 'رضا کریمی'])

    def test_search_filter_matches_the_list_page(self):
        rows = self.export({'search': 'سارا'})
        self.assertEqual([row[0] for row in rows[1:]], ['سارا محمدی'])

    def test_formula_like_names_stay_literal(self):
        Customer.objects.create(name='=SUM(A1:A9)')
        rows = self.export()
        names = [row[0] for row in rows[1:]]
        self.assertIn("'=SUM(A1:A9)", names)

    def test_export_requires_authentication(self):
        self.client.force_authenticate(user=None)
        self.assertIn(
            self.client.get('/api/customers/export_csv/').status_code, (401, 403))

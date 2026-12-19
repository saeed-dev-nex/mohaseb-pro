"""Filtered cheques CSV export: the accountant's/bank's copy of the page.

The cheques page narrows by type, status, and search, but handing that
subset over meant screenshots. The export must describe exactly the
same rows as the list for the same filters, in due-date order with
Jalali dates, and incoming/outgoing money must be totalled separately
(a mixed sum would net what the business is owed against what it
owes). Formula-looking text must stay literal in a spreadsheet, and
malformed filters are a 400, not a 500.
"""

import csv
import io
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from rest_framework.test import APITestCase

from api.models import Cheque, Customer


class ChequeExportTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_superuser(
            username='owner', password='test-pass')
        self.client.force_authenticate(self.user)
        self.customer = Customer.objects.create(name='مشتری نمونه')

        def make(number, amount, due, *, type='incoming', status='pending',
                 bank='بانک نمونه', branch='', customer=None, issue=None,
                 description=''):
            return Cheque.objects.create(
                cheque_number=number, bank_name=bank, branch=branch,
                amount=Decimal(amount), due_date=due, issue_date=issue,
                type=type, status=status, customer=customer,
                description=description)

        # Inserted out of due-date order on purpose.
        make('1003', 300000, date(2027, 1, 20), type='outgoing',
             bank='بانک دوم')
        make('1001', 100000, date(2026, 12, 21), customer=self.customer,
             branch='شعبه مرکزی', issue=date(2026, 12, 1),
             description='بابت فاکتور')
        make('1002', 200000, date(2027, 1, 5), status='passed',
             customer=self.customer)
        make('1004', 50000, date(2026, 11, 22), status='bounced')

    def export_rows(self, params=None):
        response = self.client.get('/api/cheques/export_csv/', params or {})
        self.assertEqual(response.status_code, 200)
        body = response.content.decode('utf-8')
        # BOM for Excel, exactly once at the very start.
        self.assertTrue(body.startswith('\ufeff'))
        self.assertEqual(body.count('\ufeff'), 1)
        return response, list(csv.reader(io.StringIO(body.lstrip('\ufeff'))))

    def test_export_all_rows_due_date_order_split_totals(self):
        response, rows = self.export_rows()
        self.assertIn('text/csv', response['Content-Type'])
        self.assertIn('cheques.csv', response['Content-Disposition'])
        self.assertEqual(rows[0], [
            'شماره چک', 'بانک', 'شعبه', 'مشتری', 'نوع', 'وضعیت',
            'مبلغ (تومان)', 'تاریخ صدور', 'تاریخ سررسید', 'توضیحات',
        ])
        self.assertEqual([row[0] for row in rows[1:-2]],
                         ['1004', '1001', '1002', '1003'])
        # Jalali dates, labels, customer/branch/description carried.
        first_incoming = rows[2]
        self.assertEqual(first_incoming[2], 'شعبه مرکزی')
        self.assertEqual(first_incoming[3], 'مشتری نمونه')
        self.assertEqual(first_incoming[4], 'دریافتی')
        self.assertEqual(first_incoming[5], 'در جریان')
        self.assertEqual(first_incoming[7], '1405/09/10')
        self.assertEqual(first_incoming[8], '1405/09/30')
        self.assertEqual(first_incoming[9], 'بابت فاکتور')
        # No issue date / customer stays blank, never invented.
        self.assertEqual(rows[1][7], '')
        self.assertEqual(rows[4][3], '')
        # Separate totals: incoming 100000+200000+50000, outgoing 300000.
        self.assertEqual(rows[-2][0], 'جمع دریافتی')
        self.assertEqual(rows[-2][6], '350000')
        self.assertEqual(rows[-1][0], 'جمع پرداختی')
        self.assertEqual(rows[-1][6], '300000')

    def test_type_status_search_and_date_filters_compose(self):
        _, rows = self.export_rows({'type': 'incoming', 'status': 'pending'})
        self.assertEqual([row[0] for row in rows[1:-2]], ['1001'])
        self.assertEqual(rows[-2][6], '100000')
        self.assertEqual(rows[-1][6], '0')

        _, rows = self.export_rows({'search': 'بانک دوم'})
        self.assertEqual([row[0] for row in rows[1:-2]], ['1003'])

        _, rows = self.export_rows(
            {'date_from': '2027-01-01', 'date_to': '2027-01-31'})
        self.assertEqual([row[0] for row in rows[1:-2]], ['1002', '1003'])

    def test_formula_looking_text_is_neutralised(self):
        Cheque.objects.create(
            cheque_number='=1+1', bank_name='@بانک', amount=Decimal(1000),
            due_date=date(2027, 2, 1), description='+cmd')
        _, rows = self.export_rows({'search': '=1+1'})
        self.assertEqual(len(rows), 1 + 1 + 2)
        row = rows[1]
        for cell in (row[0], row[1], row[9]):
            self.assertTrue(cell.startswith("'"), cell)

    def test_empty_export_has_header_and_zero_totals(self):
        _, rows = self.export_rows({'search': 'وجود ندارد'})
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[-2][6], '0')
        self.assertEqual(rows[-1][6], '0')

    def test_malformed_filters_are_400_not_500(self):
        for params in ({'status': 'bogus'}, {'type': 'bogus'},
                       {'date_from': 'not-a-date'}, {'date_to': '2027-13-40'}):
            response = self.client.get('/api/cheques/export_csv/', params)
            self.assertEqual(response.status_code, 400, params)
            # The list shares the same filters, so it agrees.
            response = self.client.get('/api/cheques/', params)
            self.assertEqual(response.status_code, 400, params)

    def test_export_requires_authentication(self):
        self.client.force_authenticate(user=None)
        response = self.client.get('/api/cheques/export_csv/')
        self.assertIn(response.status_code, (401, 403))

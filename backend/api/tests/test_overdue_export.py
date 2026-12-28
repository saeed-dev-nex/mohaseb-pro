"""Overdue chase-list CSV: the working copy of the overdue tab.

The aging cards say how much is late, but calling debtors or handing
the list to the accountant meant screenshots. The export must chase
exactly what the aging ``overdue_total`` counts — pending, due before
today, remaining balance above zero — oldest due first, with the
customer's phone and days late, Jalali dates, and a total row equal
to that card. Formula-looking text stays literal, and the file needs
the reports module like the aging endpoint itself.
"""

import csv
import io
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from api.jalali import gregorian_to_jalali
from api.models import Customer, Invoice, InvoicePayment


def jalali(day):
    jy, jm, jd = gregorian_to_jalali(day.year, day.month, day.day)
    return f'{jy:04d}/{jm:02d}/{jd:02d}'


class OverdueExportTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username='chaser', password='x')
        self.client.force_authenticate(self.user)
        self.today = timezone.localdate()
        self.customer = Customer.objects.create(
            name='مشتری بدهکار', phone='09120000000')

    def make(self, amount, *, status='pending', due_offset=-10, paid=0,
             customer=None):
        invoice = Invoice.objects.create(
            total_amount=Decimal(amount),
            status=status,
            customer=customer,
            due_date=(None if due_offset is None
                      else self.today + timedelta(days=due_offset)),
        )
        if paid:
            InvoicePayment.objects.create(
                invoice=invoice, amount=Decimal(paid))
        return invoice

    def export_rows(self):
        response = self.client.get('/api/invoices/overdue_export_csv/')
        self.assertEqual(response.status_code, 200)
        body = response.content.decode('utf-8')
        # BOM for Excel, exactly once at the very start.
        self.assertTrue(body.startswith('\ufeff'))
        self.assertEqual(body.count('\ufeff'), 1)
        return response, list(
            csv.reader(io.StringIO(body.lstrip('\ufeff'))))

    def test_chase_list_oldest_first_with_phone_days_and_total(self):
        newer = self.make(100000, due_offset=-5, customer=self.customer)
        older = self.make(200000, due_offset=-45, paid=50000,
                          customer=self.customer)
        response, rows = self.export_rows()
        self.assertIn('text/csv', response['Content-Type'])
        self.assertIn('overdue_invoices.csv',
                      response['Content-Disposition'])
        self.assertEqual(rows[0], [
            'شماره فاکتور', 'مشتری', 'تلفن مشتری', 'تاریخ صدور',
            'تاریخ سررسید', 'روزهای تأخیر', 'مبلغ نهایی',
            'مبلغ پرداخت‌شده', 'مانده',
        ])
        # Oldest due first, even though it was created second; the
        # half-paid invoice chases only its unpaid half.
        self.assertEqual([row[0] for row in rows[1:-1]],
                         [older.invoice_number, newer.invoice_number])
        self.assertEqual(rows[1][1], 'مشتری بدهکار')
        self.assertEqual(rows[1][2], '09120000000')
        self.assertEqual(rows[1][4], jalali(older.due_date))
        self.assertEqual(rows[1][5], '45')
        self.assertEqual(rows[1][6:], ['200000', '50000', '150000'])
        self.assertEqual(rows[2][5], '5')
        self.assertEqual(rows[2][6:], ['100000', '0', '100000'])
        # Total row equals the aging card's overdue_total.
        self.assertEqual(rows[-1][0], 'جمع مانده معوق')
        self.assertEqual(rows[-1][-1], '250000')
        aging = self.client.get('/api/invoices/aging/').data
        self.assertEqual(aging['overdue_total'],
                         {'count': 2, 'total': 250000})

    def test_only_unsettled_overdue_pending_is_chased(self):
        self.make(10000, due_offset=0)        # due today: not overdue
        self.make(20000, due_offset=5)        # not due yet
        self.make(30000, due_offset=None)     # no due date
        self.make(40000, status='paid', due_offset=-10)
        self.make(50000, status='cancelled', due_offset=-10)
        self.make(60000, status='draft', due_offset=-10)
        # Fully covered by payments but still pending: owes nothing.
        self.make(70000, due_offset=-10, paid=70000)
        chased = self.make(80000, due_offset=-1)
        _response, rows = self.export_rows()
        self.assertEqual([row[0] for row in rows[1:-1]],
                         [chased.invoice_number])
        self.assertEqual(rows[-1][-1], '80000')

    def test_empty_export_is_header_and_zero_total(self):
        _response, rows = self.export_rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1][0], 'جمع مانده معوق')
        self.assertEqual(rows[-1][-1], '0')

    def test_formula_looking_customer_name_stays_literal(self):
        customer = Customer.objects.create(name='=SUM(A1:A9)')
        self.make(10000, due_offset=-3, customer=customer)
        _response, rows = self.export_rows()
        self.assertNotEqual(rows[1][1], '=SUM(A1:A9)')
        self.assertIn('=SUM(A1:A9)', rows[1][1])

    def test_requires_authentication(self):
        self.client.force_authenticate(user=None)
        response = self.client.get('/api/invoices/overdue_export_csv/')
        self.assertIn(response.status_code, (401, 403))

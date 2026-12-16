"""Filtered expenses CSV export: the accountant's copy of the page.

The expenses page narrows by Jalali period, category and search, and
its summary cards total that subset — but handing the subset to an
accountant meant screenshots. The export must describe exactly the
same rows as the list/summary for the same filters (its totals row
equals the summary total), oldest first with Jalali dates, and
formula-looking text must stay literal in a spreadsheet.
"""

import csv
import io
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from rest_framework.test import APITestCase

from api.models import Expense, ExpenseCategory


class ExpenseExportTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_superuser(
            username='owner', password='<redacted>')
        self.client.force_authenticate(self.user)
        self.rent = ExpenseCategory.objects.create(name='اجاره', icon='🏠')
        self.utilities = ExpenseCategory.objects.create(name='قبوض', icon='💡')

        def make(title, amount, day, category=None, description=''):
            return Expense.objects.create(
                title=title, amount=Decimal(amount), date=day,
                category=category, description=description)

        # آذر ۱۴۰۵ window, deliberately inserted out of date order.
        make('برق دفتر', 200000, date(2026, 12, 21), self.utilities,
             description='قبض برق')
        make('اجاره آذر', 1000000, date(2026, 11, 22), self.rent)
        make('خرید ملزومات', 50000, date(2026, 12, 1))
        make('اجاره آبان', 900000, date(2026, 11, 21), self.rent)
        self.window = {'date_from': '2026-11-22', 'date_to': '2026-12-21'}

    def export_rows(self, params):
        response = self.client.get('/api/expenses/export_csv/', params)
        self.assertEqual(response.status_code, 200)
        body = response.content.decode('utf-8')
        # BOM for Excel, exactly once at the very start.
        self.assertTrue(body.startswith('\ufeff'))
        self.assertEqual(body.count('\ufeff'), 1)
        return response, list(csv.reader(io.StringIO(body.lstrip('\ufeff'))))

    def test_export_matches_filtered_subset_oldest_first(self):
        response, rows = self.export_rows(self.window)
        self.assertIn('text/csv', response['Content-Type'])
        self.assertIn('expenses.csv', response['Content-Disposition'])
        self.assertEqual(
            rows[0], ['تاریخ', 'عنوان', 'دسته', 'مبلغ (تومان)', 'توضیحات'])
        self.assertEqual([row[1] for row in rows[1:-1]],
                         ['اجاره آذر', 'خرید ملزومات', 'برق دفتر'])
        # Jalali dates, uncategorised labelled, description carried.
        self.assertEqual(rows[1][0], '1405/09/01')
        self.assertEqual(rows[2][0], '1405/09/10')
        self.assertEqual(rows[2][2], 'بدون دسته')
        self.assertEqual(rows[3][4], 'قبض برق')
        # The totals row equals the summary card for the same filters.
        summary = self.client.get('/api/expenses/summary/', self.window)
        self.assertEqual(rows[-1], ['', 'جمع', '', str(summary.data['total']), ''])
        self.assertEqual(summary.data['total'], 1250000)

    def test_category_and_search_filters_compose(self):
        _, rows = self.export_rows({'category': 'none'})
        self.assertEqual([row[1] for row in rows[1:-1]], ['خرید ملزومات'])
        self.assertEqual(rows[-1][3], '50000')

        _, rows = self.export_rows(
            {**self.window, 'category': self.rent.id, 'search': 'آذر'})
        self.assertEqual([row[1] for row in rows[1:-1]], ['اجاره آذر'])
        self.assertEqual(rows[-1][3], '1000000')

    def test_formula_looking_text_stays_literal(self):
        Expense.objects.create(
            title='=2+5', amount=Decimal(1000), date=date(2026, 12, 2),
            description='@SUM(A1:A9)')
        _, rows = self.export_rows({'search': '2+5'})
        self.assertEqual(rows[1][1], "'=2+5")
        self.assertEqual(rows[1][4], "'@SUM(A1:A9)")

    def test_empty_export_is_header_and_zero_total(self):
        _, rows = self.export_rows({'search': 'چیزی-که-نیست'})
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1], ['', 'جمع', '', '0', ''])

    def test_malformed_filters_are_client_errors(self):
        for params in (
            {'category': 'abc'},
            {'date_from': 'not-a-date'},
            {'date_to': '2026-13-40'},
        ):
            self.assertEqual(
                self.client.get(
                    '/api/expenses/export_csv/', params).status_code,
                400, params)

    def test_export_requires_authentication(self):
        self.client.force_authenticate(user=None)
        self.assertIn(
            self.client.get('/api/expenses/export_csv/').status_code,
            (401, 403))

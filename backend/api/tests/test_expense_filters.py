"""Expense list filters and summary: one subset, described twice.

The expenses page used to load every expense ever recorded, so «how
much did we spend this month?» had no quick answer even though the
API accepted a date range. The page now narrows by Jalali period,
category and search — and the summary cards must total exactly the
rows on screen, never the all-time figure. These tests lock that
contract, including the uncategorised bucket and malformed filters
answering 400 instead of 500.
"""

from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from rest_framework.test import APITestCase

from api.models import Expense, ExpenseCategory


class ExpenseFilterTests(APITestCase):
    def setUp(self):
        cache.clear()
        # Superuser: the summary also requires the reports module.
        self.user = User.objects.create_superuser(
            username='owner', password='test-pass-123')
        self.client.force_authenticate(self.user)
        self.rent = ExpenseCategory.objects.create(name='اجاره', icon='🏠')
        self.utilities = ExpenseCategory.objects.create(name='قبوض', icon='💡')

        def make(title, amount, day, category=None, description=''):
            return Expense.objects.create(
                title=title, amount=Decimal(amount), date=day,
                category=category, description=description)

        # A Jalali-month-shaped window: 2026-11-22 .. 2026-12-21 is
        # آذر ۱۴۰۵; the rows just outside it must stay outside.
        make('اجاره آذر', 1000000, date(2026, 11, 22), self.rent)
        make('برق دفتر', 200000, date(2026, 12, 21), self.utilities,
             description='قبض برق')
        make('خرید ملزومات', 50000, date(2026, 12, 1))
        make('اجاره آبان', 900000, date(2026, 11, 21), self.rent)
        make('اجاره دی', 1100000, date(2026, 12, 22), self.rent)
        self.window = {'date_from': '2026-11-22', 'date_to': '2026-12-21'}

    def titles(self, params):
        response = self.client.get('/api/expenses/', params)
        self.assertEqual(response.status_code, 200)
        return [row['title'] for row in response.data]

    def summary(self, params):
        response = self.client.get('/api/expenses/summary/', params)
        self.assertEqual(response.status_code, 200)
        return response.data

    def test_date_range_bounds_are_inclusive(self):
        self.assertEqual(
            sorted(self.titles(self.window)),
            sorted(['اجاره آذر', 'برق دفتر', 'خرید ملزومات']),
        )

    def test_summary_totals_the_filtered_rows_not_all_time(self):
        data = self.summary(self.window)
        self.assertEqual(data['total'], 1250000)
        self.assertEqual(data['count'], 3)
        by_name = {row['category__name']: row for row in data['by_category']}
        self.assertEqual(by_name['اجاره']['total'], 1000000)
        self.assertEqual(by_name['قبوض']['count'], 1)
        self.assertEqual(by_name[None]['total'], 50000)

    def test_category_and_uncategorised_filters(self):
        self.assertEqual(
            sorted(self.titles({'category': self.rent.id})),
            sorted(['اجاره آذر', 'اجاره آبان', 'اجاره دی']),
        )
        self.assertEqual(self.titles({'category': 'none'}), ['خرید ملزومات'])
        data = self.summary({'category': 'none'})
        self.assertEqual((data['total'], data['count']), (50000, 1))

    def test_search_matches_title_description_and_category(self):
        self.assertEqual(self.titles({'search': 'برق'}), ['برق دفتر'])
        self.assertEqual(
            sorted(self.titles({'search': 'اجاره'})),
            sorted(['اجاره آذر', 'اجاره آبان', 'اجاره دی']),
        )
        data = self.summary({'search': 'قبوض'})
        self.assertEqual((data['total'], data['count']), (200000, 1))

    def test_filters_compose(self):
        params = {**self.window, 'category': self.rent.id, 'search': 'آذر'}
        self.assertEqual(self.titles(params), ['اجاره آذر'])
        data = self.summary(params)
        self.assertEqual((data['total'], data['count']), (1000000, 1))

    def test_malformed_filters_are_client_errors(self):
        for params in (
            {'category': 'abc'},
            {'date_from': 'not-a-date'},
            {'date_to': '2026-13-40'},
        ):
            self.assertEqual(
                self.client.get('/api/expenses/', params).status_code,
                400, params)
            self.assertEqual(
                self.client.get('/api/expenses/summary/', params).status_code,
                400, params)

    def test_summary_requires_authentication(self):
        self.client.force_authenticate(user=None)
        self.assertIn(
            self.client.get('/api/expenses/summary/').status_code, (401, 403))
        self.assertIn(
            self.client.get('/api/expenses/').status_code, (401, 403))

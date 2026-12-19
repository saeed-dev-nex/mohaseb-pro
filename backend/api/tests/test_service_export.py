"""Services search/status filters and the price-list CSV export.

The services page shows tariffs as cards, but handing the price list
to a customer or the accountant meant screenshots or retyping. The
export must describe exactly the same rows as the list for the same
search/active filters, in title order; a service without an extra
item must not show a stale extra price as a charge. Formula-looking
text must stay literal in a spreadsheet, and a malformed ``active``
filter is a 400, not silently ignored.
"""

import csv
import io
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from rest_framework.test import APITestCase

from api.models import Service


class ServiceExportTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_superuser(
            username='owner', password='test-pass')
        self.client.force_authenticate(self.user)

        # Inserted out of title order on purpose.
        Service.objects.create(
            title='خلافی خودرو', description='استعلام و پرداخت',
            has_extra=True, extra_label='هزینه استعلام',
            default_main_price=Decimal(50000),
            default_extra_price=Decimal(20000),
            default_commission=Decimal(30000),
            commission_label='کارمزد دفتر', is_active=True)
        Service.objects.create(
            title='ثبت‌نام آزمون', description='',
            has_extra=False,
            # Stale stored extra price: must never read as a charge.
            default_main_price=Decimal(100000),
            default_extra_price=Decimal(99999),
            default_commission=Decimal(0), is_active=True)
        Service.objects.create(
            title='خدمت قدیمی', description='دیگر ارائه نمی‌شود',
            default_main_price=Decimal(10000), is_active=False)

    def export_rows(self, params=None):
        response = self.client.get('/api/services/export_csv/', params or {})
        self.assertEqual(response.status_code, 200)
        body = response.content.decode('utf-8')
        # BOM for Excel, exactly once at the very start.
        self.assertTrue(body.startswith('\ufeff'))
        self.assertEqual(body.count('\ufeff'), 1)
        return response, list(csv.reader(io.StringIO(body.lstrip('\ufeff'))))

    def test_export_all_rows_title_order(self):
        response, rows = self.export_rows()
        self.assertIn('text/csv', response['Content-Type'])
        self.assertIn('services.csv', response['Content-Disposition'])
        self.assertEqual(rows[0], [
            'عنوان خدمت', 'توضیحات', 'مبلغ پرداختی پیش‌فرض (تومان)',
            'برچسب خدمت اضافه', 'مبلغ اضافه پیش‌فرض (تومان)',
            'برچسب کارمزد', 'کارمزد پیش‌فرض (تومان)', 'وضعیت',
        ])
        self.assertEqual([row[0] for row in rows[1:]],
                         ['ثبت‌نام آزمون', 'خدمت قدیمی', 'خلافی خودرو'])
        # No extra item: label and price stay blank despite the stale
        # stored value; commission label falls back to the default.
        no_extra = rows[1]
        self.assertEqual(no_extra[2], '100000')
        self.assertEqual(no_extra[3], '')
        self.assertEqual(no_extra[4], '')
        self.assertEqual(no_extra[5], 'کارمزد')
        self.assertEqual(no_extra[7], 'فعال')
        # With an extra item both label and price are carried.
        with_extra = rows[3]
        self.assertEqual(with_extra[3], 'هزینه استعلام')
        self.assertEqual(with_extra[4], '20000')
        self.assertEqual(with_extra[5], 'کارمزد دفتر')
        self.assertEqual(with_extra[6], '30000')
        self.assertEqual(rows[2][7], 'غیرفعال')

    def test_active_filter_matches_list(self):
        for value in ('true', '1'):
            _, rows = self.export_rows({'active': value})
            self.assertEqual([row[0] for row in rows[1:]],
                             ['ثبت‌نام آزمون', 'خلافی خودرو'])
        _, rows = self.export_rows({'active': 'false'})
        self.assertEqual([row[0] for row in rows[1:]], ['خدمت قدیمی'])
        # The list honours the same filters.
        response = self.client.get('/api/services/', {'active': 'false'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row['title'] for row in response.data],
                         ['خدمت قدیمی'])

    def test_search_matches_title_and_description(self):
        _, rows = self.export_rows({'search': 'خلافی'})
        self.assertEqual([row[0] for row in rows[1:]], ['خلافی خودرو'])
        _, rows = self.export_rows({'search': 'دیگر ارائه'})
        self.assertEqual([row[0] for row in rows[1:]], ['خدمت قدیمی'])
        # Search combined with the status filter.
        _, rows = self.export_rows({'search': 'خدمت', 'active': 'true'})
        self.assertEqual(rows[1:], [])
        response = self.client.get('/api/services/', {'search': 'خلافی'})
        self.assertEqual([row['title'] for row in response.data],
                         ['خلافی خودرو'])

    def test_formula_cells_are_neutralised(self):
        Service.objects.create(
            title='=2+5', description='@SUM(A1:A9)',
            default_main_price=Decimal(1000))
        _, rows = self.export_rows({'search': '=2+5'})
        self.assertEqual(rows[1][0], "'=2+5")
        self.assertEqual(rows[1][1], "'@SUM(A1:A9)")

    def test_empty_export_is_header_only(self):
        _, rows = self.export_rows({'search': 'ناموجود'})
        self.assertEqual(len(rows), 1)

    def test_malformed_active_is_400_on_list_and_export(self):
        for url in ('/api/services/', '/api/services/export_csv/'):
            response = self.client.get(url, {'active': 'maybe'})
            self.assertEqual(response.status_code, 400, url)

    def test_export_requires_authentication(self):
        self.client.force_authenticate(None)
        response = self.client.get('/api/services/export_csv/')
        self.assertIn(response.status_code, (401, 403))

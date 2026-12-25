"""Staff commission CSV export.

The staff page shows each technician's calculated commission for the
selected Jalali month, but settling up meant screenshots or retyping
one card at a time. The export is that same view as one sheet: same
issued-invoice scope and commission rule as the per-staff performance
endpoint, same optional inclusive date bounds, inactive staff included
(commission may still be owed), and a totals row equal to the rows.
"""

import csv
import io
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from api.models import Invoice, InvoiceItem, Staff


class StaffCommissionExportTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_superuser(
            username='owner', password='x')
        self.client.force_authenticate(self.user)
        self.staff = Staff.objects.create(
            name='تکنسین الف', specialty='مکانیک', phone='09120000000',
            commission_rate=Decimal('10'))
        self.other = Staff.objects.create(
            name='تکنسین ب', commission_rate=Decimal('20'),
            is_active=False)

    def _item(self, status, main_price, *, staff=None, quantity=1,
              extra_price=0, days_ago=0, office_card_fee=False):
        date = timezone.make_aware(datetime.combine(
            timezone.localdate() - timedelta(days=days_ago), time(12, 0)))
        invoice = Invoice.objects.create(status=status, date=date)
        return InvoiceItem.objects.create(
            invoice=invoice, staff=staff or self.staff,
            quantity=quantity, main_price=Decimal(main_price),
            extra_price=Decimal(extra_price),
            is_office_card_fee=office_card_fee)

    def _rows(self, params=''):
        response = self.client.get(
            f'/api/staff/performance_export_csv/{params}')
        self.assertEqual(response.status_code, 200, response.content)
        text = response.content.decode('utf-8')
        self.assertTrue(text.startswith('\ufeff'))
        self.assertEqual(text.count('\ufeff'), 1)
        return list(csv.reader(io.StringIO(text.lstrip('\ufeff'))))

    def test_rows_follow_issued_scope_and_totals_row_sums(self):
        self._item('paid', 100000, quantity=2, extra_price=5000)
        self._item('pending', 50000)
        # Never sold / pass-through: must not reach the pay sheet.
        self._item('draft', 900000)
        self._item('cancelled', 800000)
        self._item('paid', 700000, office_card_fee=True)
        self._item('paid', 600000, staff=self.other)

        rows = self._rows()
        self.assertEqual(rows[0][0], 'نام')
        by_name = {row[0]: row for row in rows[1:-1]}
        # (100000 + 5000) * 2 + 50000 = 260000; 10% commission.
        self.assertEqual(by_name['تکنسین الف'][3:], [
            'فعال', '2', '260000', '10.0', '26000'])
        # Inactive staff are included: commission may still be owed.
        self.assertEqual(by_name['تکنسین ب'][3:], [
            'غیرفعال', '1', '600000', '20.0', '120000'])
        self.assertEqual(rows[-1], [
            'جمع', '', '', '', '3', '860000', '', '146000'])

    def test_date_range_bounds_inclusively(self):
        self._item('paid', 100000, days_ago=40)
        self._item('paid', 50000, days_ago=0)
        today = timezone.localdate()
        rows = self._rows(
            f'?date_from={today.isoformat()}&date_to={today.isoformat()}')
        by_name = {row[0]: row for row in rows[1:-1]}
        self.assertEqual(by_name['تکنسین الف'][4:6], ['1', '50000'])
        # A technician with no work in the period still gets a zero row.
        self.assertEqual(by_name['تکنسین ب'][4:6], ['0', '0'])

    def test_formula_like_name_is_neutralised(self):
        Staff.objects.create(name='=SUM(A1:A2)', commission_rate=0)
        rows = self._rows()
        names = [row[0] for row in rows[1:-1]]
        self.assertIn("'=SUM(A1:A2)", names)

    def test_malformed_date_is_400_not_500(self):
        response = self.client.get(
            '/api/staff/performance_export_csv/?date_from=not-a-date')
        self.assertEqual(response.status_code, 400)

    def test_requires_authentication(self):
        self.client.force_authenticate(None)
        response = self.client.get('/api/staff/performance_export_csv/')
        self.assertIn(response.status_code, (401, 403))

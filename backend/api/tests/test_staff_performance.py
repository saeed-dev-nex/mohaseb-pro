"""Staff performance / commission scope.

The staff page shows each technician's calculated commission, which the
owner pays from. Draft and cancelled invoices were never sold, so their
items must not inflate revenue or commission; the office-card-fee row is
pass-through money, not service revenue. The optional date range bounds
the invoice date inclusively (the page's Jalali month selector), and a
malformed date is a 400, not a 500.
"""

from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from api.models import Invoice, InvoiceItem, Staff


class StaffPerformanceTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_superuser(
            username='owner', password='test-pass-123')
        self.client.force_authenticate(self.user)
        self.staff = Staff.objects.create(
            name='تکنسین', commission_rate=Decimal('10'))
        self.other = Staff.objects.create(
            name='دیگری', commission_rate=Decimal('10'))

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

    def _performance(self, params=''):
        response = self.client.get(
            f'/api/staff/{self.staff.pk}/performance/{params}')
        self.assertEqual(response.status_code, 200, response.content)
        return response.data

    def test_only_issued_invoices_earn_commission(self):
        self._item('paid', 100000, quantity=2, extra_price=5000)
        self._item('pending', 50000)
        # Never sold: must not inflate revenue or commission.
        self._item('draft', 900000)
        self._item('cancelled', 800000)
        # Pass-through office-card money is not service revenue.
        self._item('paid', 700000, office_card_fee=True)
        # Another technician's work is not this one's.
        self._item('paid', 600000, staff=self.other)

        data = self._performance()
        self.assertEqual(data['total_items'], 2)
        self.assertEqual(data['total_revenue'], 260000)
        self.assertEqual(data['commission_earned'], 26000)

    def test_date_range_bounds_invoice_date_inclusively(self):
        today = timezone.localdate()
        self._item('paid', 10000, days_ago=0)
        self._item('paid', 20000, days_ago=10)
        self._item('paid', 40000, days_ago=40)

        start = (today - timedelta(days=10)).isoformat()
        end = today.isoformat()
        data = self._performance(f'?date_from={start}&date_to={end}')
        self.assertEqual(data['total_items'], 2)
        self.assertEqual(data['total_revenue'], 30000)

        # A single bound works on its own.
        data = self._performance(f'?date_to={start}')
        self.assertEqual(data['total_revenue'], 60000)

    def test_malformed_date_is_400_not_500(self):
        for params in ('?date_from=garbage', '?date_to=2026-13-40'):
            response = self.client.get(
                f'/api/staff/{self.staff.pk}/performance/{params}')
            self.assertEqual(response.status_code, 400, response.content)

    def test_no_issued_work_is_zero_not_error(self):
        self._item('cancelled', 100000)
        data = self._performance()
        self.assertEqual(data['total_items'], 0)
        self.assertEqual(data['total_revenue'], 0)
        self.assertEqual(data['commission_earned'], 0)

    def test_authentication_required(self):
        self.client.force_authenticate(None)
        response = self.client.get(
            f'/api/staff/{self.staff.pk}/performance/')
        self.assertIn(response.status_code, (401, 403))

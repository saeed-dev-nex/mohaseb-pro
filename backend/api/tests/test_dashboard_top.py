"""Dashboard "top services" / "best customers" scope.

The donut counted every invoice item ever created — drafts and cancelled
invoices that were never sold, plus the office-card-fee pass-through row —
and priced it as main_price alone, so it disagreed with the reports page
((main + extra) * quantity). "Best customers" summed the pre-adjustment
total_amount and could crown a customer from a cancelled invoice whose
commission flag was set. Both now follow the issued-invoice rule the
staff-commission fix established, and customers are ranked by the real
final amount.
"""

from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from rest_framework.test import APITestCase

from api.models import Customer, Invoice, InvoiceItem, Service


class DashboardTopTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_superuser(
            username='owner', password='owner-pass-123')
        self.client.force_authenticate(self.user)
        self.customer = Customer.objects.create(name='مشتری اول')
        self.other = Customer.objects.create(name='مشتری دوم')

    def _invoice(self, status, *, customer=None, **fields):
        return Invoice.objects.create(
            status=status, customer=customer or self.customer, **fields)

    def _item(self, invoice, title, main_price, **fields):
        return InvoiceItem.objects.create(
            invoice=invoice, service_title_snapshot=title,
            main_price=Decimal(main_price), **fields)

    def _stats(self):
        response = self.client.get('/api/dashboard/stats/')
        self.assertEqual(response.status_code, 200, response.content)
        return response.data

    def test_top_services_only_issued_invoices_and_reports_amount_rule(self):
        paid = self._invoice('paid')
        self._item(paid, 'تعویض روغن', 100000, quantity=2,
                   extra_price=Decimal(5000))
        pending = self._invoice('pending')
        self._item(pending, 'تعویض روغن', 100000, extra_price=Decimal(5000))
        # Never sold: must not appear, however large.
        self._item(self._invoice('draft'), 'خدمت پیش‌نویس', 900000, quantity=9)
        self._item(self._invoice('cancelled'), 'خدمت لغوشده', 800000, quantity=8)
        # Pass-through office-card money is not a service.
        self._item(paid, 'واریزی کارت دفتر', 700000, is_office_card_fee=True)

        rows = self._stats()['top_services']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['service_title_snapshot'], 'تعویض روغن')
        self.assertEqual(rows[0]['count'], 3)  # units, not rows
        # (100000 + 5000) * 2 + (100000 + 5000) * 1, as on Reports.
        self.assertEqual(rows[0]['total'], 315000)

    def test_top_services_title_falls_back_to_service_then_other(self):
        service = Service.objects.create(title='کارواش')
        paid = self._invoice('paid')
        InvoiceItem.objects.create(
            invoice=paid, service=service, service_title_snapshot='',
            main_price=Decimal(50000))
        # save() backfills the snapshot from the service; clear it the way
        # a legacy row could look, without triggering save().
        InvoiceItem.objects.filter(invoice=paid).update(
            service_title_snapshot='')
        InvoiceItem.objects.create(
            invoice=paid, service_title_snapshot='',
            main_price=Decimal(10000))

        titles = {row['service_title_snapshot']
                  for row in self._stats()['top_services']}
        self.assertEqual(titles, {'کارواش', 'سایر'})

    def test_best_customers_rank_by_final_amount(self):
        # total 100000, tax 10%, discount 5000, commission 2000,
        # rounding -1000 -> final 106000.
        self._invoice('paid', total_amount=Decimal(100000), tax=Decimal('10'),
                      discount=Decimal(5000),
                      commission_total=Decimal(2000),
                      rounding_amount=Decimal(-1000))
        self._invoice('paid', customer=self.other,
                      total_amount=Decimal(90000))

        rows = self._stats()['top_customers']
        self.assertEqual(rows[0]['customer__name'], 'مشتری اول')
        self.assertEqual(rows[0]['total'], 106000)
        self.assertEqual(rows[0]['count'], 1)
        self.assertEqual(rows[1]['total'], 90000)

    def test_best_customers_exclude_draft_and_cancelled(self):
        # A set commission flag on a never-sold invoice must not crown
        # its customer; a pending invoice with commission collected is
        # the established revenue scope and still counts.
        self._invoice('cancelled', customer=self.other,
                      total_amount=Decimal(900000), commission_paid=True)
        self._invoice('draft', customer=self.other,
                      total_amount=Decimal(800000), commission_paid=True)
        self._invoice('pending', total_amount=Decimal(50000),
                      commission_paid=True)
        # Anonymous paid invoices have no customer to rank.
        Invoice.objects.create(status='paid', customer=None,
                               total_amount=Decimal(700000))

        rows = self._stats()['top_customers']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['customer__name'], 'مشتری اول')
        self.assertEqual(rows[0]['total'], 50000)

    def test_empty_dashboard_has_empty_top_lists(self):
        data = self._stats()
        self.assertEqual(data['top_services'], [])
        self.assertEqual(data['top_customers'], [])

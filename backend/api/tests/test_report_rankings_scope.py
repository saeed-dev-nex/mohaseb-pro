"""Reports-page sales rankings follow the issued-invoice rule.

The dashboard's top services / best customers were fixed on 2026-12-21,
but the reports page kept its own aggregates: "خدمات پرفروش" counted
draft and cancelled invoice items plus the office-card-fee pass-through
row («واریزی»), "مشتری‌های برتر" could crown a customer from a cancelled
invoice, and "ارزش فاکتورها" included drafts. Received money, the
by-status breakdown and the invoice list stay all-status on purpose.
"""

from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from rest_framework.test import APITestCase

from api.models import Customer, Invoice, InvoiceItem


class ReportRankingsScopeTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_superuser(
            username='owner', password='test-pass-123')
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

    def _report(self):
        response = self.client.get('/api/invoices/report/')
        self.assertEqual(response.status_code, 200, response.content)
        return response.data

    def test_top_services_only_issued_and_never_office_card_fee(self):
        paid = self._invoice('paid')
        self._item(paid, 'تعویض روغن', 100000, quantity=2,
                   extra_price=Decimal(5000))
        self._item(self._invoice('pending'), 'تعویض روغن', 100000,
                   extra_price=Decimal(5000))
        # Never sold, however large: must not rank as best-selling.
        self._item(self._invoice('draft'), 'خدمت پیش‌نویس', 900000, quantity=9)
        self._item(self._invoice('cancelled'), 'خدمت لغوشده', 800000, quantity=8)
        # Pass-through office-card money is not a service.
        self._item(paid, 'واریزی', 700000, is_office_card_fee=True)

        services = {row['name']: row['amount']
                    for row in self._report()['top_services']}
        self.assertEqual(services, {'تعویض روغن': 315000})

    def test_top_customers_and_invoice_value_only_issued(self):
        self._invoice('paid', total_amount=Decimal(100000))
        self._invoice('pending', total_amount=Decimal(50000))
        # A cancelled or draft invoice never makes a "top customer" and
        # is not part of the issued invoice value.
        self._invoice('cancelled', customer=self.other,
                      total_amount=Decimal(900000))
        self._invoice('draft', customer=self.other,
                      total_amount=Decimal(800000))

        data = self._report()
        self.assertEqual(data['top_customers'], [
            {'name': 'مشتری اول', 'count': 2, 'amount': 150000},
        ])
        self.assertEqual(data['invoice_amount'], 150000)
        # The explicit breakdown and list still describe every invoice.
        self.assertEqual(data['total_count'], 4)
        self.assertEqual(data['by_status']['cancelled']['count'], 1)
        self.assertEqual(data['by_status']['draft']['count'], 1)

    def test_no_issued_invoices_means_empty_rankings(self):
        draft = self._invoice('draft', total_amount=Decimal(900000))
        self._item(draft, 'خدمت پیش‌نویس', 900000)

        data = self._report()
        self.assertEqual(data['top_services'], [])
        self.assertEqual(data['top_customers'], [])
        self.assertEqual(data['invoice_amount'], 0)

"""Office-card fee boundaries; synthetic data in Django's isolated test DB.

The 1% office-card fee is generated money: it is added to the invoice
total, it changes the final amount, and it is re-derived on every save.
The pure function has strict boundaries (total must EXCEED the threshold,
the threshold must be positive) and the serializer must never let the
generated fee row feed back into its own base, or the fee would compound
on every edit. None of these boundaries had a direct test.
"""

from decimal import Decimal

from django.contrib.auth.models import User
from rest_framework.test import APITestCase

from api.models import Invoice, InvoiceSettings
from api.services.money import office_card_fee, payment_totals


class OfficeCardFeeFunctionTests(APITestCase):
    def test_total_must_exceed_threshold(self):
        # Boundary: total == threshold charges nothing; one Toman above does.
        self.assertEqual(office_card_fee(100, 'office', 100), Decimal(0))
        self.assertEqual(office_card_fee(101, 'office', 100), Decimal(1))
        self.assertEqual(office_card_fee(199, 'office', 100), Decimal(1))
        self.assertEqual(office_card_fee(200, 'office', 100), Decimal(2))

    def test_threshold_must_be_positive(self):
        self.assertEqual(office_card_fee(10000, 'office', 0), Decimal(0))
        self.assertEqual(office_card_fee(10000, 'office', None), Decimal(0))
        self.assertEqual(office_card_fee(10000, 'office', -5), Decimal(0))

    def test_only_office_source_is_charged(self):
        self.assertEqual(office_card_fee(10000, 'customer', 100), Decimal(0))
        self.assertEqual(office_card_fee(10000, 'office', 100), Decimal(100))

    def test_fee_is_one_percent_floored(self):
        self.assertEqual(office_card_fee(9999, 'office', 100), Decimal(99))
        self.assertEqual(office_card_fee(10050, 'office', 100), Decimal(100))


class OfficeCardFeeApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='fee-manager', password='fixture', is_staff=True)
        self.client.force_authenticate(self.user)

    def create_invoice(self, items_total, source='office', **overrides):
        payload = {'items': [{'service_title_snapshot': 'خدمت تست', 'quantity': 1,
                              'main_price': str(items_total)}],
                   'card_payment_source': source}
        payload.update(overrides)
        response = self.client.post('/api/invoices/', payload, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return Invoice.objects.get(pk=response.data['id'])

    def fee_row(self, invoice):
        return invoice.items.filter(is_office_card_fee=True).first()

    def test_fee_row_added_above_threshold(self):
        InvoiceSettings.objects.create(office_card_fee_threshold=100)
        invoice = self.create_invoice(2000)
        fee = self.fee_row(invoice)
        self.assertIsNotNone(fee)
        self.assertEqual(fee.main_price, 20)
        self.assertEqual(fee.service_title_snapshot, 'واریزی')
        self.assertEqual(invoice.total_amount, Decimal('2020'))
        self.assertEqual(invoice.final_amount, Decimal('2020'))

    def test_no_fee_when_total_equals_threshold(self):
        InvoiceSettings.objects.create(office_card_fee_threshold=100)
        invoice = self.create_invoice(100)
        self.assertIsNone(self.fee_row(invoice))
        self.assertEqual(invoice.total_amount, Decimal('100'))

    def test_no_fee_without_settings_row(self):
        # No InvoiceSettings row at all: the threshold defaults to zero,
        # which must disable the fee rather than charge on every invoice.
        invoice = self.create_invoice(10000)
        self.assertIsNone(self.fee_row(invoice))
        self.assertEqual(invoice.total_amount, Decimal('10000'))

    def test_no_fee_for_customer_card(self):
        InvoiceSettings.objects.create(office_card_fee_threshold=100)
        invoice = self.create_invoice(10000, source='customer')
        self.assertIsNone(self.fee_row(invoice))
        self.assertEqual(invoice.total_amount, Decimal('10000'))

    def test_switching_source_to_customer_removes_fee_row(self):
        InvoiceSettings.objects.create(office_card_fee_threshold=100)
        invoice = self.create_invoice(2000)
        self.assertIsNotNone(self.fee_row(invoice))
        response = self.client.patch(f'/api/invoices/{invoice.pk}/',
                                     {'card_payment_source': 'customer'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        invoice.refresh_from_db()
        self.assertIsNone(self.fee_row(invoice))
        self.assertEqual(invoice.total_amount, Decimal('2000'))
        self.assertEqual(invoice.final_amount, Decimal('2000'))

    def test_editing_items_recomputes_fee_from_items_only(self):
        # Regression: the old fee row must not feed the new fee's base.
        # Items 9999 -> fee 99; if the old 20-Toman fee leaked into the
        # base (10019), the fee would wrongly become 100.
        InvoiceSettings.objects.create(office_card_fee_threshold=100)
        invoice = self.create_invoice(2000)
        self.assertEqual(self.fee_row(invoice).main_price, 20)
        response = self.client.patch(
            f'/api/invoices/{invoice.pk}/',
            {'items': [{'service_title_snapshot': 'خدمت تست', 'quantity': 1, 'main_price': '9999'}]},
            format='json')
        self.assertEqual(response.status_code, 200, response.data)
        invoice.refresh_from_db()
        fee = self.fee_row(invoice)
        self.assertIsNotNone(fee)
        self.assertEqual(fee.main_price, 99)
        self.assertEqual(invoice.total_amount, Decimal('10098'))
        self.assertEqual(invoice.items.filter(is_office_card_fee=True).count(), 1)


class PaymentTotalsBranchTests(APITestCase):
    def test_paid_invoice_counts_at_least_its_final(self):
        # Legacy settlement: a paid invoice with under-recorded payments
        # still counts at its full final amount.
        self.assertEqual(payment_totals(100, 'paid', 20), (Decimal(100), Decimal(0)))
        self.assertEqual(payment_totals(100, 'paid', 120), (Decimal(120), Decimal(0)))

    def test_pending_invoice_never_goes_negative(self):
        self.assertEqual(payment_totals(100, 'pending', 20), (Decimal(20), Decimal(80)))
        # Over-recorded payments on a still-pending invoice: the remainder
        # floors at zero instead of going negative.
        self.assertEqual(payment_totals(100, 'pending', 120), (Decimal(120), Decimal(0)))

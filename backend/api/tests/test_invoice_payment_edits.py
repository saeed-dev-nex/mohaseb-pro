"""Payment edit/delete coverage: editing or removing a payment re-derives
the invoice settlement state, so a wrong total here silently misstates
whether an invoice is paid. Synthetic data in Django's isolated test DB."""

from django.contrib.auth.models import User
from rest_framework.test import APITestCase

from api.models import Customer, Invoice, InvoicePayment


class InvoicePaymentEditTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            username='payment-manager', password='<redacted>', is_staff=True)
        self.operator = User.objects.create_user(
            username='payment-operator', password='<redacted>')
        self.customer = Customer.objects.create(name='مشتری تست پرداخت')
        self.client.force_authenticate(self.manager)

    def make_invoice(self, total=50000, status='pending', paid_by=None):
        return Invoice.objects.create(
            customer=self.customer, total_amount=total,
            status=status, paid_by=paid_by)

    def add_payment(self, invoice, amount, method='cash'):
        return InvoicePayment.objects.create(
            invoice=invoice, amount=amount, method=method,
            created_by=self.manager)

    def payment_url(self, invoice, payment):
        return f'/api/invoices/{invoice.id}/payments/{payment.id}/'

    def test_patch_reducing_payment_reopens_paid_invoice(self):
        invoice = self.make_invoice(status='paid', paid_by=self.manager)
        payment = self.add_payment(invoice, 50000)
        response = self.client.patch(
            self.payment_url(invoice, payment), {'amount': 30000}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        payment.refresh_from_db()
        self.assertEqual(int(payment.amount), 30000)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'pending')
        self.assertIsNone(invoice.paid_by)

    def test_patch_raising_payment_to_full_settles_invoice(self):
        invoice = self.make_invoice()
        payment = self.add_payment(invoice, 20000)
        response = self.client.patch(
            self.payment_url(invoice, payment), {'amount': 50000}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'paid')
        self.assertEqual(invoice.paid_by, self.manager)

    def test_patch_beyond_remaining_is_rejected(self):
        invoice = self.make_invoice()
        payment = self.add_payment(invoice, 20000)
        response = self.client.patch(
            self.payment_url(invoice, payment), {'amount': 60000}, format='json')
        self.assertEqual(response.status_code, 400, response.content)
        payment.refresh_from_db()
        self.assertEqual(int(payment.amount), 20000)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'pending')

    def test_patch_zero_amount_is_rejected(self):
        invoice = self.make_invoice()
        payment = self.add_payment(invoice, 20000)
        response = self.client.patch(
            self.payment_url(invoice, payment), {'amount': 0}, format='json')
        self.assertEqual(response.status_code, 400, response.content)
        payment.refresh_from_db()
        self.assertEqual(int(payment.amount), 20000)

    def test_delete_only_payment_reopens_paid_invoice(self):
        invoice = self.make_invoice(status='paid', paid_by=self.manager)
        payment = self.add_payment(invoice, 50000)
        response = self.client.delete(self.payment_url(invoice, payment))
        self.assertEqual(response.status_code, 204, response.content)
        self.assertEqual(invoice.payments.count(), 0)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'pending')
        self.assertIsNone(invoice.paid_by)

    def test_delete_one_of_two_payments_keeps_invoice_pending(self):
        invoice = self.make_invoice()
        first = self.add_payment(invoice, 20000)
        self.add_payment(invoice, 10000)
        response = self.client.delete(self.payment_url(invoice, first))
        self.assertEqual(response.status_code, 204, response.content)
        self.assertEqual(invoice.payments.count(), 1)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'pending')

    def test_operator_cannot_edit_payments_of_paid_invoice(self):
        invoice = self.make_invoice(status='paid', paid_by=self.manager)
        payment = self.add_payment(invoice, 50000)
        self.client.force_authenticate(self.operator)
        response = self.client.patch(
            self.payment_url(invoice, payment), {'amount': 30000}, format='json')
        self.assertEqual(response.status_code, 403, response.content)
        response = self.client.delete(self.payment_url(invoice, payment))
        self.assertEqual(response.status_code, 403, response.content)
        payment.refresh_from_db()
        self.assertEqual(int(payment.amount), 50000)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'paid')

    def test_operator_cannot_add_payment_to_paid_invoice(self):
        invoice = self.make_invoice(status='paid', paid_by=self.manager)
        self.add_payment(invoice, 50000)
        self.client.force_authenticate(self.operator)
        response = self.client.post(
            f'/api/invoices/{invoice.id}/payments/',
            {'amount': 10000, 'method': 'cash'}, format='json')
        self.assertEqual(response.status_code, 403, response.content)

    def test_staff_post_on_paid_invoice_is_rejected_as_overpayment(self):
        invoice = self.make_invoice(status='paid', paid_by=self.manager)
        self.add_payment(invoice, 50000)
        response = self.client.post(
            f'/api/invoices/{invoice.id}/payments/',
            {'amount': 10000, 'method': 'cash'}, format='json')
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(invoice.payments.count(), 1)

    def test_payment_on_draft_or_cancelled_invoice_is_rejected(self):
        for status in ('draft', 'cancelled'):
            invoice = self.make_invoice(status=status)
            response = self.client.post(
                f'/api/invoices/{invoice.id}/payments/',
                {'amount': 10000, 'method': 'cash'}, format='json')
            self.assertEqual(response.status_code, 400, response.content)
            self.assertEqual(invoice.payments.count(), 0)

    def test_mark_paid_twice_creates_no_duplicate_payment(self):
        invoice = self.make_invoice(total=30000)
        first = self.client.post(f'/api/invoices/{invoice.id}/mark_paid/')
        self.assertEqual(first.status_code, 200, first.content)
        second = self.client.post(f'/api/invoices/{invoice.id}/mark_paid/')
        self.assertEqual(second.status_code, 200, second.content)
        self.assertEqual(invoice.payments.count(), 1)
        self.assertEqual(int(invoice.payments.first().amount), 30000)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'paid')

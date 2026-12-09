"""Invoice search filters (vehicle, line-item amounts), payment date and
VIN normalisation — Bale request 2026-12-09."""

from datetime import datetime

from django.contrib.auth.models import User
from rest_framework.test import APITestCase

from api.models import Customer, Invoice, InvoiceItem, Service, VehicleType


class InvoiceSearchTests(APITestCase):
    def setUp(self):
        self.operator = User.objects.create_user(username='operator')
        self.manager = User.objects.create_user(username='manager', is_staff=True)
        self.customer = Customer.objects.create(name='مشتری تست')
        self.service = Service.objects.create(title='مالیات نقل و انتقال')
        self.other_service = Service.objects.create(title='تعویض روغن')
        VehicleType.objects.create(name='سواری')

    def login_as(self, user):
        self.client.force_authenticate(user=user)

    def make_invoice(self, **kwargs):
        defaults = dict(customer=self.customer, total_amount=50000, status='pending')
        defaults.update(kwargs)
        return Invoice.objects.create(**defaults)

    def invoice_payload(self, **overrides):
        payload = {
            'customer': self.customer.id,
            'status': 'pending',
            'items': [
                {'service': self.service.id, 'service_title_snapshot': 'مالیات نقل و انتقال',
                 'quantity': 1, 'main_price': 1250000, 'extra_price': 0, 'commission': 0},
            ],
        }
        payload.update(overrides)
        return payload

    def test_filter_by_vehicle_model_and_type(self):
        self.make_invoice(vehicle_model='پراید', vehicle_type='سواری')
        self.make_invoice(vehicle_model='سمند', vehicle_type='سواری')
        self.make_invoice(vehicle_model='پراید', vehicle_type='وانت')
        self.login_as(self.operator)

        response = self.client.get('/api/invoices/', {'vehicle_model': 'پراید'})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(response.data), 2)

        response = self.client.get('/api/invoices/', {'vehicle_type': 'وانت'})
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['vehicle_model'], 'پراید')

        response = self.client.get(
            '/api/invoices/', {'vehicle_model': 'پراید', 'vehicle_type': 'سواری'})
        self.assertEqual(len(response.data), 1)

    def test_filter_options_include_vehicle_and_service_lists(self):
        self.make_invoice(vehicle_model='پژو ۲۰۶', vehicle_type='سواری')
        self.login_as(self.operator)
        response = self.client.get('/api/invoices/filter_options/')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('پژو ۲۰۶', response.data['vehicle_models'])
        self.assertIn('سواری', response.data['vehicle_types'])
        self.assertIn(
            {'id': self.service.id, 'title': 'مالیات نقل و انتقال'},
            response.data['services'])

    def test_filter_by_item_service_and_amount(self):
        invoice = self.make_invoice()
        InvoiceItem.objects.create(
            invoice=invoice, service=self.service, quantity=1,
            main_price=1250000, extra_price=0, commission=0)
        other = self.make_invoice()
        InvoiceItem.objects.create(
            invoice=other, service=self.other_service, quantity=1,
            main_price=1250000, extra_price=0, commission=0)
        self.login_as(self.operator)

        response = self.client.get('/api/invoices/', {
            'item_service': self.service.id, 'item_amount': 1250000})
        self.assertEqual([row['id'] for row in response.data], [invoice.id])

        response = self.client.get('/api/invoices/', {
            'item_service': self.service.id, 'item_amount': 999})
        self.assertEqual(response.data, [])

        response = self.client.get(
            '/api/invoices/', {'item_service': self.service.id})
        self.assertEqual([row['id'] for row in response.data], [invoice.id])

    def test_paid_at_set_on_mark_paid_and_cleared_when_unpaid(self):
        invoice = self.make_invoice(total_amount=30000)
        self.login_as(self.operator)
        response = self.client.post(f'/api/invoices/{invoice.id}/mark_paid/')
        self.assertEqual(response.status_code, 200, response.content)
        invoice.refresh_from_db()
        self.assertIsNotNone(invoice.paid_at)

        response = self.client.get(f'/api/invoices/{invoice.id}/')
        self.assertEqual(response.status_code, 200, response.content)
        # The API renders the timestamp in the local timezone; compare
        # instants, not string formats.
        self.assertEqual(
            datetime.fromisoformat(response.data['paid_at']), invoice.paid_at)

        # Leaving the paid state is manager-only in this codebase.
        self.login_as(self.manager)
        response = self.client.patch(
            f'/api/invoices/{invoice.id}/change_status/', {'status': 'pending'})
        self.assertEqual(response.status_code, 200, response.content)
        invoice.refresh_from_db()
        self.assertIsNone(invoice.paid_at)

    def test_create_paid_invoice_sets_paid_at(self):
        self.login_as(self.operator)
        response = self.client.post(
            '/api/invoices/', self.invoice_payload(status='paid'), format='json')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertIsNotNone(response.data['paid_at'])

    def test_full_payment_sets_paid_at(self):
        invoice = self.make_invoice(total_amount=50000)
        self.login_as(self.operator)
        response = self.client.post(
            f'/api/invoices/{invoice.id}/payments/',
            {'amount': 50000, 'method': 'cash'}, format='json')
        self.assertEqual(response.status_code, 201, response.content)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'paid')
        self.assertIsNotNone(invoice.paid_at)

    def test_edit_requests_status_filter(self):
        invoice = self.make_invoice(status='paid', total_amount=50000)
        self.login_as(self.operator)
        response = self.client.post(
            f'/api/invoices/{invoice.id}/request-edit/',
            {'reason': 'اصلاح مبلغ'}, format='json')
        self.assertEqual(response.status_code, 201, response.content)
        request_id = response.data['id']

        self.login_as(self.manager)
        response = self.client.get('/api/invoices/edit-requests/')
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['status'], 'pending')
        response = self.client.get(
            '/api/invoices/edit-requests/', {'status': 'reviewed'})
        self.assertEqual(response.data, [])

        response = self.client.post(
            f'/api/invoices/{invoice.id}/review-edit-request/',
            {'request_id': request_id, 'decision': 'approve'}, format='json')
        self.assertEqual(response.status_code, 200, response.content)

        response = self.client.get(
            '/api/invoices/edit-requests/', {'status': 'reviewed'})
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['status'], 'approved')
        self.assertEqual(response.data[0]['reviewed_by'], 'manager')
        self.assertIsNotNone(response.data[0]['reviewed_at'])
        response = self.client.get('/api/invoices/edit-requests/')
        self.assertEqual(response.data, [])

    def test_vin_normalized_to_latin_uppercase(self):
        self.login_as(self.operator)
        # Lowercase Latin + a Persian digit: stored as 17 Latin capitals.
        response = self.client.post(
            '/api/invoices/',
            self.invoice_payload(vehicle_vin='۱hgcm82633a004352'),
            format='json')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.data['vehicle_vin'], '1HGCM82633A004352')

        # Persian-keyboard letters map to their Latin keys.
        response = self.client.post(
            '/api/invoices/',
            self.invoice_payload(vehicle_vin='شسدبفhgcm82633a00'),
            format='json')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.data['vehicle_vin'], 'ASNFTHGCM82633A00')

    def test_vin_must_be_17_characters(self):
        self.login_as(self.operator)
        response = self.client.post(
            '/api/invoices/',
            self.invoice_payload(vehicle_vin='ABC123'),
            format='json')
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('vehicle_vin', response.data)

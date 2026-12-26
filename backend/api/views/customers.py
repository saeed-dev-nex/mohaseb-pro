"""Customer endpoints."""

from rest_framework import viewsets, status, filters
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import BasePermission, IsAuthenticated, IsAdminUser
from rest_framework.response import Response
from rest_framework.parsers import MultiPartParser, FormParser
from django.db.models import Sum, Count, Q, OuterRef, Subquery, DecimalField, Value, Case, When, F, ExpressionWrapper
from django.db.models import Prefetch
from django.db.models.functions import Coalesce
from django.db import transaction, connection
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from datetime import timedelta, date
from django.http import JsonResponse, HttpResponse
from django.http import FileResponse
from django.core.paginator import Paginator, EmptyPage
from django.shortcuts import get_object_or_404
from django.contrib.auth.models import User
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
import json, calendar, os, shutil
from zoneinfo import ZoneInfo

from ..models import (
    Customer, Service, Invoice, InvoiceEditRequest, InvoicePayment, AuditLog, Document,
    BusinessProfile, ExpenseCategory, Expense, Staff, VehicleType, BackupConfig,
    Cheque, InvoiceSettings, ChatMessage, ChatNotification, ChatPresence,
    WelcomeSettings, UserWelcomeMessage, WelcomeMessageShown, SocialNetwork
)
from ..serializers import (
    CustomerListSerializer, CustomerDetailSerializer,
    ServiceSerializer, InvoiceSerializer, DocumentSerializer,
    BusinessProfileSerializer, ExpenseCategorySerializer,
    ExpenseSerializer, StaffSerializer, VehicleTypeSerializer,
    UserSerializer, BackupConfigSerializer, InvoiceSettingsSerializer, ChequeSerializer, InvoicePaymentSerializer, AuditLogSerializer, ChatMessageSerializer, SocialNetworkSerializer
)
from ..audit import snapshot, record_audit, is_invoice_content_version
from ..pagination import OptionalPageNumberPagination




from .common import HasModuleAccess
from ..services.money import invoice_payment_totals, safe_spreadsheet_cell

class CustomerViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasModuleAccess]
    module_name = 'customers'
    pagination_class = OptionalPageNumberPagination

    def get_queryset(self):
        # Customer totals are calculated by the serializers through the shared
        # ``invoice_payment_totals`` helper. Prefetching both levels keeps those
        # calculations bounded to three queries for a list (customers,
        # invoices, payments), rather than one query per customer/invoice.
        qs = Customer.objects.all()
        if self.action in {'list', 'retrieve', 'export_csv'}:
            invoice_queryset = Invoice.objects.prefetch_related('payments')
            qs = qs.prefetch_related(
                Prefetch('invoice_set', queryset=invoice_queryset),
            )
        if self.action == 'retrieve':
            qs = qs.prefetch_related('documents')
        search = self.request.query_params.get('search', '')
        if search:
            qs = qs.filter(
                Q(name__icontains=search) |
                Q(phone__icontains=search) |
                Q(email__icontains=search) |
                Q(national_id__icontains=search)
            )
        return qs

    def perform_create(self, serializer):
        customer = serializer.save()
        record_audit(user=self.request.user, instance=customer, action='create', after=snapshot(customer))

    def perform_update(self, serializer):
        before = snapshot(serializer.instance)
        customer = serializer.save()
        record_audit(user=self.request.user, instance=customer, action='update', before=before, after=snapshot(customer))

    def perform_destroy(self, instance):
        before = snapshot(instance)
        record_audit(user=self.request.user, instance=instance, action='delete', before=before)
        instance.delete()

    def get_serializer_class(self):
        if self.action in ['retrieve', 'create', 'update', 'partial_update']:
            return CustomerDetailSerializer
        return CustomerListSerializer

    @action(detail=True, methods=['get'])
    def invoices(self, request, pk=None):
        customer = self.get_object()
        invoices = Invoice.objects.filter(customer=customer).select_related(
            'customer', 'created_by', 'paid_by',
        ).prefetch_related(
            'items__service', 'payments__created_by', 'edit_requests',
        ).order_by('-date')
        serializer = InvoiceSerializer(invoices, many=True, context={'request': request})
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def export_csv(self, request):
        """Customer balances as CSV, biggest debtors first.

        The list page shows what each customer has paid but the amount
        still owed only existed in the API payload; this export is the
        receivables list an owner hands to their accountant or works
        through when chasing payment. Balances follow the exact rules
        behind the list serializer: ``total_paid`` over issued invoices
        only (a legacy paid invoice counts at least its final amount; a
        cancelled invoice's recorded payments are not money this customer
        paid for a sale that stands) and ``total_pending`` over pending
        invoices only, so a cancelled invoice never shows up as debt.
        Honours the list ``search``
        filter; ``only_debtors=1`` drops customers who owe nothing.
        """
        import csv
        from decimal import Decimal

        rows = []
        for customer in self.get_queryset():
            invoices = list(customer.invoice_set.all())
            paid = Decimal(0)
            pending = Decimal(0)
            for invoice in invoices:
                invoice_paid, invoice_remaining = invoice_payment_totals(invoice)
                if invoice.status in ('pending', 'paid'):
                    paid += invoice_paid
                if invoice.status == 'pending':
                    pending += invoice_remaining
            rows.append((customer, len(invoices), paid, pending))
        if request.query_params.get('only_debtors') in {'1', 'true'}:
            rows = [row for row in rows if row[3] > 0]
        rows.sort(key=lambda row: (-row[3], row[0].name))

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="customers.csv"'
        # BOM for Excel UTF-8, written once (see invoice export_csv).
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow(['نام', 'تلفن', 'ایمیل', 'کد ملی / شناسه',
                         'تعداد فاکتور', 'مجموع پرداختی', 'مانده بدهی'])
        for customer, invoice_count, paid, pending in rows:
            writer.writerow([safe_spreadsheet_cell(value) for value in [
                customer.name,
                customer.phone or '',
                customer.email or '',
                customer.national_id or '',
                invoice_count,
                int(paid),
                int(pending),
            ]])
        return response

    @action(detail=True, methods=['get'])
    def statement_csv(self, request, pk=None):
        """One customer's account statement (صورتحساب) as CSV.

        The receivables export lists what every customer owes, but when
        a customer asks «حساب من چطور شد؟» there was no ledger to hand
        them or their accountant. This is that ledger: every issued
        invoice as a debit (بدهکار) at its final amount and every
        recorded payment as a credit (بستانکار), oldest first, with a
        running balance (مانده) and a totals row. Dates are Jalali,
        because this file goes to the customer, not a spreadsheet
        pipeline. Draft and cancelled invoices never enter the ledger
        (they are not debt, matching ``total_pending``), and a legacy
        paid invoice whose recorded payments fall short of its final
        amount gets an explicit settlement credit for the shortfall —
        the same legacy rule ``invoice_payment_totals`` applies — so
        the closing balance equals the outstanding balance the
        customers page shows instead of silently disagreeing with it.
        """
        import csv
        from decimal import Decimal

        from ..jalali import gregorian_to_jalali

        customer = self.get_object()
        invoices = (
            Invoice.objects.filter(customer=customer, status__in=['pending', 'paid'])
            .prefetch_related('payments')
            .order_by('date', 'id')
        )

        # (when, kind order, tiebreak id, description, invoice number,
        #  debit, credit) — an invoice sorts before a payment taken at
        # the same moment, and a settlement credit after both.
        entries = []
        for invoice in invoices:
            entries.append((
                invoice.date, 0, invoice.id,
                f'صدور فاکتور {invoice.invoice_number}',
                invoice.invoice_number, Decimal(invoice.final_amount), Decimal(0),
            ))
            recorded = Decimal(0)
            for payment in invoice.payments.all():
                recorded += Decimal(payment.amount)
                description = f'پرداخت ({payment.get_method_display()})'
                if payment.reference:
                    description += f' — {payment.reference}'
                if payment.note:
                    description += f' — {payment.note}'
                entries.append((
                    payment.paid_at, 1, payment.id, description,
                    invoice.invoice_number, Decimal(0), Decimal(payment.amount),
                ))
            if invoice.status == 'paid':
                shortfall = Decimal(invoice.final_amount) - recorded
                if shortfall > 0:
                    entries.append((
                        invoice.paid_at or invoice.date, 2, invoice.id,
                        'تسویهٔ فاکتور (پرداخت ثبت‌نشده)',
                        invoice.invoice_number, Decimal(0), shortfall,
                    ))
        entries.sort(key=lambda entry: (entry[0], entry[1], entry[2]))

        def jalali_date(when):
            local = timezone.localtime(when)
            jy, jm, jd = gregorian_to_jalali(local.year, local.month, local.day)
            return f'{jy:04d}/{jm:02d}/{jd:02d}'

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = (
            f'attachment; filename="customer-{customer.id}-statement.csv"'
        )
        # BOM for Excel UTF-8, written once (see invoice export_csv).
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow(['تاریخ', 'شرح', 'شماره فاکتور',
                         'بدهکار (تومان)', 'بستانکار (تومان)', 'مانده (تومان)'])
        balance = Decimal(0)
        total_debit = Decimal(0)
        total_credit = Decimal(0)
        for when, _kind, _id, description, number, debit, credit in entries:
            balance += debit - credit
            total_debit += debit
            total_credit += credit
            writer.writerow([safe_spreadsheet_cell(value) for value in [
                jalali_date(when),
                description,
                number,
                int(debit) if debit else '',
                int(credit) if credit else '',
                int(balance),
            ]])
        writer.writerow(['', 'جمع', '', int(total_debit), int(total_credit),
                         int(balance)])
        return response

    @action(detail=False, methods=['get'])
    def search_by_vehicle(self, request):
        """Find customers by vehicle info"""
        plate = request.query_params.get('plate', '')
        vin = request.query_params.get('vin', '')
        qs = Invoice.objects.none()
        if plate:
            qs = Invoice.objects.filter(vehicle_plate__icontains=plate).select_related('customer')
        elif vin:
            qs = Invoice.objects.filter(vehicle_vin__icontains=vin).select_related('customer')

        results = []
        seen = set()
        for inv in qs:
            if inv.customer_id and inv.customer_id not in seen:
                seen.add(inv.customer_id)
                results.append({
                    'id': inv.customer.id,
                    'name': inv.customer.name,
                    'phone': inv.customer.phone,
                    'vehicle_plate': inv.vehicle_plate,
                    'vehicle_vin': inv.vehicle_vin,
                    'vehicle_model': inv.vehicle_model,
                })
        return Response(results)

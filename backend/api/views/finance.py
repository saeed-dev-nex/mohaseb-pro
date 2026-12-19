"""Expenses and cheques endpoints."""

from rest_framework import viewsets, status, filters
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import BasePermission, IsAuthenticated, IsAdminUser
from rest_framework.response import Response
from rest_framework.parsers import MultiPartParser, FormParser
from django.db.models import Sum, Count, Q, OuterRef, Subquery, DecimalField, Value, Case, When, F, ExpressionWrapper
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
from ..module_access import effective_modules
from ..services.money import safe_spreadsheet_cell

class ExpenseCategoryViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasModuleAccess]
    module_name = 'expenses'
    serializer_class = ExpenseCategorySerializer
    queryset = ExpenseCategory.objects.all()
    pagination_class = OptionalPageNumberPagination

class ExpenseViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasModuleAccess]
    module_name = 'expenses'
    serializer_class = ExpenseSerializer
    pagination_class = OptionalPageNumberPagination

    def perform_create(self, serializer):
        expense = serializer.save()
        record_audit(user=self.request.user, instance=expense, action='create', after=snapshot(expense))

    def perform_update(self, serializer):
        before = snapshot(serializer.instance)
        expense = serializer.save()
        record_audit(user=self.request.user, instance=expense, action='update', before=before, after=snapshot(expense))

    def perform_destroy(self, instance):
        before = snapshot(instance)
        record_audit(user=self.request.user, instance=instance, action='delete', before=before)
        instance.delete()

    def _filtered_queryset(self):
        """Expenses matching the list filters.

        The list and its summary cards must describe the same subset:
        when the owner narrows the page to the current Jalali month, a
        category, or a search term, the headline total follows those
        rows instead of silently staying all-time. ``category=none``
        selects uncategorised expenses (the category select's
        «بدون دسته» option); malformed filter values are a client
        error, not a 500.
        """
        from rest_framework.exceptions import ValidationError

        qs = Expense.objects.select_related('category').all()
        category = self.request.query_params.get('category', '').strip()
        if category == 'none':
            qs = qs.filter(category__isnull=True)
        elif category:
            if not category.isdigit():
                raise ValidationError({'category': 'دستهٔ هزینه معتبر نیست.'})
            qs = qs.filter(category_id=int(category))

        for param, lookup in (('date_from', 'date__gte'), ('date_to', 'date__lte')):
            raw = self.request.query_params.get(param, '').strip()
            if raw:
                try:
                    parsed = parse_date(raw)
                except ValueError:
                    parsed = None
                if parsed is None:
                    raise ValidationError({param: 'تاریخ معتبر نیست.'})
                qs = qs.filter(**{lookup: parsed})

        search = self.request.query_params.get('search', '').strip()
        if search:
            qs = qs.filter(
                Q(title__icontains=search) |
                Q(description__icontains=search) |
                Q(category__name__icontains=search)
            )
        return qs

    def get_queryset(self):
        if self.action in {'list', 'summary'}:
            return self._filtered_queryset()
        return Expense.objects.select_related('category').all()

    def check_permissions(self, request):
        super().check_permissions(request)
        if self.action == 'summary' and 'reports' not in effective_modules(request.user):
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('دسترسی به ماژول گزارشات لازم است.')

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """Expense totals for exactly the filtered list subset."""
        qs = self._filtered_queryset()
        totals = qs.aggregate(total=Sum('amount'), count=Count('id'))
        by_category = list(
            qs.values(
                'category', 'category__name', 'category__icon', 'category__color',
            )
            .annotate(total=Sum('amount'), count=Count('id'))
            .order_by('-total', 'category__name')
        )
        return Response({
            'total': int(totals['total'] or 0),
            'count': totals['count'],
            'by_category': [
                {**row, 'total': int(row['total'] or 0)}
                for row in by_category
            ],
        })

    @action(detail=False, methods=['get'])
    def export_csv(self, request):
        """The filtered expenses as CSV, for the accountant.

        The page can already narrow to a Jalali month, a category, or
        a search term, but handing that subset over meant screenshots
        or retyping: the only expense export was buried in the
        all-invoices Excel report. This exports exactly the rows the
        list and summary describe — same ``_filtered_queryset``, so
        the totals row always equals the summary card for the same
        filters — oldest first, with Jalali dates because the file
        goes to a person. It needs only the expenses module, like
        the list itself: whoever may see these rows may download
        them (the summary's extra reports gate is about report
        aggregates, not about hiding rows already on screen).
        """
        import csv

        from ..jalali import gregorian_to_jalali

        expenses = list(self._filtered_queryset().order_by('date', 'id'))

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="expenses.csv"'
        # BOM for Excel UTF-8, written once (see invoice export_csv).
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow(['تاریخ', 'عنوان', 'دسته', 'مبلغ (تومان)', 'توضیحات'])
        total = 0
        for expense in expenses:
            jy, jm, jd = gregorian_to_jalali(
                expense.date.year, expense.date.month, expense.date.day)
            total += int(expense.amount)
            writer.writerow([safe_spreadsheet_cell(value) for value in [
                f'{jy:04d}/{jm:02d}/{jd:02d}',
                expense.title,
                expense.category.name if expense.category else 'بدون دسته',
                int(expense.amount),
                expense.description or '',
            ]])
        writer.writerow(['', 'جمع', '', total, ''])
        return response

class ChequeViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasModuleAccess]
    module_name = 'cheques'
    serializer_class = ChequeSerializer
    pagination_class = OptionalPageNumberPagination

    def _filtered_queryset(self):
        """Cheques matching the list filters.

        The list and its CSV export must describe the same subset:
        when the owner narrows the page to pending incoming cheques
        or searches a bank, the downloaded file follows those rows
        instead of silently containing every cheque. Malformed
        filter values are a client error, not a 500 (an unparseable
        ``date_from`` used to reach the ORM as-is).
        """
        from rest_framework.exceptions import ValidationError

        qs = Cheque.objects.select_related('customer').all()
        status_filter = self.request.query_params.get('status', '').strip()
        if status_filter:
            if status_filter not in dict(Cheque.STATUS_CHOICES):
                raise ValidationError({'status': 'وضعیت چک معتبر نیست.'})
            qs = qs.filter(status=status_filter)
        type_filter = self.request.query_params.get('type', '').strip()
        if type_filter:
            if type_filter not in dict(Cheque.TYPE_CHOICES):
                raise ValidationError({'type': 'نوع چک معتبر نیست.'})
            qs = qs.filter(type=type_filter)
        search = self.request.query_params.get('search', '').strip()
        if search:
            qs = qs.filter(
                Q(cheque_number__icontains=search) |
                Q(bank_name__icontains=search) |
                Q(customer__name__icontains=search)
            )
        for param, lookup in (('date_from', 'due_date__gte'),
                              ('date_to', 'due_date__lte')):
            raw = self.request.query_params.get(param, '').strip()
            if raw:
                try:
                    parsed = parse_date(raw)
                except ValueError:
                    parsed = None
                if parsed is None:
                    raise ValidationError({param: 'تاریخ معتبر نیست.'})
                qs = qs.filter(**{lookup: parsed})
        return qs

    def get_queryset(self):
        if self.action in {'list', 'export_csv'}:
            return self._filtered_queryset()
        return Cheque.objects.select_related('customer').all()

    @action(detail=False, methods=['get'])
    def export_csv(self, request):
        """The filtered cheques as CSV, for the accountant or bank.

        The page can already narrow by type, status, and search, but
        handing that subset over (say, pending incoming cheques for
        the bank run) meant screenshots or retyping. This exports
        exactly the rows the list shows — same ``_filtered_queryset``
        — in due-date order, with Jalali dates because the file goes
        to a person. Incoming and outgoing money are totalled
        separately: one mixed sum would net cheques the business is
        owed against cheques it owes, which is exactly the confusion
        the summary cards avoid. It needs only the cheques module,
        like the list itself.
        """
        import csv

        from ..jalali import gregorian_to_jalali

        def jalali(day):
            if day is None:
                return ''
            jy, jm, jd = gregorian_to_jalali(day.year, day.month, day.day)
            return f'{jy:04d}/{jm:02d}/{jd:02d}'

        cheques = list(self._filtered_queryset().order_by('due_date', 'id'))

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="cheques.csv"'
        # BOM for Excel UTF-8, written once (see invoice export_csv).
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow([
            'شماره چک', 'بانک', 'شعبه', 'مشتری', 'نوع', 'وضعیت',
            'مبلغ (تومان)', 'تاریخ صدور', 'تاریخ سررسید', 'توضیحات',
        ])
        totals = {'incoming': 0, 'outgoing': 0}
        for cheque in cheques:
            totals[cheque.type] += int(cheque.amount)
            writer.writerow([safe_spreadsheet_cell(value) for value in [
                cheque.cheque_number,
                cheque.bank_name,
                cheque.branch or '',
                cheque.customer.name if cheque.customer else '',
                cheque.get_type_display(),
                cheque.get_status_display(),
                int(cheque.amount),
                jalali(cheque.issue_date),
                jalali(cheque.due_date),
                cheque.description or '',
            ]])
        writer.writerow(['جمع دریافتی', '', '', '', '', '',
                         totals['incoming'], '', '', ''])
        writer.writerow(['جمع پرداختی', '', '', '', '', '',
                         totals['outgoing'], '', '', ''])
        return response

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """Unfiltered cheque totals for the summary cards.

        The cards used to be summed in the browser from the *filtered*
        list, so searching or filtering silently changed the headline
        totals. This endpoint always aggregates every cheque in one
        query, and adds the two cash-flow buckets the list cannot show:
        pending cheques already past due, and pending cheques due
        within the next 7 days (today included, so a cheque due today
        is "due soon", never overdue).
        """
        today = timezone.localdate()
        soon = today + timedelta(days=7)
        pending = Q(status='pending')

        def bucket(condition):
            return {
                'count': Count('id', filter=condition),
                'total': Coalesce(
                    Sum('amount', filter=condition),
                    Value(0, output_field=DecimalField()),
                ),
            }

        buckets = {
            'incoming_pending': pending & Q(type='incoming'),
            'outgoing_pending': pending & Q(type='outgoing'),
            'passed': Q(status='passed'),
            'bounced': Q(status='bounced'),
            'overdue_pending': pending & Q(due_date__lt=today),
            'due_soon_pending': pending & Q(due_date__gte=today, due_date__lte=soon),
        }
        aggregates = {}
        for name, condition in buckets.items():
            for key, value in bucket(condition).items():
                aggregates[f'{name}_{key}'] = value
        row = Cheque.objects.aggregate(**aggregates)
        return Response({
            'today': today.isoformat(),
            **{
                name: {
                    'count': row[f'{name}_count'],
                    'total': int(row[f'{name}_total']),
                }
                for name in buckets
            },
        })

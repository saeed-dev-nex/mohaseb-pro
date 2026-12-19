"""Service and vehicle-type endpoints."""

from rest_framework import viewsets, status, filters
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import BasePermission, IsAuthenticated, IsAdminUser, SAFE_METHODS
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
    Customer, Service, ServicePackage, Invoice, InvoiceEditRequest, InvoicePayment, AuditLog, Document,
    BusinessProfile, ExpenseCategory, Expense, Staff, VehicleType, BackupConfig,
    Cheque, InvoiceSettings, ChatMessage, ChatNotification, ChatPresence,
    WelcomeSettings, UserWelcomeMessage, WelcomeMessageShown, SocialNetwork
)
from ..serializers import (
    CustomerListSerializer, CustomerDetailSerializer,
    ServiceSerializer, ServicePackageSerializer, InvoiceSerializer, DocumentSerializer,
    BusinessProfileSerializer, ExpenseCategorySerializer,
    ExpenseSerializer, StaffSerializer, VehicleTypeSerializer,
    UserSerializer, BackupConfigSerializer, InvoiceSettingsSerializer, ChequeSerializer, InvoicePaymentSerializer, AuditLogSerializer, ChatMessageSerializer, SocialNetworkSerializer
)
from ..audit import snapshot, record_audit, is_invoice_content_version
from ..pagination import OptionalPageNumberPagination




from .common import CanManageSettings, HasModuleAccess
from ..services.money import safe_spreadsheet_cell


class ServicePackagePermission(BasePermission):
    """Reads: operators who can invoice or work with services/settings.
    Writes: settings managers only — packages are arranged in Settings."""

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if request.method in SAFE_METHODS:
            from ..module_access import effective_modules

            return bool(
                effective_modules(request.user)
                & {'invoices', 'services', 'settings'}
            )
        return CanManageSettings().has_permission(request, view)


class ServicePackageViewSet(viewsets.ModelViewSet):
    permission_classes = [ServicePackagePermission]
    serializer_class = ServicePackageSerializer
    pagination_class = OptionalPageNumberPagination

    def get_queryset(self):
        qs = ServicePackage.objects.prefetch_related('services').all()
        if self.request.query_params.get('active'):
            qs = qs.filter(is_active=True)
        return qs

class ServiceViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasModuleAccess]
    module_name = 'services'
    serializer_class = ServiceSerializer
    pagination_class = OptionalPageNumberPagination

    def _filtered_queryset(self):
        """Services matching the list filters.

        The list and its price-list CSV export must describe the same
        subset: when the owner searches a title or narrows to active
        services, the downloaded file follows those rows instead of
        silently containing every service. ``active`` keeps accepting
        the historical ``true`` (and ``1``/``false``/``0``); anything
        else is a client error, not silently ignored.
        """
        from rest_framework.exceptions import ValidationError

        qs = Service.objects.all()
        active = self.request.query_params.get('active', '').strip().lower()
        if active:
            if active in ('true', '1'):
                qs = qs.filter(is_active=True)
            elif active in ('false', '0'):
                qs = qs.filter(is_active=False)
            else:
                raise ValidationError({'active': 'فیلتر وضعیت معتبر نیست.'})
        search = self.request.query_params.get('search', '').strip()
        if search:
            qs = qs.filter(
                Q(title__icontains=search) |
                Q(description__icontains=search)
            )
        return qs

    def get_queryset(self):
        if self.action in {'list', 'export_csv'}:
            return self._filtered_queryset()
        return Service.objects.all()

    @action(detail=False, methods=['get'])
    def export_csv(self, request):
        """The filtered services as a price-list CSV.

        The services page shows the tariffs as cards, but handing the
        price list to a customer or the accountant meant screenshots
        or retyping. This exports exactly the rows the list shows —
        same ``_filtered_queryset``, title order — so narrowing to
        active services downloads the current price list. The extra
        price stays blank when the service has no extra item, so a
        stale stored value never reads as a charge. It needs only
        the services module, like the list itself.
        """
        import csv

        services = list(self._filtered_queryset().order_by('title', 'id'))

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="services.csv"'
        # BOM for Excel UTF-8, written once (see invoice export_csv).
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow([
            'عنوان خدمت', 'توضیحات', 'مبلغ پرداختی پیش‌فرض (تومان)',
            'برچسب خدمت اضافه', 'مبلغ اضافه پیش‌فرض (تومان)',
            'برچسب کارمزد', 'کارمزد پیش‌فرض (تومان)', 'وضعیت',
        ])
        for service in services:
            writer.writerow([safe_spreadsheet_cell(value) for value in [
                service.title,
                service.description or '',
                int(service.default_main_price),
                (service.extra_label or '') if service.has_extra else '',
                int(service.default_extra_price) if service.has_extra else '',
                service.commission_label or 'کارمزد',
                int(service.default_commission),
                'فعال' if service.is_active else 'غیرفعال',
            ]])
        return response

class VehicleTypeViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasModuleAccess]
    module_name = 'services'
    serializer_class = VehicleTypeSerializer
    queryset = VehicleType.objects.all()
    pagination_class = OptionalPageNumberPagination

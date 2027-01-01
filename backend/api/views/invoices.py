"""Invoice endpoints, payments, reports and exports."""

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
import json, calendar, os, shutil, uuid
from zoneinfo import ZoneInfo

from ..models import (
    IdempotentSubmission,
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
from ..services.money import invoice_payment_totals, payment_totals, safe_spreadsheet_cell




from .common import HasModuleAccess

class InvoiceViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasModuleAccess]
    module_name = 'invoices'
    serializer_class = InvoiceSerializer

    def check_permissions(self, request):
        super().check_permissions(request)
        from ..module_access import effective_modules
        from rest_framework.exceptions import PermissionDenied
        modules = effective_modules(request.user)
        if self.action in {'report', 'export_excel', 'export_csv', 'payments_export_csv', 'overdue_export_csv', 'history', 'aging'} and 'reports' not in modules:
            raise PermissionDenied('دسترسی به ماژول گزارشات لازم است.')
        # Reports/Excel contain expense totals and rows: reject the whole report
        # instead of leaking expenses or presenting an incomplete profit figure.
        if self.action in {'report', 'export_excel'} and 'expenses' not in modules:
            raise PermissionDenied('این گزارش شامل هزینه‌هاست؛ دسترسی به ماژول هزینه‌ها لازم است.')

    def destroy(self, request, *args, **kwargs):
        invoice = self.get_object()
        if invoice.status == 'paid' and not (request.user.is_staff or request.user.is_superuser):
            return Response(
                {'detail': 'حذف فاکتور پرداخت‌شده فقط برای مدیر مجاز است.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        return super().destroy(request, *args, **kwargs)

    @transaction.atomic
    def perform_update(self, serializer):
        invoice = Invoice.objects.select_for_update().get(pk=serializer.instance.pk)
        serializer.instance = invoice
        edit_request = None
        if invoice.status == 'paid' and not (self.request.user.is_staff or self.request.user.is_superuser):
            edit_request = InvoiceEditRequest.objects.select_for_update().filter(
                invoice=invoice, requested_by=self.request.user, status='approved'
            ).first()
            if not edit_request:
                from rest_framework.exceptions import PermissionDenied
                raise PermissionDenied('ویرایش فاکتور پرداخت‌شده نیاز به تأیید درخواست ویرایش توسط مدیر دارد.')
        before = snapshot(invoice)
        was_paid = invoice.status == 'paid'
        updated_invoice = serializer.save()
        if updated_invoice.status == 'paid' and not was_paid:
            updated_invoice.paid_by = self.request.user
            updated_invoice.paid_at = timezone.now()
            updated_invoice.save(update_fields=['paid_by', 'paid_at', 'updated_at'])
        elif updated_invoice.status != 'paid' and was_paid:
            updated_invoice.paid_by = None
            updated_invoice.paid_at = None
            updated_invoice.save(update_fields=['paid_by', 'paid_at', 'updated_at'])
        if edit_request:
            edit_request.status = 'used'
            edit_request.used_at = timezone.now()
            edit_request.save(update_fields=['status', 'used_at'])
        record_audit(user=self.request.user, instance=invoice, action='update', before=before, after=snapshot(invoice))

    @transaction.atomic
    def perform_create(self, serializer):
        invoice = serializer.save(
            created_by=self.request.user,
            paid_by=self.request.user if serializer.validated_data.get('status') == 'paid' else None,
            paid_at=timezone.now() if serializer.validated_data.get('status') == 'paid' else None,
        )
        record_audit(user=self.request.user, instance=invoice, action='create', after=snapshot(invoice))

    def perform_destroy(self, instance):
        before = snapshot(instance)
        record_audit(user=self.request.user, instance=instance, action='delete', before=before)
        instance.delete()

    def get_queryset(self):
        qs = Invoice.objects.select_related('customer', 'created_by', 'paid_by').prefetch_related('items__service', 'payments__created_by', 'edit_requests')
        status_filter = self.request.query_params.get('status', '')
        customer_id = self.request.query_params.get('customer', '')
        customer_name = self.request.query_params.get('customer_name', '')
        payment_source = self.request.query_params.get('payment_source', '')
        vehicle_plate = self.request.query_params.get('vehicle_plate', '')
        vehicle_model = self.request.query_params.get('vehicle_model', '')
        vehicle_type = self.request.query_params.get('vehicle_type', '')
        item_service = self.request.query_params.get('item_service', '')
        item_amount = self.request.query_params.get('item_amount', '')
        search = self.request.query_params.get('search', '')
        date_from = self.request.query_params.get('date_from', '')
        date_to = self.request.query_params.get('date_to', '')
        overdue_only = self.request.query_params.get('overdue', '')
        outstanding_only = self.request.query_params.get('outstanding', '')
        payer = self.request.query_params.get('paid_by', '')
        issuer = self.request.query_params.get('created_by', '')
        paid_min = self.request.query_params.get('amount_min', self.request.query_params.get('paid_min', ''))
        paid_max = self.request.query_params.get('amount_max', self.request.query_params.get('paid_max', ''))

        if status_filter:
            if status_filter == 'commission_paid':
                # The commission bucket holds pending invoices whose
                # commission is settled but which are not fully paid yet;
                # a fully-paid invoice belongs to the paid bucket only,
                # and a draft/cancelled flag never enters the bucket.
                qs = qs.filter(status='pending', commission_paid=True)
            else:
                qs = qs.filter(status=status_filter)
                if status_filter == 'pending':
                    qs = qs.filter(commission_paid=False)
        if customer_id:
            qs = qs.filter(customer_id=customer_id)
        if customer_name:
            qs = qs.filter(Q(customer__name__icontains=customer_name) | Q(green_card_owner_name__icontains=customer_name))
        if payment_source in ('customer', 'office'):
            qs = qs.filter(card_payment_source=payment_source)
        if vehicle_plate:
            qs = qs.filter(vehicle_plate__icontains=vehicle_plate)
        if vehicle_model:
            qs = qs.filter(vehicle_model__icontains=vehicle_model)
        if vehicle_type:
            qs = qs.filter(vehicle_type__iexact=vehicle_type)
        if item_service or item_amount:
            # Search inside invoice lines: an invoice matches when one of
            # its items is the chosen service and (when given) its paid
            # amount (main_price, «مبلغ پرداختی») equals the amount.
            if item_service:
                qs = qs.filter(items__service_id=item_service)
            if item_amount:
                try:
                    qs = qs.filter(items__main_price=int(item_amount))
                except (TypeError, ValueError):
                    pass
            qs = qs.distinct()
        if search:
            qs = qs.filter(
                Q(invoice_number__icontains=search) |
                Q(customer__name__icontains=search) |
                Q(vehicle_plate__icontains=search) |
                Q(vehicle_vin__icontains=search)
            )
        if date_from:
            qs = qs.filter(date__date__gte=date_from)
        if date_to:
            qs = qs.filter(date__date__lte=date_to)
        if payer:
            qs = qs.filter(Q(paid_by_id=payer) | Q(payments__created_by_id=payer)).distinct()
        if issuer:
            qs = qs.filter(created_by_id=issuer)
        if paid_min or paid_max:
            invoice_total = ExpressionWrapper(
                F('total_amount') + (F('total_amount') * F('tax') / Value(100)) - F('discount') + F('commission_total'),
                output_field=DecimalField(max_digits=18, decimal_places=2),
            )
            if paid_min:
                qs = qs.annotate(_invoice_total=invoice_total).filter(_invoice_total__gte=paid_min)
            if paid_max:
                qs = qs.annotate(_invoice_total=invoice_total).filter(_invoice_total__lte=paid_max)
        if overdue_only == 'true' or outstanding_only == 'true':
            # Same open-balance definition as the dashboard cards, aging
            # cards and chase-list export: pending with a balance still
            # open (overdue adds past due). A settled-but-pending
            # invoice owes nothing and must not reappear here, while a
            # commission-settled one still owes its balance even though
            # the pending tab above hides it.
            today = timezone.localdate()
            paid_total = Subquery(
                InvoicePayment.objects.filter(invoice=OuterRef('pk'))
                .values('invoice')
                .annotate(total=Sum('amount'))
                .values('total'),
                output_field=DecimalField(max_digits=18, decimal_places=2),
            )
            final_total = ExpressionWrapper(
                F('total_amount') + (F('total_amount') * F('tax') / Value(100))
                - F('discount') + F('commission_total') + F('rounding_amount'),
                output_field=DecimalField(max_digits=18, decimal_places=2),
            )
            qs = qs.filter(status='pending')
            if overdue_only == 'true':
                qs = qs.filter(due_date__lt=today)
            qs = (
                qs
                .annotate(_paid_total=Coalesce(paid_total, Value(0), output_field=DecimalField(max_digits=18, decimal_places=2)))
                .annotate(_final_total=final_total)
                .filter(_paid_total__lt=F('_final_total'))
            )
        return qs.order_by('-created_at', '-id')

    def list(self, request, *args, **kwargs):
        # Keep the legacy array response for existing screens; the invoice page opts into paging.
        if 'page' not in request.query_params:
            return super().list(request, *args, **kwargs)
        queryset = self.filter_queryset(self.get_queryset())
        paginator = Paginator(queryset, 10)
        if paginator.count == 0:
            return Response({'count': 0, 'next': None, 'previous': None, 'results': []})
        try:
            page = paginator.page(max(1, int(request.query_params.get('page', 1))))
        except (ValueError, EmptyPage):
            page = paginator.page(paginator.num_pages)
        return Response({
            'count': paginator.count,
            'next': page.number + 1 if page.has_next() else None,
            'previous': page.number - 1 if page.has_previous() else None,
            'results': self.get_serializer(page.object_list, many=True).data,
        })

    @action(detail=False, methods=['get'])
    def stats(self, request):
        counts = {row['status']: row['total'] for row in Invoice.objects.values('status').annotate(total=Count('id'))}
        commission_paid = Invoice.objects.filter(status='pending', commission_paid=True).count()
        return Response({'all': sum(counts.values()), 'paid': counts.get('paid', 0), 'pending': counts.get('pending', 0) - Invoice.objects.filter(status='pending', commission_paid=True).count(), 'commission_paid': commission_paid})

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def mark_commission_paid(self, request, pk=None):
        invoice = Invoice.objects.select_for_update().get(pk=self.get_object().pk)
        before = snapshot(invoice)
        invoice.commission_paid = request.data.get('commission_paid', True) is True
        invoice.save(update_fields=['commission_paid', 'updated_at'])
        record_audit(user=request.user, instance=invoice, action='payment', before=before, after=snapshot(invoice))
        return Response(self.get_serializer(invoice).data)

    @action(detail=False, methods=['get'])
    def filter_options(self, request):
        def users_for(field):
            rows = Invoice.objects.exclude(**{f'{field}__isnull': True}).values_list(
                f'{field}_id', f'{field}__first_name', f'{field}__last_name', f'{field}__username'
            ).distinct().order_by(f'{field}__username')
            return [{'id': row[0], 'name': (' '.join(part for part in row[1:3] if part).strip() or row[3])} for row in rows]
        payer_ids = set(Invoice.objects.exclude(paid_by__isnull=True).values_list('paid_by_id', flat=True))
        payer_ids.update(InvoicePayment.objects.exclude(created_by__isnull=True).values_list('created_by_id', flat=True))
        payer_users = User.objects.filter(id__in=payer_ids).order_by('username')
        payers = [{'id': user.id, 'name': user.get_full_name() or user.username} for user in payer_users]
        can_see_issuers = request.user.is_staff or request.user.is_superuser
        # Vehicle type/model options come from the database: the distinct
        # values actually used on invoices, plus the registered types.
        vehicle_types = set(
            Invoice.objects.exclude(vehicle_type__isnull=True)
            .exclude(vehicle_type='')
            .values_list('vehicle_type', flat=True)
        )
        vehicle_types.update(
            VehicleType.objects.values_list('name', flat=True)
        )
        vehicle_models = sorted(
            value for value in Invoice.objects.exclude(vehicle_model__isnull=True)
            .exclude(vehicle_model='')
            .values_list('vehicle_model', flat=True).distinct()
        )
        services = [
            {'id': service.id, 'title': service.title}
            for service in Service.objects.filter(is_active=True).order_by('title')
        ]
        return Response({
            'issuers': users_for('created_by') if can_see_issuers else [],
            'payers': payers,
            'vehicle_types': sorted(vehicle_types),
            'vehicle_models': vehicle_models,
            'services': services,
        })

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def mark_paid(self, request, pk=None):
        invoice = Invoice.objects.select_for_update().get(pk=self.get_object().pk)
        before = snapshot(invoice)
        was_paid = invoice.status == 'paid'
        balance = int(invoice_payment_totals(invoice)[1])
        payment = None
        if balance:
            payment = InvoicePayment.objects.create(invoice=invoice, amount=balance, method='other', note='ثبت پرداخت کامل از صفحه فاکتورها', created_by=request.user)
        invoice.status = 'paid'
        if not was_paid:
            invoice.paid_by = request.user
            invoice.paid_at = timezone.now()
        invoice.save()
        record_audit(user=request.user, instance=invoice, action='payment', before=before, after={**snapshot(invoice), 'payment': InvoicePaymentSerializer(payment).data if payment else None})
        return Response({'status': 'paid', 'message': 'فاکتور به عنوان پرداخت شده ثبت شد'})

    @action(detail=True, methods=['get', 'post'])
    def payments(self, request, pk=None):
        invoice = self.get_object()
        if request.method == 'GET':
            return Response(InvoicePaymentSerializer(invoice.payments.all(), many=True).data)
        if invoice.status == 'paid' and not (request.user.is_staff or request.user.is_superuser):
            return Response({'detail': 'اپراتور اجازهٔ تغییر پرداخت‌های فاکتور پرداخت‌شده را ندارد.'}, status=status.HTTP_403_FORBIDDEN)

        serializer = InvoicePaymentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        amount = serializer.validated_data['amount']
        if invoice.status in ['cancelled', 'draft']:
            return Response({'detail': 'برای این وضعیت فاکتور امکان ثبت پرداخت وجود ندارد.'}, status=400)

        with transaction.atomic():
            invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
            before = snapshot(invoice)
            was_paid = invoice.status == 'paid'
            if invoice.status in ['cancelled', 'draft']:
                return Response({'detail': 'برای این وضعیت فاکتور امکان ثبت پرداخت وجود ندارد.'}, status=400)
            already_paid, remaining = invoice_payment_totals(invoice)
            if amount > remaining:
                return Response({'amount': f'مبلغ پرداخت از ماندهٔ فاکتور ({remaining}) بیشتر است.'}, status=400)
            payment = serializer.save(invoice=invoice, created_by=request.user)
            new_paid_total = already_paid + amount
            if new_paid_total >= invoice.final_amount:
                invoice.status = 'paid'
                if not was_paid:
                    invoice.paid_by = request.user
                if invoice.paid_at is None:
                    invoice.paid_at = payment.paid_at or timezone.now()
                invoice.save(update_fields=['status', 'paid_by', 'paid_at', 'updated_at'])
            record_audit(user=request.user, instance=invoice, action='payment', before=before, after={**snapshot(invoice), 'payment': InvoicePaymentSerializer(payment).data})
        return Response(InvoicePaymentSerializer(payment).data, status=201)

    @action(detail=True, methods=['patch', 'delete'], url_path=r'payments/(?P<payment_id>[^/.]+)')
    def payment_detail(self, request, pk=None, payment_id=None):
        with transaction.atomic():
            invoice = Invoice.objects.select_for_update().get(pk=self.get_object().pk)
            if invoice.status == 'paid' and not (request.user.is_staff or request.user.is_superuser):
                return Response({'detail': 'اپراتور اجازهٔ تغییر پرداخت‌های فاکتور پرداخت‌شده را ندارد.'}, status=status.HTTP_403_FORBIDDEN)
            payment = get_object_or_404(InvoicePayment.objects.select_for_update(), pk=payment_id, invoice=invoice)
            before_invoice = snapshot(invoice)
            was_paid = invoice.status == 'paid'
            before_payment = InvoicePaymentSerializer(payment).data

            if request.method == 'DELETE':
                payment.delete()
                operation = 'deleted'
                after_payment = None
            else:
                serializer = InvoicePaymentSerializer(payment, data=request.data, partial=True)
                serializer.is_valid(raise_exception=True)
                new_amount = serializer.validated_data.get('amount', payment.amount)
                if new_amount <= 0:
                    return Response({'amount': 'مبلغ پرداخت باید بیشتر از صفر باشد.'}, status=400)
                other_payments = invoice.payments.exclude(pk=payment.pk).aggregate(total=Sum('amount'))['total'] or 0
                if other_payments + new_amount > invoice.final_amount:
                    balance_limit = max(0, int(invoice.final_amount - other_payments))
                    return Response({'amount': f'مبلغ از ماندهٔ قابل ثبت ({balance_limit}) بیشتر است.'}, status=400)
                payment = serializer.save()
                operation = 'updated'
                after_payment = InvoicePaymentSerializer(payment).data

            if invoice.status not in ['cancelled', 'draft']:
                total_paid = invoice.payments.aggregate(total=Sum('amount'))['total'] or 0
                invoice.status = 'paid' if total_paid >= invoice.final_amount else 'pending'
                if invoice.status == 'paid' and not was_paid:
                    invoice.paid_by = request.user
                elif invoice.status != 'paid':
                    invoice.paid_by = None
                if invoice.status == 'paid' and invoice.paid_at is None:
                    latest = invoice.payments.order_by('-paid_at', '-id').first()
                    invoice.paid_at = latest.paid_at if latest else timezone.now()
                elif invoice.status != 'paid':
                    invoice.paid_at = None
                invoice.save(update_fields=['status', 'paid_by', 'paid_at', 'updated_at'])

            record_audit(
                user=request.user,
                instance=invoice,
                action='payment',
                before={**before_invoice, 'payment': before_payment},
                after={**snapshot(invoice), 'payment': after_payment, 'payment_operation': operation,
                       'removed_payment': before_payment if operation == 'deleted' else None},
            )

        if request.method == 'DELETE':
            return Response(status=status.HTTP_204_NO_CONTENT)
        return Response(InvoicePaymentSerializer(payment).data)

    @action(detail=True, methods=['get'])
    def history(self, request, pk=None):
        if not (request.user.is_staff or request.user.is_superuser):
            return Response({'detail': 'مشاهدهٔ تاریخچهٔ فاکتور فقط برای مدیر یا ادمین مجاز است.'}, status=403)
        invoice = self.get_object()
        logs = AuditLog.objects.filter(object_type='invoice', object_id=str(invoice.pk))
        data = AuditLogSerializer(logs, many=True).data
        restorable_ids = {
            event.id for event in logs if is_invoice_content_version(event)
        }
        for item in data:
            item['is_invoice_version'] = item['id'] in restorable_ids
        return Response(data)

    @action(detail=True, methods=['post'], url_path='restore-version')
    @transaction.atomic
    def restore_version(self, request, pk=None):
        if not (request.user.is_staff or request.user.is_superuser):
            return Response({'detail': 'بازیابی نسخهٔ فاکتور فقط برای مدیر یا ادمین مجاز است.'}, status=403)

        invoice = Invoice.objects.select_for_update().get(pk=self.get_object().pk)
        event = get_object_or_404(
            AuditLog.objects.select_for_update(),
            pk=request.data.get('audit_id'),
            object_type='invoice',
            object_id=str(invoice.pk),
        )
        if not is_invoice_content_version(event):
            return Response({'detail': 'نسخهٔ قابل بازیابی برای این رویداد وجود ندارد.'}, status=400)

        from ..models import InvoiceItem, Service, Staff

        before = snapshot(invoice)
        previous = event.changes['before']
        invoice_fields = (
            'date', 'due_date', 'description', 'total_amount', 'commission_total',
            'commission_paid', 'discount', 'tax', 'status', 'paper_size', 'vehicle_plate',
            'vehicle_vin', 'vehicle_model', 'vehicle_type', 'vehicle_year',
            'green_card_owner_name', 'green_card_owner_national_id',
            'custom_fields', 'tags',
            'card_payment_source',
        )
        for field in invoice_fields:
            if field in previous:
                value = previous[field]
                if field == 'date' and isinstance(value, str):
                    value = parse_datetime(value) or value
                elif field == 'due_date' and isinstance(value, str):
                    value = parse_date(value) or value
                setattr(invoice, field, value)
        if invoice.status == 'paid' and before.get('status') != 'paid':
            invoice.paid_by = request.user
            invoice.paid_at = timezone.now()
        elif invoice.status != 'paid':
            invoice.paid_by = None
            invoice.paid_at = None
        customer_id = previous.get('customer')
        invoice.customer_id = customer_id if Customer.objects.filter(pk=customer_id).exists() else None
        invoice.save()

        invoice.items.all().delete()
        for old_item in previous['items']:
            service_id = old_item.get('service')
            staff_id = old_item.get('staff')
            InvoiceItem.objects.create(
                invoice=invoice,
                service_id=service_id if Service.objects.filter(pk=service_id).exists() else None,
                staff_id=staff_id if Staff.objects.filter(pk=staff_id).exists() else None,
                service_title_snapshot=old_item.get('title') or '',
                quantity=old_item.get('quantity') or 1,
                main_price=old_item.get('main_price') or 0,
                extra_price=old_item.get('extra_price') or 0,
                commission=old_item.get('commission') or 0,
                notes=old_item.get('notes') or '',
                is_office_card_fee=old_item.get('is_office_card_fee', False),
            )

        record_audit(user=request.user, instance=invoice, action='update', before=before, after=snapshot(invoice))
        return Response(self.get_serializer(invoice).data)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        invoice = self.get_object()
        if invoice.status == 'paid' and not (request.user.is_staff or request.user.is_superuser):
            return Response({'detail': 'لغو فاکتور پرداخت‌شده فقط برای مدیر مجاز است.'}, status=status.HTTP_403_FORBIDDEN)
        before = snapshot(invoice)
        invoice.status = 'cancelled'
        invoice.save()
        record_audit(user=request.user, instance=invoice, action='update', before=before, after=snapshot(invoice))
        return Response({'status': 'cancelled', 'message': 'فاکتور لغو شد'})

    @action(detail=True, methods=['patch'])
    def change_status(self, request, pk=None):
        invoice = self.get_object()
        if invoice.status == 'paid' and not (request.user.is_staff or request.user.is_superuser):
            return Response({'detail': 'تغییر وضعیت فاکتور پرداخت‌شده فقط برای مدیر مجاز است.'}, status=status.HTTP_403_FORBIDDEN)
        new_status = request.data.get('status')
        valid = [s[0] for s in Invoice.STATUS_CHOICES]
        if new_status not in valid:
            return Response({'error': 'وضعیت نامعتبر'}, status=400)
        before = snapshot(invoice)
        was_paid = invoice.status == 'paid'
        invoice.status = new_status
        if new_status == 'paid' and not was_paid:
            invoice.paid_by = request.user
            invoice.paid_at = timezone.now()
        elif new_status != 'paid':
            invoice.paid_by = None
            invoice.paid_at = None
        invoice.save(update_fields=['status', 'paid_by', 'paid_at', 'updated_at'])
        record_audit(user=request.user, instance=invoice, action='update', before=before, after=snapshot(invoice))
        serializer = self.get_serializer(invoice)
        return Response(serializer.data)

    @action(detail=True, methods=['post'], url_path='request-edit')
    def request_edit(self, request, pk=None):
        invoice = self.get_object()
        if invoice.status != 'paid':
            return Response({'detail': 'درخواست مجوز فقط برای فاکتور پرداخت‌شده لازم است.'}, status=400)
        if request.user.is_staff or request.user.is_superuser:
            return Response({'detail': 'مدیران برای ویرایش این فاکتور نیازی به درخواست ندارند.'}, status=400)
        existing = invoice.edit_requests.filter(requested_by=request.user, status__in=['pending', 'approved']).first()
        reason = str(request.data.get('reason') or '').strip()[:500]
        if existing:
            edit_request = existing
            created = False
            if reason and reason != edit_request.reason:
                # Re-requesting with a reason attaches/corrects it on the
                # still-open request instead of silently dropping it.
                edit_request.reason = reason
                edit_request.save(update_fields=['reason'])
        else:
            edit_request = InvoiceEditRequest.objects.create(invoice=invoice, requested_by=request.user, reason=reason)
            created = True
            record_audit(user=request.user, instance=invoice, action='approval', after={'event': 'edit_requested', 'request_id': edit_request.id, 'requested_by': request.user.username, 'reason': reason})
            from ..alerts import notify_edit_request_created
            notify_edit_request_created(edit_request)
        return Response({'id': edit_request.id, 'status': edit_request.status, 'reason': edit_request.reason, 'created_at': edit_request.created_at}, status=201 if created else 200)

    @action(detail=False, methods=['get'], url_path='edit-requests')
    def edit_requests(self, request):
        if not (request.user.is_staff or request.user.is_superuser):
            return Response({'detail': 'فقط مدیران می‌توانند درخواست‌ها را بررسی کنند.'}, status=403)
        # ?status=pending (default, back-compat) | reviewed | all |
        # a single status (approved / rejected / used).
        status_filter = request.query_params.get('status', 'pending')
        requests = InvoiceEditRequest.objects.select_related(
            'invoice', 'invoice__customer', 'requested_by', 'reviewed_by'
        ).order_by('-created_at')
        if status_filter == 'reviewed':
            requests = requests.filter(status__in=['approved', 'rejected', 'used'])
        elif status_filter == 'all':
            pass
        elif status_filter in dict(InvoiceEditRequest.STATUS_CHOICES):
            requests = requests.filter(status=status_filter)
        else:
            requests = requests.filter(status='pending')
        return Response([{
            'id': item.id,
            'invoice_id': item.invoice_id,
            'invoice_number': item.invoice.invoice_number,
            'customer_name': item.invoice.customer.name if item.invoice.customer else '',
            'requested_by': item.requested_by.get_full_name() or item.requested_by.username,
            'requested_by_id': item.requested_by_id,
            'reason': item.reason,
            'status': item.status,
            'created_at': item.created_at,
            'reviewed_by': item.reviewed_by.get_full_name() or item.reviewed_by.username if item.reviewed_by else '',
            'reviewed_at': item.reviewed_at,
            'used_at': item.used_at,
        } for item in requests])

    @action(detail=True, methods=['post'], url_path='review-edit-request')
    def review_edit_request(self, request, pk=None):
        if not (request.user.is_staff or request.user.is_superuser):
            return Response({'detail': 'فقط مدیران می‌توانند درخواست را بررسی کنند.'}, status=403)
        invoice = self.get_object()
        if invoice.status != 'paid':
            return Response({'detail': 'این فاکتور دیگر در وضعیت پرداخت‌شده نیست.'}, status=400)
        edit_request = InvoiceEditRequest.objects.filter(pk=request.data.get('request_id'), invoice=invoice, status='pending').first()
        if not edit_request:
            return Response({'detail': 'درخواست در انتظار بررسی برای این فاکتور یافت نشد.'}, status=404)
        decision = request.data.get('decision')
        if decision not in ['approve', 'reject']:
            return Response({'detail': 'تصمیم باید approve یا reject باشد.'}, status=400)
        edit_request.status = 'approved' if decision == 'approve' else 'rejected'
        edit_request.reviewed_by = request.user
        edit_request.reviewed_at = timezone.now()
        edit_request.save(update_fields=['status', 'reviewed_by', 'reviewed_at'])
        record_audit(user=request.user, instance=invoice, action='approval', before={'request_id': edit_request.id, 'status': 'pending'}, after={'request_id': edit_request.id, 'status': edit_request.status, 'reviewed_by': request.user.username})
        from ..alerts import notify_edit_request_reviewed
        notify_edit_request_reviewed(edit_request)
        return Response({'id': edit_request.id, 'status': edit_request.status})

    @action(detail=False, methods=['get'])
    def overdue(self, request):
        """Overdue invoices with a balance still to chase.

        A pending invoice fully covered by recorded payments owes
        nothing; the aging cards above this list and the chase-list
        export already exclude it, so the tab count must too.
        """
        today = timezone.localdate()
        qs = Invoice.objects.filter(
            status='pending', due_date__lt=today
        ).select_related('customer').prefetch_related('payments').order_by('due_date')
        rows = [inv for inv in qs if invoice_payment_totals(inv)[1] > 0]
        serializer = self.get_serializer(rows, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def aging(self, request):
        """Receivables aging: pending balances bucketed by days overdue.

        The overdue tab listed every late invoice flat, so the owner
        could not see at a glance how much of the money owed is fresh
        versus stuck for months. Buckets use the *remaining* balance
        (final amount minus recorded payments, via payment_totals),
        never the gross total: a half-paid invoice only ages its unpaid
        half. Invoices due today or later are "current", never overdue;
        pending invoices without a due date get their own bucket
        instead of silently ageing from their issue date. Paid,
        cancelled and draft invoices never count, and a pending invoice
        whose recorded payments already cover it owes nothing.
        """
        today = timezone.localdate()
        buckets = {
            'current': {'count': 0, 'total': 0},
            'no_due_date': {'count': 0, 'total': 0},
            'overdue_1_30': {'count': 0, 'total': 0},
            'overdue_31_60': {'count': 0, 'total': 0},
            'overdue_61_90': {'count': 0, 'total': 0},
            'overdue_over_90': {'count': 0, 'total': 0},
        }
        pending = (
            Invoice.objects.filter(status='pending')
            .annotate(paid_sum=Coalesce(Sum('payments__amount'),
                                         Value(0, output_field=DecimalField())))
            .only('total_amount', 'tax', 'discount', 'commission_total',
                  'rounding_amount', 'status', 'due_date')
        )
        for invoice in pending:
            _paid, remaining = payment_totals(
                invoice.final_amount, invoice.status, invoice.paid_sum)
            if remaining <= 0:
                continue
            if invoice.due_date is None:
                name = 'no_due_date'
            else:
                days_late = (today - invoice.due_date).days
                if days_late <= 0:
                    name = 'current'
                elif days_late <= 30:
                    name = 'overdue_1_30'
                elif days_late <= 60:
                    name = 'overdue_31_60'
                elif days_late <= 90:
                    name = 'overdue_61_90'
                else:
                    name = 'overdue_over_90'
            buckets[name]['count'] += 1
            buckets[name]['total'] += int(remaining)
        overdue = {
            'count': sum(buckets[name]['count'] for name in buckets
                         if name.startswith('overdue_')),
            'total': sum(buckets[name]['total'] for name in buckets
                         if name.startswith('overdue_')),
        }
        return Response({
            'today': today.isoformat(),
            **buckets,
            'overdue_total': overdue,
            'pending_total': {
                'count': sum(bucket['count'] for bucket in buckets.values()),
                'total': sum(bucket['total'] for bucket in buckets.values()),
            },
        })

    @action(detail=False, methods=['get'])
    def overdue_export_csv(self, request):
        """The chase list: overdue invoices as CSV, oldest due first.

        The overdue tab and the aging cards show what is late, but
        working the list — calling debtors, handing it to the
        accountant — meant screenshots or retyping, and the general
        invoice CSV has no overdue filter, no phone-first layout, no
        days-late column and Gregorian dates. This exports exactly
        the invoices the aging ``overdue_total`` counts (pending,
        due before today, remaining balance above zero via
        ``payment_totals``), so the file's total row always equals
        that card: a half-paid invoice chases only its unpaid half,
        and a pending invoice already covered by payments is not
        chased for nothing. Dates are Jalali because the file goes
        to a person.
        """
        import csv

        from ..jalali import gregorian_to_jalali

        def jalali(day):
            if day is None:
                return ''
            jy, jm, jd = gregorian_to_jalali(day.year, day.month, day.day)
            return f'{jy:04d}/{jm:02d}/{jd:02d}'

        today = timezone.localdate()
        invoices = list(
            Invoice.objects.filter(status='pending', due_date__lt=today)
            .select_related('customer')
            .annotate(paid_sum=Coalesce(
                Sum('payments__amount'),
                Value(0, output_field=DecimalField())))
            .order_by('due_date', 'id')
        )

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = (
            'attachment; filename="overdue_invoices.csv"')
        # BOM for Excel UTF-8, written once (see export_csv).
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow([
            'شماره فاکتور', 'مشتری', 'تلفن مشتری', 'تاریخ صدور',
            'تاریخ سررسید', 'روزهای تأخیر', 'مبلغ نهایی',
            'مبلغ پرداخت‌شده', 'مانده',
        ])
        total_remaining = 0
        for invoice in invoices:
            paid, remaining = payment_totals(
                invoice.final_amount, invoice.status, invoice.paid_sum)
            if remaining <= 0:
                continue
            total_remaining += int(remaining)
            writer.writerow([safe_spreadsheet_cell(value) for value in [
                invoice.invoice_number,
                invoice.customer.name if invoice.customer else '',
                invoice.customer.phone
                if invoice.customer and invoice.customer.phone else '',
                jalali(timezone.localtime(invoice.date).date()
                       if invoice.date else None),
                jalali(invoice.due_date),
                (today - invoice.due_date).days,
                int(invoice.final_amount),
                int(paid),
                int(remaining),
            ]])
        writer.writerow(['جمع مانده معوق', '', '', '', '', '', '', '',
                         total_remaining])
        return response

    @action(detail=False, methods=['get'])
    def report(self, request):
        """Financial report; computation lives in api.services.reports."""
        from ..services.reports import build_report_data

        data, invoice_rows = build_report_data(
            date_from=request.query_params.get('date_from', ''),
            date_to=request.query_params.get('date_to', ''),
            status_filter=request.query_params.get('status', ''),
            customer_search=request.query_params.get('customer_name', ''),
        )
        data['invoices'] = self.get_serializer(invoice_rows[:100], many=True).data
        return Response(data)

    @action(detail=False, methods=['get'])
    def export_excel(self, request):
        """Download the financial report as a real .xlsx workbook (openpyxl)."""
        from ..services.reports import build_excel_bytes

        content = build_excel_bytes(
            date_from=request.query_params.get('date_from', ''),
            date_to=request.query_params.get('date_to', ''),
            status_filter=request.query_params.get('status', ''),
            customer_search=request.query_params.get('customer_name', ''),
        )
        response = HttpResponse(content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = 'attachment; filename="financial_report.xlsx"'
        return response

    @action(detail=False, methods=['get'])
    def export_csv(self, request):
        """Export invoices as CSV.

        Two callers, two filter contracts. The reports page passes a
        date range, a raw status and a customer search, and its CSV
        must keep matching the report/Excel scope (``status=pending``
        there means every pending invoice). The invoice list page
        passes ``filtered=1`` plus its own filter params, and its CSV
        must contain exactly the rows on screen — the pending tab
        hides commission-settled invoices, ``commission_paid`` is its
        own bucket, and search/overdue/vehicle/amount filters apply —
        so that mode reuses ``get_queryset`` verbatim instead of
        re-implementing (and drifting from) the list rules.
        """
        import csv
        from django.http import HttpResponse
        if request.query_params.get('filtered') in ('1', 'true'):
            qs = self.get_queryset()
        else:
            qs = Invoice.objects.select_related('customer').all().order_by('-date')
            date_from = request.query_params.get('date_from', '')
            date_to = request.query_params.get('date_to', '')
            status_filter = request.query_params.get('status', '')
            customer_search = request.query_params.get('customer_name', '')
            if date_from:
                qs = qs.filter(date__date__gte=date_from)
            if date_to:
                qs = qs.filter(date__date__lte=date_to)
            if status_filter:
                qs = qs.filter(status=status_filter)
            if customer_search:
                qs = qs.filter(customer__name__icontains=customer_search)

        invoices = list(qs)
        # One grouped query for recorded payments; payment_totals applies
        # the same legacy settlement rule as the report/Excel export (a
        # paid invoice counts at least its final amount), so the CSV can
        # reconcile receivables instead of only listing gross totals.
        paid_sums = {
            row['invoice_id']: row['total'] or 0
            for row in InvoicePayment.objects.filter(
                invoice_id__in=[inv.id for inv in invoices],
            ).values('invoice_id').annotate(total=Sum('amount'))
        }

        # Encoding each writerow with utf-8-sig would insert a BOM on every row.
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="invoices.csv"'
        # BOM for Excel UTF-8
        response.write('\ufeff')
        writer = csv.writer(response)
        # New reconciliation columns are appended so existing consumers
        # reading the first eight columns by position keep working.
        writer.writerow(['شماره فاکتور', 'مشتری', 'تاریخ', 'مبلغ کل', 'کارمزد', 'تخفیف', 'مالیات', 'وضعیت',
                         'مبلغ نهایی', 'مبلغ پرداخت‌شده', 'مانده', 'تاریخ سررسید', 'تلفن مشتری'])
        # Column sums for the totals row, accumulated from the exact
        # values written above it so the file always reconciles with
        # itself; tax is a percentage and is never summed.
        totals = [0] * 6  # total, commission, discount, final, paid, remaining
        for inv in invoices:
            paid, remaining = payment_totals(
                inv.final_amount, inv.status, paid_sums.get(inv.id, 0))
            row_values = [
                int(inv.total_amount), int(inv.commission_total),
                int(inv.discount), int(inv.final_amount),
                int(paid), int(remaining),
            ]
            totals = [total + value for total, value in zip(totals, row_values)]
            writer.writerow([safe_spreadsheet_cell(value) for value in [
                inv.invoice_number,
                inv.customer.name if inv.customer else '',
                timezone.localtime(inv.date).strftime('%Y-%m-%d') if inv.date else '',
                row_values[0],
                row_values[1],
                row_values[2],
                str(inv.tax),
                inv.get_status_display(),
                row_values[3],
                row_values[4],
                row_values[5],
                inv.due_date.isoformat() if inv.due_date else '',
                inv.customer.phone if inv.customer and inv.customer.phone else '',
            ]])
        writer.writerow(['جمع', '', '', totals[0], totals[1], totals[2], '',
                         '', totals[3], totals[4], totals[5], '', ''])
        return response

    @action(detail=False, methods=['get'])
    def payments_export_csv(self, request):
        """Receipts book: recorded payments by *payment* date, as CSV.

        Every other export is keyed by the invoice's issue date, so
        "what came in today, and how much of it was cash versus card?"
        — the end-of-day drawer/POS reconciliation — had no answer: a
        payment settling last month's invoice today was invisible in
        today's report and buried in last month's. This exports the
        payments whose ``paid_at`` falls in the range (local dates,
        both ends inclusive), oldest first like a cash book, with a
        subtotal per payment method and a grand total, so the cash
        subtotal can be checked against the drawer and the card
        subtotal against the POS settlement.

        Only recorded payments appear: a legacy paid invoice with no
        payment rows settled at some unknown time by some unknown
        method, so inventing a receipt for it would corrupt the very
        reconciliation this file exists for. A payment on a since-
        cancelled invoice still appears (the money was received;
        refunds are not modelled) with the invoice status shown, so
        the owner can spot it instead of the total silently moving.
        Malformed filters are a 400, not a 500.
        """
        import csv

        from rest_framework.exceptions import ValidationError

        from ..jalali import gregorian_to_jalali

        qs = (
            InvoicePayment.objects
            .select_related('invoice__customer', 'created_by')
            .order_by('paid_at', 'id')
        )
        for param, lookup in (('date_from', 'paid_at__date__gte'),
                              ('date_to', 'paid_at__date__lte')):
            raw = request.query_params.get(param, '').strip()
            if raw:
                try:
                    parsed = parse_date(raw)
                except ValueError:
                    parsed = None
                if parsed is None:
                    raise ValidationError({param: 'تاریخ معتبر نیست.'})
                qs = qs.filter(**{lookup: parsed})
        method = request.query_params.get('method', '').strip()
        if method:
            if method not in dict(InvoicePayment.METHOD_CHOICES):
                raise ValidationError({'method': 'روش پرداخت معتبر نیست.'})
            qs = qs.filter(method=method)

        def jalali_datetime(value):
            if value is None:
                return ''
            local = timezone.localtime(value)
            jy, jm, jd = gregorian_to_jalali(local.year, local.month, local.day)
            return f'{jy:04d}/{jm:02d}/{jd:02d} {local:%H:%M}'

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="payments.csv"'
        # BOM for Excel UTF-8, written once (see export_csv above).
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow([
            'تاریخ پرداخت', 'شماره فاکتور', 'مشتری', 'روش پرداخت',
            'مبلغ (تومان)', 'مرجع', 'ثبت‌کننده', 'وضعیت فاکتور', 'توضیحات',
        ])
        totals = {}
        grand_total = 0
        for payment in qs:
            amount = int(payment.amount)
            totals[payment.method] = totals.get(payment.method, 0) + amount
            grand_total += amount
            invoice = payment.invoice
            writer.writerow([safe_spreadsheet_cell(value) for value in [
                jalali_datetime(payment.paid_at),
                invoice.invoice_number,
                invoice.customer.name if invoice.customer else '',
                payment.get_method_display(),
                amount,
                payment.reference or '',
                (payment.created_by.get_full_name()
                 or payment.created_by.username) if payment.created_by else '',
                invoice.get_status_display(),
                payment.note or '',
            ]])
        # Subtotals in METHOD_CHOICES order (cash first — the drawer
        # count), only for methods that actually received money.
        for key, label in InvoicePayment.METHOD_CHOICES:
            if key in totals:
                writer.writerow([f'جمع {label}', '', '', '', totals[key],
                                 '', '', '', ''])
        writer.writerow(['جمع کل دریافت‌ها', '', '', '', grand_total,
                         '', '', '', ''])
        return response

    @action(detail=False, methods=['post'])
    @transaction.atomic
    def quick_create(self, request):
        """
        Quick invoice creation with auto-customer.
        Accepts customer_name (string) — finds or creates the customer.
        Body: {
            customer_name: str,
            customer_phone: str (optional),
            status: str (default: 'pending'),
            items: [{ service_title_snapshot, quantity, main_price, extra_price, notes }],
            discount, tax, commission_total, description, vehicle_plate, ...
        }
        """
        data = request.data
        # Offline-queue replay guard: the client may attach one UUID per
        # draft (idempotency_key). A retry with a known key returns the
        # original invoice instead of issuing a duplicate. An absent or
        # malformed key keeps the historical behaviour exactly.
        idempotency_key = None
        raw_key = data.get('idempotency_key')
        if raw_key:
            try:
                idempotency_key = uuid.UUID(str(raw_key))
            except (ValueError, AttributeError, TypeError):
                idempotency_key = None
        submission = None
        if idempotency_key is not None:
            submission, _created = IdempotentSubmission.objects.get_or_create(
                created_by=request.user, key=idempotency_key,
            )
            # Serialize concurrent same-key submissions on this row: the
            # loser waits, then sees the winner's linked invoice below.
            submission = IdempotentSubmission.objects.select_for_update().get(
                pk=submission.pk,
            )
            if submission.invoice_id is not None:
                invoice = submission.invoice
                customer = invoice.customer
                serializer = self.get_serializer(invoice)
                return Response({
                    'invoice': serializer.data,
                    'customer': {
                        'id': customer.id if customer else None,
                        'name': customer.name if customer else '',
                        'phone': customer.phone if customer else '',
                        'is_new': bool(customer) and timezone.localdate(customer.created_at) == timezone.localdate(),
                    },
                    'message': f'فاکتور {invoice.invoice_number} با موفقیت صادر شد',
                }, status=200)
        customer_serializer = CustomerListSerializer(data={
            'name': data.get('customer_name', ''),
            'phone': data.get('customer_phone', ''),
        })
        customer_serializer.is_valid(raise_exception=True)
        customer_name = customer_serializer.validated_data['name']
        customer_phone = customer_serializer.validated_data.get('phone')
        # Validate every invoice field before creating a customer. Known optional
        # fields (including tags, vehicle/custom fields and card source) share
        # the normal invoice serializer and calculations.
        payload = {key: value for key, value in data.items() if key not in {'customer', 'customer_name', 'customer_phone', 'idempotency_key'}}
        invoice_serializer = self.get_serializer(data=payload)
        invoice_serializer.is_valid(raise_exception=True)

        customer = None
        if customer_phone:
            customer = Customer.objects.filter(phone=customer_phone).first()
        if not customer:
            customer = Customer.objects.filter(name__iexact=customer_name).first()
        if not customer:
            customer = customer_serializer.save()

        invoice = invoice_serializer.save(
            customer=customer,
            created_by=request.user,
            paid_by=request.user if invoice_serializer.validated_data.get('status', 'pending') == 'paid' else None,
            paid_at=timezone.now() if invoice_serializer.validated_data.get('status', 'pending') == 'paid' else None,
        )

        if submission is not None:
            submission.invoice = invoice
            submission.save(update_fields=['invoice'])

        record_audit(user=request.user, instance=invoice, action='create', after=snapshot(invoice))
        serializer = self.get_serializer(invoice)
        return Response({
            'invoice': serializer.data,
            'customer': {
                'id': customer.id,
                'name': customer.name,
                'phone': customer.phone,
                'is_new': timezone.localdate(customer.created_at) == timezone.localdate(),
            },
            'message': f'فاکتور {invoice.invoice_number} با موفقیت صادر شد',
        }, status=201)

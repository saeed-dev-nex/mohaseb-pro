# Generated for the invoice payment-date feature (Bale request 2026-12-09).

from django.db import migrations, models


def backfill_paid_at(apps, schema_editor):
    Invoice = apps.get_model('api', 'Invoice')
    InvoicePayment = apps.get_model('api', 'InvoicePayment')
    for invoice in Invoice.objects.filter(status='paid', paid_at__isnull=True):
        latest = (
            InvoicePayment.objects.filter(invoice_id=invoice.pk)
            .order_by('-paid_at', '-id')
            .values_list('paid_at', flat=True)
            .first()
        )
        # No payment rows (e.g. created directly as paid): the last
        # update is the best available record of when it became paid.
        invoice.paid_at = latest or invoice.updated_at
        invoice.save(update_fields=['paid_at'])


class Migration(migrations.Migration):

    dependencies = [
        ('api', '0035_invoiceeditrequest_reason'),
    ]

    operations = [
        migrations.AddField(
            model_name='invoice',
            name='paid_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='تاریخ پرداخت'),
        ),
        migrations.RunPython(backfill_paid_at, migrations.RunPython.noop),
    ]

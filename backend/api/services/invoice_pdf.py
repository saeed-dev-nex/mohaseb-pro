"""Server-side invoice PDF for the Bale channel.

Renders the same invoice data as the Bale text summary (and the
frontend print view) into a real PDF document with reportlab, using
the bundled Vazirmatn font (OFL — see api/assets/fonts/OFL.txt).
Persian strings are shaped with arabic-reshaper and reordered with
python-bidi before drawing: reportlab has no complex-text layout, so
unshaped Persian would come out disconnected and left-to-right.

The single entry point is build_invoice_pdf(invoice) -> bytes. It is
deliberately forgiving: an invoice with no items or no customer still
produces a valid document, because Bale delivery must never crash on
odd data.
"""

import logging
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

import arabic_reshaper
from bidi.algorithm import get_display
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4, A5, A6
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from api.models import BusinessProfile
from api.services import bale_customers

logger = logging.getLogger(__name__)

_FONT_DIR = Path(__file__).resolve().parent.parent / 'assets' / 'fonts'
_FONT = 'Vazirmatn'
_FONT_BOLD = 'Vazirmatn-Bold'

_PAGE_SIZES = {'a4': A4, 'a5': A5, 'a6': A6}
_MARGIN = 10 * mm


def fa(text):
    """Shape one string for drawing into the PDF.

    Strings containing Arabic-script characters (Persian text, but
    also Persian digits) go through reshape + bidi display ordering;
    pure Latin/digit strings (invoice numbers, plates) pass through
    unchanged.
    """
    text = '' if text is None else str(text)
    if any(
        '\u0600' <= ch <= '\u06ff' or '\ufb50' <= ch <= '\ufdff' or '\ufe70' <= ch <= '\ufeff'
        for ch in text
    ):
        return get_display(arabic_reshaper.reshape(text))
    return text


def _ensure_fonts():
    registered = pdfmetrics.getRegisteredFontNames()
    if _FONT not in registered:
        pdfmetrics.registerFont(TTFont(_FONT, str(_FONT_DIR / 'Vazirmatn-Regular.ttf')))
    if _FONT_BOLD not in registered:
        pdfmetrics.registerFont(TTFont(_FONT_BOLD, str(_FONT_DIR / 'Vazirmatn-Bold.ttf')))
    if hasattr(pdfmetrics, 'registerFontFamily'):
        try:
            pdfmetrics.registerFontFamily(
                _FONT, normal=_FONT, bold=_FONT_BOLD, italic=_FONT, boldItalic=_FONT_BOLD
            )
        except Exception:  # family mapping is a nicety, explicit names still work
            logger.debug('registerFontFamily failed', exc_info=True)


def _styles(page_width):
    small_page = page_width < 120 * mm
    base = 8 if small_page else 9
    return {
        'shop': ParagraphStyle(
            'inv-shop', fontName=_FONT_BOLD, fontSize=15 if small_page else 17,
            leading=24, alignment=TA_CENTER,
        ),
        'center': ParagraphStyle(
            'inv-center', fontName=_FONT, fontSize=base, leading=base * 1.9,
            alignment=TA_CENTER, textColor=colors.HexColor('#444444'),
        ),
        'meta': ParagraphStyle(
            'inv-meta', fontName=_FONT, fontSize=base, leading=base * 1.9,
            alignment=TA_RIGHT,
        ),
        'cell': ParagraphStyle(
            'inv-cell', fontName=_FONT, fontSize=base, leading=base * 1.8,
            alignment=TA_RIGHT,
        ),
        'cell_center': ParagraphStyle(
            'inv-cell-center', fontName=_FONT, fontSize=base, leading=base * 1.8,
            alignment=TA_CENTER,
        ),
        'cell_head': ParagraphStyle(
            'inv-cell-head', fontName=_FONT_BOLD, fontSize=base, leading=base * 1.8,
            alignment=TA_CENTER,
        ),
        'total_label': ParagraphStyle(
            'inv-total-label', fontName=_FONT, fontSize=base, leading=base * 1.9,
            alignment=TA_RIGHT,
        ),
        'total_value': ParagraphStyle(
            'inv-total-value', fontName=_FONT, fontSize=base, leading=base * 1.9,
            alignment=TA_LEFT,
        ),
        'total_label_bold': ParagraphStyle(
            'inv-total-label-bold', fontName=_FONT_BOLD, fontSize=base + 1,
            leading=(base + 1) * 1.9, alignment=TA_RIGHT,
        ),
        'total_value_bold': ParagraphStyle(
            'inv-total-value-bold', fontName=_FONT_BOLD, fontSize=base + 1,
            leading=(base + 1) * 1.9, alignment=TA_LEFT,
        ),
        'footer': ParagraphStyle(
            'inv-footer', fontName=_FONT, fontSize=base - 1, leading=(base - 1) * 1.9,
            alignment=TA_CENTER, textColor=colors.HexColor('#555555'),
        ),
    }


def _p(text, style):
    return Paragraph(escape(fa(text)), style)


def _money(value):
    """Persian-digit money string, unshaped — _p() applies fa() to it."""
    return bale_customers._fa_money(value)


def _items_table(invoice, styles, available_width):
    """Items table in visual RTL order.

    Reportlab lays columns out left-to-right, so the row lists are
    built reversed: [line total, unit price, quantity, title, row #]
    puts the row number at the right edge, as on the printed invoice.
    Unit price is main + extra per unit, so unit × quantity always
    equals the line total — the same totals logic as the summary.
    """
    fractions = [0.19, 0.17, 0.11, 0.45, 0.08]
    widths = [available_width * fraction for fraction in fractions]
    header = [
        _p('جمع', styles['cell_head']),
        _p('قیمت واحد', styles['cell_head']),
        _p('تعداد', styles['cell_head']),
        _p('عنوان خدمت', styles['cell_head']),
        _p('ردیف', styles['cell_head']),
    ]
    rows = [header]
    items = []
    try:
        items = list(invoice.items.all())
    except Exception:  # an invoice object without the relation still renders
        logger.debug('invoice %s: items relation unavailable', getattr(invoice, 'pk', None))
    for index, item in enumerate(items, start=1):
        unit_price = Decimal(item.main_price or 0) + Decimal(item.extra_price or 0)
        rows.append([
            _p(_money(item.line_total), styles['cell_center']),
            _p(_money(unit_price), styles['cell_center']),
            _p(bale_customers._fa(item.quantity), styles['cell_center']),
            _p(item.service_title, styles['cell']),
            _p(bale_customers._fa(index), styles['cell_center']),
        ])
    table = Table(rows, colWidths=widths, repeatRows=1, hAlign='CENTER')
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e8e8e8')),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#bbbbbb')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
    ]))
    return table


def _totals_table(invoice, styles, available_width):
    """Totals rows as [value | label] so the label sits at the right."""
    rows = []

    def add(label, value, bold=False):
        rows.append([
            _p(_money(value), styles['total_value_bold' if bold else 'total_value']),
            _p(label, styles['total_label_bold' if bold else 'total_label']),
        ])

    add('جمع اقلام', invoice.total_amount)
    if invoice.discount:
        add('تخفیف', invoice.discount)
    if invoice.tax:
        # Same tax computation as the text summary.
        tax_amount = (Decimal(invoice.total_amount or 0) * Decimal(invoice.tax)) / Decimal(100)
        add('مالیات', tax_amount)
    add('جمع کل', invoice.final_amount, bold=True)
    table = Table(
        rows,
        colWidths=[available_width * 0.35, available_width * 0.65],
        hAlign='CENTER',
    )
    table.setStyle(TableStyle([
        ('LINEABOVE', (0, -1), (-1, -1), 0.8, colors.HexColor('#333333')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 2),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
    ]))
    return table


def build_invoice_pdf(invoice):
    """Render ``invoice`` as a PDF document; returns the file bytes."""
    _ensure_fonts()
    profile = BusinessProfile.load()
    page_size = _PAGE_SIZES.get(getattr(invoice, 'paper_size', None) or 'a5', A5)
    page_width, _page_height = page_size
    available_width = page_width - 2 * _MARGIN
    styles = _styles(page_width)

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=page_size,
        leftMargin=_MARGIN, rightMargin=_MARGIN,
        topMargin=_MARGIN, bottomMargin=_MARGIN,
        title=f'Invoice {invoice.invoice_number}',
        author=profile.name or '',
    )
    story = []

    # Header: shop identity, mirroring the print view's header lines.
    story.append(_p(profile.name, styles['shop']))
    if profile.subtitle:
        story.append(_p(profile.subtitle, styles['center']))
    for value in (profile.phone, profile.mobile, profile.address):
        if value:
            story.append(_p(value, styles['center']))
    story.append(Spacer(1, 3 * mm))
    story.append(HRFlowable(width='100%', thickness=0.6, color=colors.HexColor('#999999')))
    story.append(Spacer(1, 2 * mm))

    # Meta lines.
    story.append(_p(f'شماره فاکتور: {invoice.invoice_number}', styles['meta']))
    story.append(_p(f'تاریخ صدور: {bale_customers._jalali_date(invoice.date)}', styles['meta']))
    customer = getattr(invoice, 'customer', None)
    if customer is not None:
        story.append(_p(f'مشتری: {customer.name}', styles['meta']))
    vehicle_parts = []
    vehicle_name = ' '.join(
        part for part in (invoice.vehicle_type, invoice.vehicle_model, invoice.vehicle_year) if part
    )
    if vehicle_name:
        vehicle_parts.append(f'خودرو: {vehicle_name}')
    if invoice.vehicle_plate:
        vehicle_parts.append(f'پلاک: {invoice.vehicle_plate}')
    if vehicle_parts:
        story.append(_p(' — '.join(vehicle_parts), styles['meta']))
    story.append(Spacer(1, 3 * mm))

    story.append(_items_table(invoice, styles, available_width))
    story.append(Spacer(1, 3 * mm))
    story.append(_totals_table(invoice, styles, available_width))
    story.append(Spacer(1, 3 * mm))

    # Payment status, mirroring the summary's status line.
    status_line = f'وضعیت: {invoice.get_status_display()}'
    if invoice.status == 'paid' and invoice.paid_at:
        status_line += f' — تاریخ پرداخت: {bale_customers._jalali_date(invoice.paid_at)}'
    story.append(_p(status_line, styles['meta']))

    if profile.footer_text:
        story.append(Spacer(1, 5 * mm))
        story.append(HRFlowable(width='100%', thickness=0.4, color=colors.HexColor('#bbbbbb')))
        story.append(Spacer(1, 2 * mm))
        story.append(_p(profile.footer_text, styles['footer']))

    doc.build(story)
    return buffer.getvalue()

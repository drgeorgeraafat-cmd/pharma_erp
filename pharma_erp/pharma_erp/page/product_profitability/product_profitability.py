"""Registered T4 Desk outputs. Every route recalculates under fresh authorization."""

import json
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import frappe
from jinja2 import Environment
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from werkzeug.wrappers import Response

from ...reporting_foundation.t4_access_policy import T4AccessDenied
from ...reporting_foundation.t4_live_report import BRANCH, COMPANY, calculate, filter_options


FILTER_LABELS = dict(company='الشركة', branch='الفرع', from_date='من تاريخ', to_date='إلى تاريخ',
                     warehouse='المخزن', item='كود الصنف', item_group='مجموعة الأصناف', search='البحث عن صنف')
STATE_LABELS = dict(complete='مطابق', empty='لا توجد نتائج في النطاق المحدد', incomplete='النتائج غير مكتملة')


def display(value, kind):
    if value is None:
        return '—'
    if kind == 'text':
        return value
    if kind == 'quantity':
        return f'{Decimal(value):,.6f}'.rstrip('0').rstrip('.')
    return f'{Decimal(value):,.2f}' + ('%' if kind == 'percent' else ' EGP')


def print_document(report):
    template = Path(__file__).with_name('product_profitability_print.jinja').read_text(encoding='utf-8')
    return Environment(autoescape=True).from_string(template).render(
        report=report, labels=FILTER_LABELS, state=STATE_LABELS[report['status']], display=display)


def excel_cell(sheet, row, col, value, kind='text'):
    cell = sheet.cell(row, col)
    if value is None or kind == 'text':
        cell.value = '—' if value is None else str(value)
        cell.data_type = 's'  # Item names/codes and search terms must not become formulas.
    elif kind == 'percent':
        cell.value = Decimal(value) / 100
        cell.number_format = '0.00%;[Red]-0.00%;0.00%'
    elif kind == 'quantity':
        cell.value = Decimal(value)
        cell.number_format = '#,##0.######'
    else:
        cell.value = Decimal(value)
        cell.number_format = '#,##0.00 "EGP";[Red]-#,##0.00 "EGP";0.00 "EGP"'
    cell.alignment = Alignment(horizontal='right')
    return cell


def worksheet(sheet, headings, widths):
    sheet.sheet_view.rightToLeft = True
    sheet.freeze_panes = 'A2'
    for n, (name, width) in enumerate(zip(headings, widths), 1):
        cell = excel_cell(sheet, 1, n, name)
        cell.font = Font(color='FFFFFF', bold=True)
        cell.fill = PatternFill('solid', fgColor='164B46')
        sheet.column_dimensions[cell.column_letter].width = width


def workbook_bytes(report):
    book = Workbook()
    summary = book.active
    summary.title = 'الملخص'
    worksheet(summary, ('البيان', 'القيمة'), (32, 62))
    pairs = [('التقرير', report['title']), ('الحالة', STATE_LABELS[report['status']]), ('العملة', report['currency'])]
    pairs.extend((FILTER_LABELS[key], value) for key, value in report['filters'].items())
    pairs.extend(('ملاحظة', message) for message in report['notes'])
    for n, (label, value) in enumerate(pairs, 2):
        excel_cell(summary, n, 1, label)
        excel_cell(summary, n, 2, value)
    for n, (key, label, kind) in enumerate(report['metrics'], len(pairs) + 3):
        excel_cell(summary, n, 1, label)
        excel_cell(summary, n, 2, report['summary'][key], kind)

    detail = book.create_sheet('تفاصيل المنتجات')
    columns = report['columns']
    widths = {'item_code': 18, 'item_name': 36, 'item_group': 24, 'warehouse': 24}
    worksheet(detail, [label for _, label, _ in columns], [widths.get(key, 20) for key, _, _ in columns])
    for i, row in enumerate(report['details'], 2):
        for j, (key, _, kind) in enumerate(columns, 1):
            excel_cell(detail, i, j, row[key], kind)
    detail.auto_filter.ref = detail.dimensions
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def report_response(filters, mode):
    headers = {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'}
    try:
        raw = json.loads(filters) if isinstance(filters, str) and len(filters) <= 2200 else filters
        report = calculate(raw, mode)
    except (T4AccessDenied, frappe.PermissionError, frappe.DoesNotExistError):
        return Response(json.dumps({'error': 'غير مسموح بعرض هذا النطاق أو نوع الإخراج.'}),
                        status=403, mimetype='application/json', headers=headers)
    except (ValueError, frappe.ValidationError):
        return Response(json.dumps({'error': 'تعذر تجهيز التقرير. تحقق من الفلاتر وضيّق نطاق التاريخ.'}),
                        status=422, mimetype='application/json', headers=headers)
    if mode == 'print':
        headers['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
        return Response(print_document(report), content_type='text/html; charset=utf-8', headers=headers)
    if mode == 'export':
        headers['Content-Disposition'] = 'attachment; filename="product-profitability-egp.xlsx"'
        return Response(workbook_bytes(report), mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                        headers=headers)
    return Response(json.dumps(report, ensure_ascii=False), mimetype='application/json', headers=headers)


@frappe.whitelist(methods=['GET'])
def screen(filters):
    return report_response(filters, 'screen')


@frappe.whitelist(methods=['GET'])
def suggest_filters(field, text='', company=COMPANY, branch=BRANCH):
    try:
        options = filter_options(field, text, company, branch)
    except (T4AccessDenied, frappe.PermissionError, frappe.DoesNotExistError):
        return Response(status=403, headers={'Cache-Control': 'private, no-store'})
    except (ValueError, frappe.ValidationError):
        return Response(status=422, headers={'Cache-Control': 'private, no-store'})
    return Response(json.dumps(options, ensure_ascii=False), mimetype='application/json',
                    headers={'Cache-Control': 'private, no-store'})


@frappe.whitelist(methods=['GET'])
def print_view(filters):
    return report_response(filters, 'print')


@frappe.whitelist(methods=['GET'])
def export_xlsx(filters):
    return report_response(filters, 'export')

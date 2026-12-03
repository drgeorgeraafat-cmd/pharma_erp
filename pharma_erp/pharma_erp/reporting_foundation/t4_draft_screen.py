"""EC-R1 T4 Step 4H — source-only, unregistered draft screen projection.

This module is NOT an authentication method, financial computation, Frappe
whitelisted API, Report, Page, SQL extractor, Desk entry point, or permission
certificate. Only trusted internal code may pass T4Preview objects produced
AFTER exact-ID completeness and live document-level authorization. Untrusted
clients MUST NEVER supply T4Preview, filters, diagnostics, or monetary inputs.

The draft intentionally has no data-fetch action, Export, Print, multi-branch,
warehouse, or legacy entitlement. It cannot be linked from Desk before a later
explicit design/security acceptance and a separately approved registration.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
import re

from .t4_access_policy import T4AccessDenied
from .t4_report_presentation import T4Preview, PreviewMeasure

_ALLOWED_SCOPE_KEYS = ('company', 'branch', 'from_date', 'to_date')
_ALLOWED_MEASURES = (
    ('product_gross_profit', 'Product Gross Profit'),
    ('return_fee_income', 'Return-Fee Income (Signed)'),
    ('combined_financial_impact', 'Combined Financial Impact'),
)
# Display labels only. Canonical finance measure identities remain unchanged.
_DISPLAY_LABELS = {
    'product_gross_profit': 'أرباح المنتجات',
    'return_fee_income': 'رسوم المرتجعات',
    'combined_financial_impact': 'إجمالي الأثر المالي',
}
_DISPLAY_NOTES = {
    'product_gross_profit': 'ربح المنتجات بعد التحقق من تكلفة البضاعة وحركات المخزون.',
    'return_fee_income': 'خصم من المبلغ المسترد للعميل: موجب عند احتفاظ الصيدلية بالرسم، وسالب عند رده.',
    'combined_financial_impact': 'ناتج جمع البندين بإشارتهما الصحيحة؛ ليس صافي ربح الصيدلية.',
}

_ALLOWED_STATES = {
    'product_gross_profit': {'Verified Supplied Rows', 'Incomplete / Not reliable'},
    'return_fee_income': {'Reconciled Supplied Rows', 'Reconciliation / Coverage Pending'},
    'combined_financial_impact': {'Verified Supplied Rows', 'WITHHELD — Incomplete'},
}
_GOOD_STATES = {
    'product_gross_profit': 'Verified Supplied Rows',
    'return_fee_income': 'Reconciled Supplied Rows',
    'combined_financial_impact': 'Verified Supplied Rows',
}
_AMOUNT_PATTERN = re.compile(r'-?(?:0|[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)\.\d{2}\Z')
_ALLOWED_DIAGNOSTICS = frozenset({
    'invoice_count', 'invoice_item_count', 'stock_line_count',
    'unverified_stock_line_count', 'unverified_stock_sales_signed',
    'fee_voucher_discrepancy_count', 'excluded_nonstock_service_sales_signed',
    'unusual_historical_fee_count', 'source_sle_count',
    'source_cogs_gl_count', 'source_fee_gl_count',
})
_COUNT_DIAGNOSTICS = _ALLOWED_DIAGNOSTICS - {
    'unverified_stock_sales_signed', 'excluded_nonstock_service_sales_signed',
}


@dataclass(frozen=True)
class DraftFilter:
    key: str
    label: str
    value: str
    editable: bool = False


@dataclass(frozen=True)
class DraftCard:
    key: str
    label: str
    value: str | None
    state: str
    note: str


@dataclass(frozen=True)
class T4DraftScreen:
    title: str
    filters: tuple[DraftFilter, ...]
    cards: tuple[DraftCard, ...]
    diagnostics: tuple[tuple[str, str], ...]
    warnings: tuple[str, ...]
    coverage_status: str
    disclaimer: str
    mode: str = 'source-only-unregistered'
    report_registered: bool = False
    final_acceptance: bool = False
    export_enabled: bool = False
    print_enabled: bool = False
    refresh_enabled: bool = False


def _deny(reason: str) -> None:
    raise T4AccessDenied('T4 draft screen: ' + reason)


def _text(value: object, label: str, limit: int = 800) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or '\x00' in value:
        _deny('invalid ' + label)
    return value


def _amount(value: object) -> Decimal:
    if not isinstance(value, str) or _AMOUNT_PATTERN.fullmatch(value) is None:
        _deny('invalid amount format')
    try:
        result = Decimal(value.replace(',', ''))
    except (ValueError, InvalidOperation) as exc:
        raise T4AccessDenied('invalid draft amount') from exc
    if not result.is_finite():
        _deny('nonfinite amount')
    return result


def _safe_date(value: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        _deny('malformed date filter')
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise T4AccessDenied('invalid date filter') from exc


def build_t4_unregistered_draft_screen(*, preview: T4Preview) -> T4DraftScreen:
    """Pure projection of a *previously authorized* internal summary.

    This function checks only its display contract. It never checks live Frappe
    permissions and CANNOT be used as a browser endpoint or auth credential.
    """
    if type(preview) is not T4Preview:
        _deny('expected internal preview model')
    if preview.report_registered is not False or preview.final_acceptance is not False:
        _deny('registered or approved report inputs forbidden')
    if preview.output_mode != 'screen-only (not enabled)':
        _deny('unexpected output mode')
    _text(preview.disclaimer, 'disclaimer')
    _text(preview.title, 'title')
    if (not isinstance(preview.scope, tuple) or len(preview.scope) != 4
            or any(not isinstance(x, tuple) or len(x) != 2 for x in preview.scope)):
        _deny('malformed scope')
    if tuple(key for key, _ in preview.scope) != _ALLOWED_SCOPE_KEYS:
        _deny('scope keys missing, repeated or reordered')
    scope = {key: _text(value, key, 120) for key, value in preview.scope}
    # R1 branch choice is explicitly limited; neither legacy nor all-branch
    # becomes accessible by selecting a forged draft filter.
    if scope['company'] != 'Cure' or scope['branch'] != 'Main Branch':
        _deny('company/branch outside approved draft layout')
    start, end = _safe_date(scope['from_date']), _safe_date(scope['to_date'])
    if start > end or (end - start).days > 366:
        _deny('invalid date window')
    if not isinstance(preview.measures, tuple) or len(preview.measures) != 3:
        _deny('missing report measures')
    if [(m.key, m.label) for m in preview.measures if type(m) is PreviewMeasure] != list(_ALLOWED_MEASURES):
        _deny('incorrect financial measure identity or order')
    if not isinstance(preview.diagnostics, tuple) or not preview.diagnostics:
        _deny('missing diagnostics')
    diagnostics: dict[str, str] = {}
    for entry in preview.diagnostics:
        if not isinstance(entry, tuple) or len(entry) != 2:
            _deny('malformed diagnostic')
        key, value = entry
        if key not in _ALLOWED_DIAGNOSTICS or key in diagnostics:
            _deny('unknown or duplicate diagnostic key')
        _text(value, 'diagnostic value', 80)
        if key in _COUNT_DIAGNOSTICS:
            if not re.fullmatch(r'(0|[1-9]\d*)', value):
                _deny('invalid diagnostic count')
        else:
            _amount(value)
        diagnostics[key] = value
    if set(diagnostics) != _ALLOWED_DIAGNOSTICS:
        _deny('incomplete diagnostics')

    cards: list[DraftCard] = []
    for m in preview.measures:
        if type(m) is not PreviewMeasure or m.state not in _ALLOWED_STATES[m.key]:
            _deny('unrecognized display state')
        _text(m.note, 'measure note')
        is_verified = m.state == _GOOD_STATES[m.key]
        if is_verified and m.value is None:
            _deny('verified measure without amount')
        if m.key != 'return_fee_income' and not is_verified and m.value is not None:
            _deny('unverified GP or combined value leaked')
        if m.value is not None:
            _amount(m.value)
        # Fee preview may carry a provisional signed figure. The draft view
        # never displays that unreconciled numeric amount.
        display_value = m.value if is_verified else None
        cards.append(DraftCard(m.key, _DISPLAY_LABELS[m.key], display_value, m.state, _DISPLAY_NOTES[m.key]))
    if int(diagnostics['unverified_stock_line_count']) and cards[0].value is not None:
        _deny('missing cost despite verified product GP')
    if int(diagnostics['fee_voucher_discrepancy_count']) and cards[1].value is not None:
        _deny('unreconciled fee despite reconciled label')
    if cards[2].value is not None:
        if cards[0].value is None or cards[1].value is None:
            _deny('combined impact without complete components')
        if _amount(cards[0].value) + _amount(cards[1].value) != _amount(cards[2].value):
            _deny('combined impact disagrees with shown components')

    if not isinstance(preview.warnings, tuple) or not preview.warnings:
        _deny('missing warning messages')
    warnings = tuple(_text(w, 'warning') for w in preview.warnings)
    if not any('NOT a registered' in w for w in warnings):
        _deny('missing source-only warning')
    if cards[2].value is None and not any('incomplete' in w.lower() or 'no submitted' in w.lower() for w in warnings):
        _deny('missing incomplete-data warning')
    filters = (
        DraftFilter('company', 'Company / الشركة', scope['company']),
        DraftFilter('branch', 'Branch / الفرع', scope['branch']),
        DraftFilter('from_date', 'From / من', scope['from_date']),
        DraftFilter('to_date', 'To / إلى', scope['to_date']),
    )
    return T4DraftScreen(
        title='تقرير الأرباح',
        filters=filters,
        cards=tuple(cards),
        diagnostics=tuple((k, diagnostics[k]) for k, _ in preview.diagnostics),
        warnings=warnings,
        coverage_status='Complete supplied rows — NOT approved' if cards[2].value is not None else 'Incomplete / Not reliable',
        disclaimer='إجمالي الأثر المالي ليس صافي ربح الصيدلية. معاينة فقط، وليست تقريرًا مسجلًا؛ الطباعة والتصدير والتحديث معطّلة.',
    )

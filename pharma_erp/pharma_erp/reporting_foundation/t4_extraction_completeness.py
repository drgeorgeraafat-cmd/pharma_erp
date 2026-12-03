"""EC-R1 T4 Step 4D: internal exact-ID extraction-completeness contract.

SOURCE ONLY.  Not a Frappe report, database extractor, authorization grant,
whitelisted API, user-facing preview or financial approval. No I/O or DB calls.

A future trusted server runner must independently select canonical in-scope
Sales Invoice header IDs, ALL submitted child item IDs, directly linked SLE
IDs, and invoice-linked COGS/Return-Fee GL IDs in the SAME read-only SQL
snapshot used to obtain the detailed rows. Construct T4ExpectedSourceIds only
from these independently queried canonical SQL manifests, NEVER from detailed
rows, a browser/client request, an untrusted report filter, or a restricted
user's visible subset. Compare BEFORE passing the complete source collections
through the existing session/record scope gate and financial adapter.

This pure identity check DOES NOT validate monetary columns, source-account
selection, company/branch ownership, real login, or completeness of the SQL
that populated the *expected* manifests; those remain independent gates.
Denied records MUST cause the whole trusted transaction to fail closed:
never silently drop a denied invoice or change Employee permissions.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .t4_access_policy import T4AccessDenied


@dataclass(frozen=True)
class T4ExpectedSourceIds:
    """Independent, immutable canonical IDs obtained by the trusted SQL runner."""

    invoice_names: tuple[str, ...]
    item_keys: tuple[tuple[str, str], ...]
    sle_ids: tuple[str, ...]
    cogs_gl_ids: tuple[str, ...]
    fee_gl_ids: tuple[str, ...]


@dataclass(frozen=True)
class T4ExtractionCounts:
    """In-process diagnostic counts only; NOT authorization/SQL/finance proof."""

    invoices: int
    items: int
    sle: int
    cogs_gl: int
    fee_gl: int


def _deny(message: str) -> None:
    raise T4AccessDenied('T4 completeness: ' + message)


def _id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        _deny('missing or malformed ' + label)
    return value


def _tuple(value: Any, label: str) -> tuple:
    if not isinstance(value, tuple):
        _deny(label + ' must be an independently materialized tuple')
    return value


def _unique_names(value: Any, label: str) -> set[str]:
    items = _tuple(value, label)
    if len(items) > 2000:
        _deny('excessive ' + label)
    ids = [_id(x, label) for x in items]
    if len(set(ids)) != len(ids):
        _deny('duplicated ' + label)
    return set(ids)


def _unique_keys(value: Any) -> set[tuple[str, str]]:
    items = _tuple(value, 'canonical invoice item IDs')
    if len(items) > 500:
        _deny('excessive invoice item IDs')
    result = []
    for item in items:
        if not isinstance(item, tuple) or len(item) != 2:
            _deny('malformed canonical invoice item key')
        result.append((_id(item[0], 'item invoice'), _id(item[1], 'item ID')))
    if len(set(result)) != len(result):
        _deny('duplicated canonical invoice item IDs')
    return set(result)


def _rows(value: Any, label: str) -> tuple[Mapping[str, Any], ...]:
    rows = _tuple(value, label)
    if len(rows) > 2000 or any(not isinstance(x, Mapping) for x in rows):
        _deny('malformed or excessive ' + label)
    return rows


def _field(row: Mapping[str, Any], key: str) -> str:
    return _id(row.get(key), key)


def _checked_name_rows(rows: tuple[Mapping[str, Any], ...], key: str, label: str) -> set[str]:
    names = [_field(row, key) for row in rows]
    if len(names) != len(set(names)):
        _deny('duplicate ' + label + ' source IDs')
    return set(names)


def _same(expected: set[Any], actual: set[Any], label: str) -> None:
    if expected != actual:
        _deny('missing or extra ' + label + ' IDs')


def verify_t4_extraction_completeness(
    *,
    expected: T4ExpectedSourceIds,
    invoice_rows: tuple[Mapping[str, Any], ...],
    sle_rows: tuple[Mapping[str, Any], ...],
    cogs_gl_rows: tuple[Mapping[str, Any], ...],
    fee_gl_rows: tuple[Mapping[str, Any], ...],
) -> T4ExtractionCounts:
    """Fail closed on truncated, swapped, orphaned or duplicate SQL identities.

    Important: independently collected canonical IDs are trusted *inputs*, not
    something this function independently extracts or certifies. Never expose
    this API to browsers, and never accept `expected` from client-controlled
    data. Financial computation still requires the live T4 permission gate.
    """
    if type(expected) is not T4ExpectedSourceIds:
        _deny('missing trusted canonical SQL manifest')
    names = _unique_names(expected.invoice_names, 'invoice header IDs')
    keys = _unique_keys(expected.item_keys)
    sle_names = _unique_names(expected.sle_ids, 'stock ledger IDs')
    cogs_names = _unique_names(expected.cogs_gl_ids, 'COGS GL IDs')
    fee_names = _unique_names(expected.fee_gl_ids, 'Return-Fee GL IDs')
    if cogs_names & fee_names:
        _deny('same GL ID found in both income and cost manifests')
    if not names or not keys:
        _deny('no complete submitted invoice population to attest')
    if len(keys) > 500 or sum(len(x) for x in (sle_names, cogs_names, fee_names)) > 2000:
        _deny('source preview limit exceeded')
    if {invoice for invoice, _ in keys} != names:
        _deny('header with missing items or item with missing header')

    items = _rows(invoice_rows, 'invoice item rows')
    sle = _rows(sle_rows, 'stock ledger rows')
    cogs = _rows(cogs_gl_rows, 'COGS GL rows')
    fees = _rows(fee_gl_rows, 'Return-Fee GL rows')
    actual_keys = [(_field(row, 'invoice'), _field(row, 'line_id')) for row in items]
    if len(actual_keys) != len(set(actual_keys)):
        _deny('duplicate invoice item rows')
    _same(keys, set(actual_keys), 'invoice item')
    # Invoice header completeness cannot be proven from line counts alone.
    # The independent manifest must include every selected invoice header.
    _same(names, {invoice for invoice, _ in actual_keys}, 'invoice header')

    _same(sle_names, _checked_name_rows(sle, 'sle_id', 'stock ledger'), 'stock ledger')
    _same(cogs_names, _checked_name_rows(cogs, 'gl_id', 'COGS GL'), 'COGS GL')
    _same(fee_names, _checked_name_rows(fees, 'gl_id', 'Return-Fee GL'), 'Return-Fee GL')
    if {row['gl_id'] for row in cogs} & {row['gl_id'] for row in fees}:
        _deny('duplicate GL source ID across accounts')

    for row in sle:
        if _field(row, 'voucher_type') != 'Sales Invoice':
            _deny('non-invoice stock voucher')
        inv = _field(row, 'voucher_no')
        line = _field(row, 'voucher_detail_no')
        if (inv, line) not in keys:
            _deny('stock movement not connected to complete invoice population')
    for rows in (cogs, fees):
        for row in rows:
            if _field(row, 'voucher_type') != 'Sales Invoice':
                _deny('non-invoice GL voucher')
            if _field(row, 'voucher_no') not in names:
                _deny('orphaned GL voucher')
    return T4ExtractionCounts(len(names), len(keys), len(sle_names), len(cogs_names), len(fee_names))

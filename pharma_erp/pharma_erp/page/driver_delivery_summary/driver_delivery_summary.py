"""Authenticated read-only routes for the operational delivery report."""

from datetime import datetime
import json

import frappe
import frappe.permissions
from frappe import _
from werkzeug.wrappers import Response

from ...branch_operational_integration import resolve_role_context
from ...driver_delivery_summary import TIMEZONE, get_summary, normalize_filters, summary_snapshot
from ...driver_delivery_summary_access import SummaryAccessError, authorize, can_read, report_identity
from ...reporting_foundation.contracts import (
    ColumnSpec, ExecutionMetadata, ReportDefinition, ReportResult, ValidationError,
)
from ...reporting_foundation.exporting import to_xlsx_bytes


HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
MAX_EXPORT_ROWS = 10_000
METRICS = (
    ("unique_orders_with_activity", "Original orders with verified activity"),
    ("unique_dispatched_operations", "Original orders dispatched"),
    ("dispatch_attempts", "Actual dispatch attempts"),
    ("successful_deliveries", "Verified successful deliveries"),
    ("physical_returns", "Verified Attempt returns to pharmacy"),
    ("failed_deliveries", "Failed deliveries"),
    ("cancellations", "Cancellations"),
)
DETAIL_FIELDS = (
    ("event", "Event"), ("at", "Event time"), ("original_invoice", "Original invoice"),
    ("addons", "Add-on invoices"), ("zone", "Zone"), ("shift", "Shift"), ("attempt", "Attempt"),
    ("attempt_number", "Attempt number"), ("departure_at", "Departure"),
    ("delivery_at", "Delivery"), ("return_at", "Returned to pharmacy"),
    ("trip", "Trip"), ("stop", "Stop"), ("reason", "Outcome reason"), ("return_request", "Return request"),
)
EXPORT_DEFINITION = ReportDefinition(
    "driver-delivery-summary", "Driver Delivery Summary", "operational Excel",
    tuple(ColumnSpec(key, label) for key, label in (
        ("section", "Section"), ("label", "Metric"), ("value", "Value"),
        ("driver", "Driver"), *METRICS, *DETAIL_FIELDS,
    )),
    max_date_range_days=92,
    export_row_limit=MAX_EXPORT_ROWS,
)
FILTER_OPTIONS = {
    "driver": ("Employee", "employee_name", "company"),
    "zone": ("Delivery Zone", "zone_name", "branch"),
    "shift": ("Pharmacy Shift Closing", "name", "branch"),
}


def _filters(values):
    if isinstance(values, str) and len(values) <= 3000:
        values = json.loads(values)
    if not isinstance(values, dict) or set(values) - {"company", "branch", "driver", "zone", "shift", "from_date", "to_date"}:
        raise ValueError(_("Invalid delivery report filters."))
    return values


def _scope(values):
    filters = normalize_filters(values, datetime.now(TIMEZONE).date())
    return authorize(frappe, filters, resolve_role_context, operational_only=True)


def _json(value, status=200):
    return Response(frappe.as_json(value), status=status, mimetype="application/json", headers=HEADERS)


def _read(action):
    try:
        return action()
    except (SummaryAccessError, frappe.PermissionError, frappe.DoesNotExistError):
        return _json({"error": _("This delivery report scope or output is unavailable.")}, 403)
    except (ValueError, ValidationError) as error:
        return _json({"error": str(error)}, 422)
    except frappe.ValidationError:
        return _json({"error": _("The requested delivery report scope or filters are unavailable.")}, 422)


@frappe.whitelist(methods=["GET"])
def get_scopes():
    def load():
        report_identity(frappe)
        scopes = []
        for profile in frappe.get_all(
            "Pharmacy Branch Profile", filters={"disabled": 0}, fields=["company", "branch"],
            order_by="company asc, branch asc", limit_page_length=0,
        ):
            try:
                scope = _scope({"company": profile.company, "branch": profile.branch})
            except (SummaryAccessError, ValueError, frappe.PermissionError, frappe.ValidationError,
                    frappe.DoesNotExistError):
                continue
            scopes.append({"company": scope.company, "branch": scope.branch, "export": scope.export})
        return _json(scopes)

    return _read(load)


@frappe.whitelist(methods=["GET"])
def get_options(field, company, branch, text=""):
    def load():
        if field not in FILTER_OPTIONS or not isinstance(text, str) or len(text) > 140:
            raise ValueError(_("Invalid delivery filter search."))
        scope = _scope({"company": company, "branch": branch})
        doctype, label, scope_field = FILTER_OPTIONS[field]
        criteria = {scope_field: getattr(scope, scope_field)}
        if field == "zone":
            criteria["warehouse"] = scope.warehouse
        if field == "shift":
            criteria["company"] = scope.company
        if field == "driver" and scope.employees is not None:
            if not scope.employees:
                return _json([])
            criteria["name"] = ("in", sorted(scope.employees))
        # Use native permission-aware lists and list only selectors the report will accept.
        fields = ["name", label] if label != "name" else ["name"]
        term = text.strip()
        search = [[key, "like", f"%{term}%"] for key in fields] if term else []
        options = frappe.get_list(
            doctype, filters=criteria, or_filters=search, fields=fields,
            order_by="name asc", limit_page_length=30,
        )
        return _json([
            {"value": row.name, "label": row.get(label) or row.name}
            for row in options if can_read(frappe, scope.user, doctype, row.name)
        ])

    return _read(load)


@frappe.whitelist(methods=["GET"])
def screen(filters, offset=0, fingerprint=None, section="details"):
    def load():
        try:
            start = int(str(offset))
        except ValueError:
            raise ValueError(_("Invalid delivery report page.")) from None
        if start < 0:
            raise ValueError(_("Invalid delivery report page."))
        result = get_summary(_filters(filters), offset=start, fingerprint=fingerprint,
                             section=section, operational_only=True)
        return _json(result)

    return _read(load)


def _reference(value):
    return value.get("name") if value else None


def _cell(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def _export_rows(result):
    filters = result["filters"]
    scope_rows = [(key, filters.get(key)) for key in (
        "company", "branch", "warehouse", "from_date", "to_date", "time_zone", "driver", "zone", "shift",
    )]
    summary_rows = [(label, result["kpis"][key]) for key, label in METRICS]
    summary_rows.extend((
        ("Current pending workload", result["outstanding"]["count"]),
        ("As of", result["outstanding"]["as_of"]),
        ("Authorized detail rows", len(result["details"])),
        ("Dispatch success rate (%)", result["success_rate"]["percent"]),
        ("Success rate numerator", result["success_rate"]["numerator"]),
        ("Success rate denominator", result["success_rate"]["denominator"]),
        ("Coverage", "Verified events only. Events overlap. Dispatch is not evidence of customer arrival."),
        ("Historical returns coverage", "Only verified Attempt returns to the pharmacy are counted."),
        ("Driver earnings", "This report does not calculate driver earnings."),
    ))
    rows = [
        {"section": section, "label": _(label), "value": _cell(value)}
        for section, entries in (("Scope", scope_rows), ("Summary", summary_rows))
        for label, value in entries
    ]
    for driver in result["driver_summary"]:
        rows.append({"section": "Driver summary", "driver": driver["driver_name"] or driver["driver"],
                     **{key: driver[key] for key, _ in METRICS}})
    for detail in result["details"]:
        row = {"section": "Detail", "driver": detail["driver"]}
        for key, _label in DETAIL_FIELDS:
            value = detail[key]
            if key == "addons":
                value = ", ".join(_reference(item) for item in value)
            elif key in {"original_invoice", "attempt", "trip", "return_request"}:
                value = _reference(value)
            row[key] = _cell(value)
        rows.append(row)
    return rows


def _workbook(result, fingerprint):
    if not fingerprint or fingerprint != result["fingerprint"]:
        raise ValueError(_("Delivery results changed. Refresh before exporting."))
    if len(result["details"]) > MAX_EXPORT_ROWS:
        raise ValueError(_("The export exceeds 10,000 detail rows. Narrow the date range or filters."))
    rows = _export_rows(result)
    # The shared helper picks visible columns from the first row. Scope and
    # summary rows use the same permitted columns as the detail section.
    rows[0] = dict.fromkeys(column.key for column in EXPORT_DEFINITION.columns) | rows[0]
    report = ReportResult(
        definition=EXPORT_DEFINITION, rows=rows, summary=result["kpis"], totals={},
        metadata=ExecutionMetadata(
            report_id=EXPORT_DEFINITION.report_id, user=frappe.session.user, generated_at=result["outstanding"]["as_of"],
            duration_ms=0, row_count=len(rows), total_rows=len(rows), filter_hash=fingerprint,
            mode="export", page=1, page_size=MAX_EXPORT_ROWS,
        ),
        applied_filters=result["filters"],
    )
    return to_xlsx_bytes(report, sheet_name="Driver Delivery Summary")


@frappe.whitelist(methods=["GET"])
def export_xlsx(filters, fingerprint=None):
    def load():
        result = summary_snapshot(_filters(filters), operational_only=True, require_export=True)
        return Response(
            _workbook(result, fingerprint),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={**HEADERS, "Content-Disposition": 'attachment; filename="driver-delivery-summary.xlsx"'},
        )

    return _read(load)

"""Prospective delivery tariff and evidence. Writes require explicit deployment."""

from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal, InvalidOperation
from html import escape
import json
import os
import re
from uuid import uuid4

import frappe
from frappe import _
from frappe.utils import get_datetime, now_datetime

DEPLOYMENT_ENV = "PHARMA_ERP_A1_ENTITLEMENT_SITE"
CURRENCY = "EGP"
ZONE_FIELDS = (
    "driver_rate_configured", "driver_delivery_rate", "driver_rate_revision",
)
ATTEMPT_FIELDS = (
    "delivery_event_context", "entitlement_root_invoice", "entitlement_status",
    "entitlement_rate", "entitlement_currency", "entitlement_tariff_revision",
    "entitlement_unresolved_reason",
)
REASONS = (
    "Missing Driver Rate", "Missing Zone", "Missing Branch", "Missing Delivery Shift",
    "Missing Driver", "Missing Dispatch Evidence", "Invalid Chronology", "Scope Conflict",
    "Invalid Currency", "Missing Rate Revision",
)
EVENT_FIELDS = (
    "name", "creation", "parent_delivery_invoice", "company", "customer", "customer_address",
    "delivery_zone", "delivery_boy", "delivery_user",
    "departure_time", "attempt_number", "attempt_type", "previous_attempt", "delivery_trip",
    "delivery_trip_stop_row", "trip_stop_sequence", "order_amount_at_departure",
    "prepaid_amount_at_departure", "expected_collection_at_departure", "item_count_at_departure",
)
LIFECYCLE_FIELDS = {
    "attempt_status", "attempt_outcome", "delivered_at", "closed_at", "is_current_attempt",
    "return_started_at", "returned_to_pharmacy_at", "add_on_invoice", "delivery_issue", "issue_reason",
    "add_on_requested", "add_on_request_notes", "delivery_duration_mins", "return_duration_mins",
    "total_attempt_duration_mins",
}
ATTEMPT_TIMESTAMPS = {
    "creation", "departure_time", "return_started_at", "returned_to_pharmacy_at", "delivered_at", "closed_at",
}
ATTEMPT_NUMBERS = {
    "attempt_number", "trip_stop_sequence", "order_amount_at_departure", "prepaid_amount_at_departure",
    "expected_collection_at_departure", "item_count_at_departure", "is_current_attempt", "add_on_requested",
    "delivery_duration_mins", "return_duration_mins", "total_attempt_duration_mins", "entitlement_rate",
}
_RETURN_START_FIELDS = {"attempt_status", "delivery_issue", "issue_reason", "return_started_at"}
_ADD_ON_START_FIELDS = _RETURN_START_FIELDS | {"attempt_outcome", "add_on_requested", "add_on_request_notes"}
_RETURN_CLOSE_FIELDS = {
    "attempt_status", "attempt_outcome", "returned_to_pharmacy_at", "closed_at", "is_current_attempt",
    "return_duration_mins", "total_attempt_duration_mins",
}
_SUCCESS_FIELDS = {
    "attempt_status", "attempt_outcome", "delivered_at", "closed_at", "is_current_attempt",
    "delivery_duration_mins", "total_attempt_duration_mins",
}
_ATTEMPT_WRITE_FIELDS = {
    "full_return_start": _RETURN_START_FIELDS,
    "full_return_close": _RETURN_CLOSE_FIELDS | {"delivery_issue", "issue_reason"},
    "add_on_start": _ADD_ON_START_FIELDS,
    "add_on_cancel": _ADD_ON_START_FIELDS,
    "add_on_close": _RETURN_CLOSE_FIELDS,
    "add_on_link": {"add_on_invoice"},
    "success": _SUCCESS_FIELDS,
    "legacy_success": _SUCCESS_FIELDS,
}
CONTEXT_KEYS = {"v", "company", "employee", "zone", "branch", "delivery_shift", "origin"}
ACTIVE_STATES = {"Out for Delivery", "Returning to Pharmacy"}
RATE_LIMIT = Decimal("9999999999999999999.99")  # MariaDB DECIMAL(21,2).
_AUTHORITY = ContextVar("delivery_entitlement_writer", default=None)

COLUMN_SQL = """
    SELECT TABLE_NAME AS table_name, COLUMN_NAME AS fieldname, DATA_TYPE AS data_type,
           IS_NULLABLE AS nullable, COLUMN_DEFAULT AS default_value,
           NUMERIC_PRECISION AS precision_value, NUMERIC_SCALE AS scale_value,
           CHARACTER_MAXIMUM_LENGTH AS length_value
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA=DATABASE()
      AND TABLE_NAME IN ('tabDelivery Attempt','tabDelivery Zone')
      AND COLUMN_NAME IN %(fields)s
"""
INDEX_SQL = """
    SELECT INDEX_NAME AS index_name, COUNT(*) AS key_columns
    FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='tabDelivery Attempt'
    GROUP BY INDEX_NAME
    HAVING COUNT(*)=1 AND MAX(NON_UNIQUE)=0
      AND MAX(COLUMN_NAME)='entitlement_root_invoice'
      AND COUNT(SUB_PART)=0
"""
JSON_CHECK_SQL = """
    SELECT CHECK_CLAUSE AS check_clause
    FROM information_schema.CHECK_CONSTRAINTS
    WHERE CONSTRAINT_SCHEMA=DATABASE() AND TABLE_NAME='tabDelivery Attempt'
"""
JSON_CHECK_EXPRESSION = re.compile(
    r"\s*json_valid\s*\(\s*(?:`delivery_event_context`|delivery_event_context)\s*\)\s*", re.IGNORECASE,
)


def _column_valid(field, row):
    if field in {"driver_delivery_rate", "entitlement_rate"}:
        return (
            row["data_type"] == "decimal" and row["precision_value"] == 21
            and row["scale_value"] == 2 and row["nullable"] == "NO"
            and row["default_value"] in ("0.00", "0", 0)
        )
    if field == "driver_rate_configured":
        return row["data_type"] == "int" and row["nullable"] == "NO" and row["default_value"] in ("0", 0)
    if field == "delivery_event_context":
        return row["data_type"] == "longtext" and row["nullable"] == "YES" and row["default_value"] in (None, "NULL")
    if field == "entitlement_root_invoice":
        return (
            row["data_type"] == "varchar" and row["nullable"] == "YES"
            and row["default_value"] in (None, "NULL")
            and row["length_value"] == 140
        )
    width = 140 if field in {"entitlement_status", "entitlement_unresolved_reason"} else 64
    return (row["data_type"] == "varchar" and row["nullable"] == "YES"
            and row["default_value"] in (None, "NULL") and row["length_value"] == width)


def storage_ready(db):
    """Check physical storage before referencing any prospective column."""
    expected = {
        **{field: "tabDelivery Zone" for field in ZONE_FIELDS},
        **{field: "tabDelivery Attempt" for field in ATTEMPT_FIELDS},
    }
    columns = db.sql(COLUMN_SQL, {"fields": tuple(expected)}, as_dict=True)
    return (
        {row["fieldname"]: row["table_name"] for row in columns} == expected
        and all(_column_valid(row["fieldname"], row) for row in columns)
        and bool(db.sql(INDEX_SQL, as_dict=True))
        and any(JSON_CHECK_EXPRESSION.fullmatch(row["check_clause"]) for row in db.sql(JSON_CHECK_SQL, as_dict=True))
    )


def deployment_enabled():
    """The default process environment can neither activate the writer nor register RPC."""
    site = os.environ.get(DEPLOYMENT_ENV)
    if not site or site != getattr(frappe.local, "site", None):
        return False
    return all(
        frappe.get_meta(doctype).has_field(field)
        for doctype, fields in (("Delivery Attempt", ATTEMPT_FIELDS), ("Delivery Zone", ZONE_FIELDS))
        for field in fields
    ) and storage_ready(frappe.db)


@contextmanager
def _writer(kind, doc, *, invoice=None):
    token = _AUTHORITY.set((kind, doc, invoice))
    try:
        yield
    finally:
        _AUTHORITY.reset(token)


def _authorized(kind, doc):
    authority = _AUTHORITY.get()
    return authority is not None and authority[0] == kind and authority[1] is doc


def _deny(message):
    frappe.throw(_(message), frappe.PermissionError)


def _revision(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def _rate(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("Enter a valid driver rate in EGP.")
    raw = str(value)
    if len(raw) > 40:
        raise ValueError("Enter a valid driver rate in EGP.")
    try:
        amount = Decimal(raw)
    except InvalidOperation:
        raise ValueError("Enter a valid driver rate in EGP.") from None
    if not amount.is_finite() or amount.is_signed() or amount > RATE_LIMIT or amount.as_tuple().exponent < -2:
        raise ValueError("Enter a nonnegative driver rate supported to two decimal places.")
    amount = amount.quantize(Decimal("0.01"))
    # Frappe's Currency controller serializes through a Python float. Reject
    # values that cannot round-trip to the same stored cent through that path.
    encoded = float(amount)
    if Decimal(str(encoded)) != amount or abs(Decimal(encoded) - amount) >= Decimal("0.005"):
        raise ValueError("The driver rate exceeds exact Currency precision.")
    return amount


def _zone_tariff(zone):
    rows = frappe.db.sql("""
        SELECT name, branch, warehouse, driver_rate_configured,
               CAST(driver_delivery_rate AS CHAR) AS driver_delivery_rate, driver_rate_revision
        FROM `tabDelivery Zone` WHERE name=%s FOR UPDATE
    """, (zone,), as_dict=True)
    return rows[0] if rows else None


def _zone_scope(doc):
    from pharma_erp.pharma_erp.branch_warehouse_foundation import get_branch_profile
    from pharma_erp.pharma_erp.driver_delivery_summary_access import authorize_tariff

    company = get_branch_profile(doc.branch, require_enabled=True).company
    authorize_tariff(frappe, doc, company)
    if frappe.db.get_value("Company", company, "default_currency") != CURRENCY:
        frappe.throw(_("This driver tariff requires an EGP company."))
    return company


def tariff_form_available(doc):
    if doc.is_new() or not deployment_enabled():
        return False
    from pharma_erp.pharma_erp.driver_delivery_summary_access import SummaryAccessError

    try:
        _zone_scope(doc)
    except (SummaryAccessError, frappe.PermissionError, frappe.ValidationError):
        return False
    return True


def configure_tariff(zone, expected_revision, configured, reason, rate=None):
    """Authorized POST after deployment. No commit; Version and Comment join the save."""
    from pharma_erp.pharma_erp.driver_delivery_summary_access import SummaryAccessError

    request = getattr(frappe.local, "request", None)
    if not request or request.method != "POST" or not deployment_enabled():
        _deny("Driver tariff administration is unavailable.")
    if not isinstance(zone, str) or not zone.strip() or len(zone) > 140:
        frappe.throw(_("Choose a valid Delivery Zone."))
    if not isinstance(reason, str) or not (1 <= len(reason.strip()) <= 500):
        frappe.throw(_("Enter a tariff change reason of 1 to 500 characters."))
    if type(configured) not in (str, int, bool) or str(configured).lower() not in ("1", "0", "true", "false"):
        frappe.throw(_("Choose whether the driver rate is configured."))
    configured = str(configured).lower() in ("1", "true")
    if not configured and rate not in (None, ""):
        frappe.throw(_("Clear the proposed rate when removing the tariff."))
    try:
        amount = _rate(rate) if configured else Decimal("0.00")
    except ValueError as exc:
        frappe.throw(_(str(exc)))
    if expected_revision not in (None, "") and not _revision(expected_revision):
        frappe.throw(_("Reload the current driver tariff before editing."))

    if "System Manager" not in frappe.get_roles(frappe.session.user):
        _deny("Driver tariff administration is unavailable.")
    doc = frappe.get_doc("Delivery Zone", zone)
    try:
        _zone_scope(doc)
        locked = _zone_tariff(zone)
        if not locked or (doc.branch, doc.warehouse) != (locked["branch"], locked["warehouse"]):
            frappe.throw(_("The Delivery Zone changed. Reload it before editing."))
        doc = frappe.get_doc("Delivery Zone", zone, for_update=True)
        _zone_scope(doc)
    except SummaryAccessError:
        _deny("Driver tariff administration is unavailable for this scope.")
    previous = locked["driver_rate_revision"] or ""
    if (expected_revision or "") != previous:
        frappe.throw(_("The driver tariff has changed. Reload and review it before saving."))
    before_amount = _rate(locked["driver_delivery_rate"])
    before_configured = bool(locked["driver_rate_configured"])
    if configured == before_configured and amount == before_amount:
        return {"revision": previous, "changed": False}
    revision = uuid4().hex
    doc.update(dict(driver_rate_configured=int(configured), driver_delivery_rate=amount, driver_rate_revision=revision))
    with _writer("tariff", doc):
        doc.save(ignore_permissions=True, ignore_version=False)
    audit = {
        "from": {"configured": before_configured, "rate": str(before_amount), "revision": previous},
        "to": {"configured": configured, "rate": str(amount), "revision": revision},
        "currency": CURRENCY, "actor": frappe.session.user, "at": now_datetime().isoformat(),
        "reason": reason.strip(),
    }
    doc.add_comment("Comment", escape(json.dumps(audit, ensure_ascii=False)))
    return {"revision": revision, "changed": True}


# Conditional registration prevents even a denied live tariff route during source-only preparation.
if os.environ.get(DEPLOYMENT_ENV):
    configure_tariff = frappe.whitelist(methods=["POST"])(configure_tariff)


def _original(invoice):
    return (
        invoice.get("docstatus") == 1 and invoice.get("custom_order_type") == "Home Delivery"
        and not invoice.get("is_return") and not invoice.get("custom_add_on_delivery_invoice")
        and not invoice.get("custom_parent_delivery_invoice")
    )


def _shift(invoice):
    return invoice.get("custom_delivery_shift") or invoice.get("custom_pharmacy_shift")


def _scope_matches(company, branch, zone):
    if zone.get("branch") != branch:
        return False
    from pharma_erp.pharma_erp.branch_operational_integration import resolve_role_context

    try:
        resolve_role_context(
            company=company, requested_branch=branch, submitted_warehouse=zone.get("warehouse"),
            role="Sales",
        )
    except (frappe.ValidationError, frappe.DoesNotExistError):
        return False
    return bool(zone.get("warehouse"))


def _context(invoice, attempt, origin):
    company = invoice.get("company")
    employee = attempt.get("delivery_boy") or None
    zone = attempt.get("delivery_zone") or None
    shift_name = _shift(invoice)
    shift = frappe.db.get_value("Pharmacy Shift Closing", shift_name, ["company", "branch"], as_dict=True) if shift_name else None
    branch = invoice.get("custom_pharmacy_branch") or None
    if not shift or shift.get("company") != company or shift.get("branch") != branch:
        shift_name = None
    return dict(v=1, company=company, employee=employee, zone=zone, branch=branch,
                delivery_shift=shift_name, origin=origin)


ROOT_FIELDS = (
    "name", "company", "docstatus", "is_return", "custom_order_type", "custom_add_on_delivery_invoice",
    "custom_parent_delivery_invoice", "custom_delivery_status", "custom_current_delivery_attempt",
    "custom_delivery_boy", "custom_delivery_zone", "custom_pharmacy_branch",
    "custom_delivery_shift", "custom_pharmacy_shift",
)


def _locked_root(name):
    return frappe.db.get_value("Sales Invoice", name, ROOT_FIELDS, as_dict=True, for_update=True)


def insert_attempt(invoice, attempt, origin):
    """Capture dispatch evidence only in the already shift-locked workflow."""
    if not deployment_enabled():
        _deny("Prospective driver entitlement is not enabled for this site.")
    if not _original(invoice) or origin not in ("Dispatch", "Compatibility"):
        _deny("Only an original Home Delivery invoice can record a delivery attempt.")
    # Trip start holds the shift and trip locks. Take the same original row
    # lock here also; individual dispatch callers already own it.
    locked = _locked_root(invoice.name)
    expected_status = "Ready for Delivery" if origin == "Dispatch" else "Out for Delivery"
    if not locked or not _original(locked) or locked["custom_delivery_status"] != expected_status or any(
        (locked.get(field) or None) != (invoice.get(field) or None) for field in (
            "company", "custom_delivery_boy", "custom_delivery_zone", "custom_pharmacy_branch",
            "custom_delivery_shift", "custom_pharmacy_shift", "custom_current_delivery_attempt",
        )
    ):
        frappe.throw(_("The original delivery order changed before dispatch."))
    context = _context(locked, attempt, origin)
    if origin == "Compatibility":
        # Observation at recovery is not evidence of the historical departure.
        context.update(employee=None, zone=None, branch=None, delivery_shift=None)
    if context["zone"]:
        frappe.db.get_value("Delivery Zone", context["zone"], "name", for_update=True)
    attempt.set("delivery_event_context", context)
    with _writer("dispatch", attempt):
        return attempt.insert(ignore_permissions=True)


def decode_context(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if (
        isinstance(value, dict) and set(value) == CONTEXT_KEYS and type(value["v"]) is int and value["v"] == 1
        and value["origin"] in ("Dispatch", "Compatibility")
        and all(value[k] is None or isinstance(value[k], str) for k in CONTEXT_KEYS - {"v", "origin"})
    ):
        return value
    return None


def _success_seal(context, current, tariff, currency, departure):
    """Select one coherent prospective result. Read-only derivation from locked evidence."""
    revision = tariff.get("driver_rate_revision") if tariff else None
    reason, amount = None, Decimal("0.00")
    if not context or context["origin"] != "Dispatch":
        reason = "Missing Dispatch Evidence"
    elif not departure:
        reason = "Missing Dispatch Evidence"
    elif not context["employee"]:
        reason = "Missing Driver"
    elif not context["branch"]:
        reason = "Missing Branch"
    elif not context["delivery_shift"]:
        reason = "Missing Delivery Shift"
    elif any(context[key] != current[key] for key in CONTEXT_KEYS - {"origin"}):
        reason = "Scope Conflict"
    elif not context["zone"] or not tariff:
        reason = "Missing Zone"
    elif not _scope_matches(context["company"], context["branch"], tariff):
        reason = "Scope Conflict"
    elif currency != CURRENCY:
        reason = "Invalid Currency"
    elif not tariff.get("driver_rate_configured"):
        reason = "Missing Driver Rate"
    elif not _revision(revision):
        reason = "Missing Rate Revision"
    else:
        try:
            amount = _rate(tariff["driver_delivery_rate"])
        except ValueError:
            reason = "Missing Driver Rate"
    return {
        "entitlement_status": "Unresolved" if reason else "Confirmed",
        "entitlement_rate": amount,
        "entitlement_currency": CURRENCY if currency == CURRENCY else "",
        "entitlement_tariff_revision": revision if _revision(revision) else "",
        "entitlement_unresolved_reason": reason or "",
    }


def complete_attempt_evidence(invoice, attempt, clock):
    """Validate the already locked original; lock the attempt and then the dispatch zone."""
    root = _locked_root(invoice.name)
    if not root or not _original(root) or root["custom_delivery_status"] != "Out for Delivery":
        frappe.throw(_("The original order is no longer eligible for delivery. Refresh before continuing."))
    exact = frappe.get_doc("Delivery Attempt", attempt.name, for_update=True)
    context = decode_context(exact.get("delivery_event_context"))
    pointer = root["custom_current_delivery_attempt"]
    if (
        exact.get("parent_delivery_invoice") != invoice.name or exact.get("company") != root["company"]
        or not exact.get("is_current_attempt") or exact.get("attempt_status") != "Out for Delivery"
        or exact.get("delivered_at") or exact.get("entitlement_root_invoice") or exact.get("entitlement_status")
        or (pointer and pointer != exact.name)
    ):
        frappe.throw(_("The current delivery attempt changed. Refresh before continuing."))
    # The locked Sales Invoice serializes known callers. The physical unique
    # key independently rejects a conflicting root claim at persistence.
    if frappe.db.sql("""
        SELECT name FROM `tabDelivery Attempt`
        WHERE parent_delivery_invoice=%s AND name<>%s
          AND (attempt_status='Delivered' OR attempt_outcome='Delivered'
               OR delivered_at IS NOT NULL OR entitlement_root_invoice IS NOT NULL)
        LIMIT 1
    """, (invoice.name, exact.name)):
        frappe.throw(_("This order already has successful delivery evidence. Review it before continuing."))

    tariff = None
    currency = frappe.db.get_value("Company", root["company"], "default_currency")
    current = _context(root, exact, "Dispatch")
    current["employee"] = (
        root["custom_delivery_boy"] if frappe.db.exists(
            "Employee", {"name": root["custom_delivery_boy"], "company": root["company"]},
        ) else None
    ) if root["custom_delivery_boy"] else None
    current["zone"] = root["custom_delivery_zone"] or None
    if context and context["origin"] == "Dispatch" and context["zone"]:
        tariff = _zone_tariff(context["zone"])
    departure = exact.get("departure_time")
    evidence = _success_seal(context, current, tariff, currency, departure)
    # Sample once, after rate and scope checks, for the attempt and its mirror.
    delivered = clock()
    if context and context["origin"] == "Dispatch" and departure and get_datetime(departure) >= delivered:
        evidence.update(entitlement_status="Unresolved", entitlement_rate=Decimal("0.00"),
                        entitlement_unresolved_reason="Invalid Chronology")
    evidence["entitlement_root_invoice"] = invoice.name
    return exact, delivered, evidence


def save_success(attempt, evidence):
    if not deployment_enabled():
        _deny("Prospective driver entitlement is not enabled for this site.")
    attempt.update(evidence)
    with _writer("success", attempt):
        attempt.save(ignore_permissions=True)


def _save_attempt_transition(attempt, invoice, operation):
    """Use the caller's existing transaction and the row lock taken by Document.save."""
    with _writer(operation, attempt, invoice=invoice.name):
        attempt.save(ignore_permissions=True)


def _changed(doc, old, names):
    return any((doc.get(name) or None) != (old.get(name) or None) for name in names)


def _has_seal(doc):
    return bool(doc and _attempt_changes(doc, {}, ATTEMPT_FIELDS[1:]))


def _attempt_value(value, field):
    if field in ATTEMPT_NUMBERS:
        # Compare the same JSON value and MariaDB Decimal without float rounding.
        try:
            return Decimal(str(value or 0))
        except InvalidOperation:
            return value
    if field in ATTEMPT_TIMESTAMPS and value:
        return get_datetime(value)
    return value or None


def _attempt_changes(doc, old, fields):
    return {field for field in fields if _attempt_value(doc.get(field), field) != _attempt_value(old.get(field), field)}


def _valid_attempt_transition(operation, doc, old):
    before, after = old.get("attempt_status"), doc.get("attempt_status")
    if operation == "add_on_link":
        return (before == "Returned to Pharmacy" and old.get("attempt_outcome") == "Returned for Add-on"
                and not old.get("add_on_invoice") and bool(doc.get("add_on_invoice")))
    if (before not in ACTIVE_STATES or not old.get("is_current_attempt")
            or any(old.get(field) for field in ("closed_at", "delivered_at", "returned_to_pharmacy_at"))):
        return False
    if operation == "full_return_start":
        return after in ACTIVE_STATES and bool(doc.get("return_started_at"))
    if operation == "add_on_start":
        return after == "Returning to Pharmacy" and doc.get("add_on_requested") and doc.get("return_started_at")
    if operation == "add_on_cancel":
        return (before == "Returning to Pharmacy" and old.get("add_on_requested")
                and after == "Out for Delivery" and not doc.get("add_on_requested") and not doc.get("return_started_at"))
    if operation in ("full_return_close", "add_on_close"):
        if operation == "add_on_close" and (before != "Returning to Pharmacy" or doc.get("attempt_outcome") != "Returned for Add-on"):
            return False
        return (after in {"Returned to Pharmacy", "Failed"} and not doc.get("is_current_attempt")
                and bool(doc.get("closed_at")) and doc.get("closed_at") == doc.get("returned_to_pharmacy_at"))
    return (before == "Out for Delivery" and after == "Delivered" and doc.get("attempt_outcome") == "Delivered"
            and not doc.get("is_current_attempt") and bool(doc.get("delivered_at"))
            and doc.get("closed_at") == doc.get("delivered_at"))


def guard_attempt(doc):
    old = doc.get_doc_before_save()
    prior = old or {}
    has_context = bool(prior.get("delivery_event_context"))
    sealed = _has_seal(old)
    # JSON is reloaded as a string; compare parsed evidence, not its representation.
    current = doc.get("delivery_event_context")
    previous = prior.get("delivery_event_context")
    if (decode_context(current) != decode_context(previous) or bool(current) != bool(previous)
            or (current and decode_context(current) is None)):
        if not _authorized("dispatch", doc) or old:
            _deny("Delivery dispatch evidence is immutable.")
    seal_changed = _attempt_changes(doc, prior, ATTEMPT_FIELDS[1:])
    if seal_changed and (
        not old or not _authorized("success", doc) or sealed
        or doc.get("entitlement_root_invoice") != prior.get("parent_delivery_invoice")
        or doc.get("entitlement_status") not in {"Confirmed", "Unresolved"}
    ):
        _deny("Only the successful delivery transition may record entitlement evidence.")
    enabled = deployment_enabled()
    if not (enabled or has_context or sealed):
        return
    changes = _attempt_changes(doc, prior, LIFECYCLE_FIELDS)
    if not old:
        if doc.get("attempt_status") == "Delivered" or doc.get("attempt_outcome") == "Delivered" or doc.get("delivered_at"):
            _deny("Record successful delivery through the delivery workflow.")
        if (not _authorized("dispatch", doc) or not decode_context(current)
                or doc.get("attempt_status") != "Out for Delivery" or doc.get("attempt_outcome") != "Pending"
                or not doc.get("is_current_attempt") or not doc.get("departure_time")
                or changes - {"attempt_status", "attempt_outcome", "is_current_attempt"}):
            _deny("Start a delivery attempt through the delivery workflow.")
        return
    if _attempt_changes(doc, prior, EVENT_FIELDS):
        _deny("The captured delivery attempt identity and departure cannot be changed.")
    if not (changes or seal_changed):
        return
    if sealed:
        _deny("The sealed successful delivery cannot be changed.")
    authority = _AUTHORITY.get()
    if not authority or authority[1] is not doc:
        _deny("Change delivery attempt lifecycle fields through the delivery workflow.")
    operation, _, invoice = authority
    if (operation not in _ATTEMPT_WRITE_FIELDS or changes - _ATTEMPT_WRITE_FIELDS[operation]
            or (operation != "success" and invoice != prior.get("parent_delivery_invoice"))
            or (operation == "success" and (not enabled or not _has_seal(doc)))
            or (operation == "legacy_success" and enabled)
            or not _valid_attempt_transition(operation, doc, prior)):
        _deny("The delivery workflow cannot apply this attempt change.")


def omit_new_copy_evidence(doc, payload, fields):
    # REST v2 copy_doc defaults to ignoring no_copy. Never put evidence in
    # an unnamed draft serialization; validate also rejects a pasted payload.
    if not doc.get("name") and doc.get("__islocal"):
        for field in fields:
            payload.pop(field, None)
    return payload


def guard_attempt_delete(doc):
    if doc.get("delivery_event_context") or _has_seal(doc) or deployment_enabled():
        _deny("Captured delivery evidence cannot be deleted.")


def guard_attempt_rename(doc):
    if doc.get("delivery_event_context") or _has_seal(doc) or deployment_enabled():
        _deny("Delivery attempt identity is fixed for historical delivery evidence.")


def guard_zone(doc):
    old = doc.get_doc_before_save() or {}
    if _changed(doc, old, ZONE_FIELDS) and not _authorized("tariff", doc):
        _deny("Configure the driver tariff through the authorized tariff action.")
    if old and _changed(doc, old, ("branch", "warehouse")) and (
        old.get("driver_rate_revision") or (
            deployment_enabled() and _zone_has_attempt(doc.name)
        )
    ):
        _deny("A Delivery Zone with tariff or attempt evidence cannot change scope.")


def _zone_has_attempt(zone):
    # Current read for rare master-data change, never wait for an attempt while
    # holding its Zone lock. Dispatch holds the Zone lock when inserting.
    return frappe.db.get_value(
        "Delivery Attempt", {"delivery_zone": zone}, "name", for_update=True, wait=False,
    )


def guard_zone_delete(doc):
    if doc.get("driver_rate_revision") or (deployment_enabled() and _zone_has_attempt(doc.name)):
        _deny("A Delivery Zone with tariff or attempt evidence cannot be deleted.")


def guard_zone_rename(doc):
    if deployment_enabled() or doc.get("driver_rate_revision"):
        _deny("Delivery Zone identity is fixed for historical delivery evidence.")


def guard_invoice_zone(doc, before):
    """Protect the dispatch zone and persisted open attempt, independent of client flags."""
    if doc.get("is_return") or not _changed(doc, before, ("custom_delivery_zone", "custom_current_delivery_attempt")):
        return
    if before.get("custom_order_type") != "Home Delivery" or not deployment_enabled():
        return
    parent = before.get("custom_parent_delivery_invoice")
    root = before
    if parent and before.get("custom_delivery_zone") != doc.get("custom_delivery_zone"):
        # The native Add-on save already holds its own row. Do not wait on
        # the original while a delivery transaction might need the Add-on.
        root = frappe.db.get_value(
            "Sales Invoice", parent, ["name", "custom_current_delivery_attempt", "custom_delivery_status"],
            as_dict=True, for_update=True, wait=False,
        )
        if not root:
            _deny("The original delivery invoice is unavailable.")
    root_name = root.get("name") or doc.name
    old_pointer = root.get("custom_current_delivery_attempt")
    new_pointer = doc.get("custom_current_delivery_attempt")
    zone_changed = (before.get("custom_delivery_zone") or "") != (doc.get("custom_delivery_zone") or "")
    if parent and (before.get("custom_current_delivery_attempt") or "") != (new_pointer or ""):
        _deny("An Add-on invoice cannot select a delivery attempt.")
    fields = ["name", "parent_delivery_invoice", "is_current_attempt", "attempt_status",
              "delivery_zone", "delivery_boy", "departure_time", "delivery_event_context"]
    active = None
    if old_pointer:
        active = frappe.db.get_value("Delivery Attempt", old_pointer, fields, as_dict=True, for_update=True, wait=False)
    elif zone_changed or new_pointer:
        active = frappe.db.get_value(
            "Delivery Attempt", {"parent_delivery_invoice": root_name, "is_current_attempt": 1},
            fields, as_dict=True, for_update=True, wait=False,
        )
    if active and active["parent_delivery_invoice"] != root_name:
        _deny("A delivery attempt must belong to its original invoice.")
    if zone_changed and (
        (active and active["is_current_attempt"]) or root.get("custom_delivery_status") in ACTIVE_STATES
    ):
        _deny("Use the return and redispatch workflow to change the zone of an active attempt.")
    if parent or (old_pointer or "") == (new_pointer or ""):
        return
    if active and active["is_current_attempt"] and (
        old_pointer or active["name"] != new_pointer
    ):
        _deny("Finish the current attempt before changing its link.")
    if new_pointer:
        proposed = frappe.db.get_value(
            "Delivery Attempt", new_pointer, fields, as_dict=True, for_update=True, wait=False,
        )
        if (
            not proposed or proposed["parent_delivery_invoice"] != root_name
            or not proposed["is_current_attempt"] or not decode_context(proposed["delivery_event_context"])
            or (proposed["delivery_zone"] or "") != (doc.get("custom_delivery_zone") or "")
            or proposed["delivery_boy"] != doc.get("custom_delivery_boy")
            or not proposed["departure_time"] or not doc.get("custom_departure_time")
            or get_datetime(proposed["departure_time"]) != get_datetime(doc.get("custom_departure_time"))
            or doc.get("custom_delivery_status") != "Out for Delivery"
        ):
            _deny("Only a verified current dispatch can set the delivery attempt link.")

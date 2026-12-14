import json
import re

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, now_datetime, nowdate

from erpnext.accounts.party import get_party_account

from pharma_erp.pharma_erp.branch_operational_integration import (
    resolve_operational_branch,
)
from pharma_erp.pharma_erp.delivery_custody import (
    OUTSIDE, assert_cycle_membership, custody_write,
    cycle_invoices, is_open_cycle, lock_shift, open_cycle, physical_order,
)
from pharma_erp.pharma_erp.delivery_return_workflow import (
    DRIVER_OUT,
    DRIVER_RETURNING,
    DRIVER_RETURN_STATUS_FIELD,
    driver_outside_orders,
)
from pharma_erp.pharma_erp.shift_delivery_branch_integration import (
    BRANCH_FIELD,
    SALES_INVOICE_BRANCH_FIELD,
    require_attributed_shift,
)

COMPANY = "Cure"
CASH_ACCOUNT = "Cashier Till - C"
TOLERANCE = 0.01
SHIFT_STATE_FIELD = "custom_shift_operational_status"
SHIFT_CUTOFF_FIELD = "custom_sales_cutoff_at"
SHIFT_LINK_FIELD = "custom_pharmacy_shift"
SALES_SHIFT_FIELD = "custom_pharmacy_shift"
DELIVERY_SHIFT_FIELD = "custom_delivery_shift"
COLLECTION_SHIFT_FIELD = "custom_collection_shift"
CASH_DRAWER_FIELD = "custom_cash_drawer"
ACTIVE_SHIFT = "Active"
UNDER_REVIEW_SHIFT = "Under Review"
CLOSED_SHIFT = "Closed"
EMPLOYEE_SHORTAGE_ACCOUNT = "Employee Shortage - C"
CASH_SHORTAGE_EXPENSE_ACCOUNT = "Cash Shortage Expense - C"
CASH_OVERAGE_INCOME_ACCOUNT = "Cash Overage Income - C"
DELIVERY_TRANSIT_ACCOUNT = "Delivery Cash In Transit - C"
MAIN_SAFE_ACCOUNT = "Main Safe - C"
FINAL_CASH_MOVEMENT_TYPES = {
    "Transfer to Main Safe",
    "Return Opening Float",
    "Cash Sales Deposit",
    "Unused Till Refill Return",
    "Other Cash Return",
    "Approved Shift Cash Deposit",
}


# A delivery order blocks final shift approval until it reaches a final
# state or is transferred to another shift. Draft/blank statuses are active
# too because they represent orders that are still waiting for assignment.
FINAL_DELIVERY_STATUSES = {
    "Delivered",
    "Cancelled",
}

TRANSFERABLE_DELIVERY_STATUSES = {
    "",
    "Draft",
    "Waiting",
    "Pending",
    "Ready for Delivery",
}


def _money(value):
    return flt(value or 0, 6)


def _has_field(doctype, fieldname):
    return bool(frappe.get_meta(doctype).has_field(fieldname))


def _shift_operational_state(shift):
    state = ""

    if _has_field(
        "Pharmacy Shift Closing",
        SHIFT_STATE_FIELD,
    ):
        state = str(
            shift.get(SHIFT_STATE_FIELD) or ""
        ).strip()

    if (
        shift.get("docstatus") == 1
        or shift.get("status") == "Closed"
        or state == CLOSED_SHIFT
    ):
        return CLOSED_SHIFT

    if state == UNDER_REVIEW_SHIFT:
        return UNDER_REVIEW_SHIFT

    cutoff = (
        shift.get(SHIFT_CUTOFF_FIELD)
        if _has_field(
            "Pharmacy Shift Closing",
            SHIFT_CUTOFF_FIELD,
        )
        else None
    )

    if cutoff or shift.get("end_time"):
        return UNDER_REVIEW_SHIFT

    return ACTIVE_SHIFT


def _shift_list_fields():
    fields = [
        "name",
        "docstatus",
        "owner",
        "cashier",
        "company",
        "status",
        "start_time",
        "end_time",
        "opening_balance",
        "actual_cash",
        "creation",
    ]

    for fieldname in [
        BRANCH_FIELD,
        SHIFT_STATE_FIELD,
        SHIFT_CUTOFF_FIELD,
        "custom_review_started_at",
        "custom_review_started_by",
        "custom_review_expected_cash",
        "custom_review_actual_cash",
        "custom_rollover_new_shift",
        "custom_rollover_new_opening_balance",
        "custom_rollover_net_safe_cash",
        "custom_review_cash_reference",
        "custom_cash_difference_resolution",
        "custom_cash_difference_employee",
        "custom_cash_difference_account",
        "custom_cash_difference_journal",
        "custom_final_posted_at",
        "custom_final_posted_by",
        CASH_DRAWER_FIELD,
    ]:
        if _has_field(
            "Pharmacy Shift Closing",
            fieldname,
        ):
            fields.append(fieldname)

    return fields


def _current_open_shift(company=None, branch=None):
    filters = {"docstatus": 0}
    if company:
        filters["company"] = company
    branch = str(branch or "").strip()
    if branch:
        filters[BRANCH_FIELD] = branch

    rows = frappe.get_all(
        "Pharmacy Shift Closing",
        filters=filters,
        fields=_shift_list_fields(),
        order_by="creation desc",
        limit_page_length=200,
    )

    active_rows = [
        row
        for row in rows
        if _shift_operational_state(row)
        == ACTIVE_SHIFT
    ]

    for row in active_rows:
        if (
            row.cashier == frappe.session.user
            or row.owner == frappe.session.user
        ):
            return row

    return active_rows[0] if active_rows else None


def _under_review_shift_rows(company=None, branch=None):
    filters = {"docstatus": 0}
    if company:
        filters["company"] = company
    branch = str(branch or "").strip()
    if branch:
        filters[BRANCH_FIELD] = branch

    rows = frappe.get_all(
        "Pharmacy Shift Closing",
        filters=filters,
        fields=_shift_list_fields(),
        order_by="modified desc",
        limit_page_length=200,
    )

    return [
        row
        for row in rows
        if _shift_operational_state(row)
        == UNDER_REVIEW_SHIFT
    ]


def _get_shift(
    shift_name=None,
    require_active=False,
    *, for_update=False,
):
    if shift_name:
        doc = frappe.get_doc(
            "Pharmacy Shift Closing",
            shift_name,
            for_update=for_update,
        )
    else:
        row = _current_open_shift()
        if not row:
            return None
        doc = frappe.get_doc(
            "Pharmacy Shift Closing",
            row.name,
        )

    state = _shift_operational_state(doc)

    if (
        doc.docstatus != 0
        or state == CLOSED_SHIFT
        or doc.status == "Closed"
    ):
        frappe.throw(_("This shift is closed."))

    if require_active and state != ACTIVE_SHIFT:
        frappe.throw(
            _(
                "This shift is under review and cannot receive new sales."
            )
        )

    return doc


def _lock_shift_for_cash_review(name, *, require_active=False):
    shift = _get_shift(name, require_active=require_active, for_update=True)
    snapshot_revision = frappe.db.sql(
        "select modified from `tabPharmacy Shift Closing` where name=%s", (name,),
    )[0][0]
    if snapshot_revision != shift.modified:
        frappe.throw(_("Shift activity changed while waiting. Refresh the shift, recount cash, and review again."))
    return shift


def _shift_window(shift):
    start_time = get_datetime(
        shift.start_time or shift.creation
    )

    cutoff = None
    if _has_field(
        "Pharmacy Shift Closing",
        SHIFT_CUTOFF_FIELD,
    ):
        cutoff = shift.get(SHIFT_CUTOFF_FIELD)

    end_time = get_datetime(
        cutoff or shift.end_time
    ) if (cutoff or shift.end_time) else now_datetime()

    return start_time, end_time


def _find_shift_cash_movement(
    shift_name,
    movement_type,
):
    return frappe.db.get_value(
        "Shift Cash Movement",
        {
            "shift_reference": shift_name,
            "movement_type": movement_type,
            "docstatus": 1,
        },
        "name",
    )


def _opening_movement_name(shift):
    linked = (
        shift.get("opening_cash_movement")
        if _has_field(
            "Pharmacy Shift Closing",
            "opening_cash_movement",
        )
        else None
    )

    return linked or _find_shift_cash_movement(
        shift.name,
        "Opening Float",
    )


CLOSING_MOVEMENT_FIELDS = {
    "Return Opening Float": "opening_float_return_movement",
    "Cash Sales Deposit": "cash_sales_deposit_movement",
    "Unused Till Refill Return": "till_refill_return_movement",
    "Other Cash Return": "other_cash_return_movement",
}


def _closing_movement_names(shift):
    result = {}

    for movement_type, fieldname in CLOSING_MOVEMENT_FIELDS.items():
        linked = (
            shift.get(fieldname)
            if _has_field(
                "Pharmacy Shift Closing",
                fieldname,
            )
            else None
        )

        name = linked or frappe.db.get_value(
            "Shift Cash Movement",
            {
                "shift_reference": shift.name,
                "movement_type": movement_type,
                "docstatus": 1,
            },
            "name",
        )

        if name:
            result[movement_type] = name

    legacy = (
        shift.get("closing_cash_movement")
        if _has_field(
            "Pharmacy Shift Closing",
            "closing_cash_movement",
        )
        else None
    )

    legacy = legacy or frappe.db.get_value(
        "Shift Cash Movement",
        {
            "shift_reference": shift.name,
            "movement_type": "Transfer to Main Safe",
            "docstatus": 1,
        },
        "name",
    )

    if legacy and not result:
        result["Transfer to Main Safe"] = legacy

    return result


def _closing_movement_name(shift):
    movements = _closing_movement_names(shift)
    return next(iter(movements.values()), None)


MODE_OF_PAYMENT_ALIASES = {
    "InstaPay": "Insta Pay",
    "Insta Pay": "Insta Pay",
    "Mobile Wallet": "Wallet",
    "Wallet": "Wallet",
    "Card": "Credit Card",
    "Card Payment Link": "Credit Card",
    "Credit Card": "Credit Card",
    "Cash at Pharmacy": "Cash",
    "Cash": "Cash",
}


def _normalize_mode_of_payment(value):
    value = str(value or "").strip()
    return MODE_OF_PAYMENT_ALIASES.get(
        value,
        value or "Unknown",
    )


def _payment_channel(order_type):
    order_type = str(order_type or "").strip()

    if order_type == "Home Delivery":
        return "Delivery"

    if order_type == "Corporate":
        return "Corporate"

    return "Walk In"


def _normalize_payment_row(row):
    row = frappe._dict(row or {})
    row.mode_of_payment = _normalize_mode_of_payment(
        row.get("mode_of_payment")
    )
    row.channel = _payment_channel(
        row.get("order_type")
    )
    row.payment_source_type = (
        row.get("payment_source_type")
        or "Unknown"
    )
    row.payment_source_name = (
        row.get("payment_source_name")
        or row.get("payment_row_name")
        or ""
    )
    row.payment_source_key = (
        row.get("payment_row_name")
        or row.get("payment_source_name")
        or ""
    )
    row.invoice_total = _money(
        row.get("invoice_total")
    )
    row.outstanding_amount = _money(
        row.get("outstanding_amount")
    )
    row.amount = _money(row.get("amount"))
    row.card_pos_terminal = str(
        row.get("card_pos_terminal") or ""
    )
    row.reference_no = str(
        row.get("reference_no") or ""
    )
    row.destination_account = str(
        row.get("destination_account") or ""
    )
    row.pharmacy_branch = str(
        row.get("pharmacy_branch") or ""
    ).strip()
    return row



def _effective_delivery_shift(row):
    row = frappe._dict(row or {})
    return str(
        row.get(DELIVERY_SHIFT_FIELD)
        or row.get(SALES_SHIFT_FIELD)
        or ""
    ).strip()


def _all_delivery_cash_rows(delivery_boy=None, *, invoice_names=None, payment_entries=None,
                            for_update=False):
    """Return all confirmed driver cash collections, regardless of shift.

    The shift that finally receives the money is determined by Delivery
    Handover allocations, not by the sales shift of the invoice.
    """
    if (invoice_names is not None and not invoice_names) or (payment_entries is not None and not payment_entries):
        return []
    parameters = {"delivery_transit_account": DELIVERY_TRANSIT_ACCOUNT}
    scope = ""
    if invoice_names is not None:
        scope = "AND si.name IN %(invoice_names)s"
        parameters["invoice_names"] = tuple(invoice_names)
    payment_scope = ""
    if payment_entries is not None:
        payment_scope = "AND pe.name IN %(payment_entries)s"
        parameters["payment_entries"] = tuple(payment_entries)
    row_lock = "FOR UPDATE" if for_update else ""

    invoice_meta = frappe.get_meta("Sales Invoice")

    order_type_expr = (
        "COALESCE(si.custom_order_type, '')"
        if invoice_meta.has_field("custom_order_type")
        else "''"
    )
    delivery_boy_expr = (
        "COALESCE(si.custom_delivery_boy, '')"
        if invoice_meta.has_field("custom_delivery_boy")
        else "''"
    )
    # A Sales Invoice contains only the latest collection-state fields, while
    # the same delivery order can legitimately have more than one collection
    # attempt after a returned order is sent again.  The destination account on
    # each posted payment is the durable source of truth for driver cash.
    sales_shift_expr = (
        f"COALESCE(si.{SALES_SHIFT_FIELD}, '')"
        if invoice_meta.has_field(SALES_SHIFT_FIELD)
        else "''"
    )
    delivery_shift_expr = (
        f"COALESCE(NULLIF(si.{DELIVERY_SHIFT_FIELD}, ''), NULLIF(si.{SALES_SHIFT_FIELD}, ''), '')"
        if invoice_meta.has_field(DELIVERY_SHIFT_FIELD)
        and invoice_meta.has_field(SALES_SHIFT_FIELD)
        else sales_shift_expr
    )
    branch_expr = (
        "COALESCE(si.custom_pharmacy_branch, '')"
        if invoice_meta.has_field("custom_pharmacy_branch")
        else "''"
    )

    if _has_field("Sales Invoice Payment", "reference_no"):
        sip_reference_expr = "COALESCE(sip.reference_no, '')"
    elif _has_field("Sales Invoice Payment", "reference"):
        sip_reference_expr = "COALESCE(sip.reference, '')"
    else:
        sip_reference_expr = "''"

    sip_rows = frappe.db.sql(
        f"""
        SELECT
            sip.name AS payment_row_name,
            'Sales Invoice Payment' AS payment_source_type,
            sip.name AS payment_source_name,
            '' AS payment_entry,
            sip.parent AS sales_invoice,
            si.customer,
            si.customer_name,
            si.creation AS transaction_time,
            {order_type_expr} AS order_type,
            {delivery_boy_expr} AS delivery_boy,
            'Delivery Boy' AS collection_received_by,
            'Cash' AS mode_of_payment,
            {sip_reference_expr} AS reference_no,
            COALESCE(sip.account, '') AS destination_account,
            {sales_shift_expr} AS sales_shift,
            {delivery_shift_expr} AS delivery_shift,
            {branch_expr} AS pharmacy_branch,
            ABS(sip.amount) AS amount,
            si.grand_total AS invoice_total,
            si.outstanding_amount,
            'Collection' AS transaction_type
        FROM `tabSales Invoice Payment` sip
        INNER JOIN `tabSales Invoice` si ON si.name = sip.parent
        WHERE si.docstatus = 1
          AND sip.mode_of_payment = 'Cash'
          AND {order_type_expr} = 'Home Delivery'
          AND COALESCE(sip.account, '') = %(delivery_transit_account)s
          {scope}
        ORDER BY si.creation ASC, sip.idx ASC
        {row_lock}
        """,
        parameters,
        as_dict=True,
    ) if payment_entries is None else []

    pe_rows = frappe.db.sql(
        f"""
        SELECT
            CONCAT('PE::', per.name) AS payment_row_name,
            'Payment Entry' AS payment_source_type,
            pe.name AS payment_source_name,
            pe.name AS payment_entry,
            per.reference_name AS sales_invoice,
            si.customer,
            si.customer_name,
            pe.creation AS transaction_time,
            {order_type_expr} AS order_type,
            {delivery_boy_expr} AS delivery_boy,
            'Delivery Boy' AS collection_received_by,
            pe.mode_of_payment,
            COALESCE(pe.reference_no, '') AS reference_no,
            COALESCE(pe.paid_to, '') AS destination_account,
            {sales_shift_expr} AS sales_shift,
            {delivery_shift_expr} AS delivery_shift,
            {branch_expr} AS pharmacy_branch,
            ABS(per.allocated_amount) AS amount,
            si.grand_total AS invoice_total,
            si.outstanding_amount,
            'Collection' AS transaction_type
        FROM `tabPayment Entry Reference` per
        INNER JOIN `tabPayment Entry` pe ON pe.name = per.parent
        INNER JOIN `tabSales Invoice` si ON si.name = per.reference_name
        WHERE pe.docstatus = 1
          AND per.reference_doctype = 'Sales Invoice'
          AND si.docstatus = 1
          AND pe.mode_of_payment = 'Cash'
          AND {order_type_expr} = 'Home Delivery'
          AND COALESCE(pe.paid_to, '') = %(delivery_transit_account)s
          {scope}
          {payment_scope}
        ORDER BY pe.creation ASC, pe.name ASC, per.idx ASC
        {row_lock}
        """,
        parameters,
        as_dict=True,
    )

    rows = []
    seen = set()
    for raw in list(sip_rows) + list(pe_rows):
        row = _normalize_payment_row(raw)
        if delivery_boy and row.delivery_boy != delivery_boy:
            continue
        if not row.delivery_boy or _money(row.amount) <= TOLERANCE:
            continue
        if row.destination_account and row.destination_account != DELIVERY_TRANSIT_ACCOUNT:
            continue
        if row.payment_source_key in seen:
            continue
        seen.add(row.payment_source_key)
        row.sales_shift = str(row.get("sales_shift") or "")
        row.delivery_shift = str(row.get("delivery_shift") or row.sales_shift or "")
        row.original_amount = _money(row.amount)
        rows.append(row)

    rows.sort(
        key=lambda row: (
            get_datetime(row.transaction_time),
            row.payment_source_key,
        )
    )
    return rows


def _submitted_handover_allocations(shift_name=None, delivery_boy=None, *,
                                    invoice_names=None, payment_entries=None, for_update=False):
    if not frappe.db.exists("DocType", "Delivery Handover Allocation"):
        return []
    if not _has_field("Delivery Handover", "custom_allocations"):
        return []

    conditions = ["handover.docstatus = 1"]
    values = {}
    if shift_name:
        conditions.append(
            "COALESCE(NULLIF(handover.custom_collection_shift, ''), handover.shift_reference) = %(shift_name)s"
        )
        values["shift_name"] = shift_name
    if delivery_boy:
        conditions.append("handover.delivery_boy = %(delivery_boy)s")
        values["delivery_boy"] = delivery_boy

    if invoice_names is not None:
        if not invoice_names:
            return []
        conditions.append("allocation.sales_invoice IN %(invoice_names)s")
        values["invoice_names"] = tuple(invoice_names)
    if payment_entries is not None:
        if not payment_entries:
            return []
        conditions.append("allocation.payment_entry IN %(payment_entries)s")
        values["payment_entries"] = tuple(payment_entries)
    row_lock = "FOR UPDATE" if for_update else ""

    return frappe.db.sql(
        f"""
        SELECT
            allocation.name,
            allocation.parent AS handover,
            handover.delivery_boy,
            COALESCE(NULLIF(handover.custom_collection_shift, ''), handover.shift_reference) AS collection_shift,
            allocation.payment_source_key,
            allocation.payment_entry,
            allocation.sales_invoice,
            allocation.allocation_type,
            allocation.amount,
            allocation.sales_shift,
            allocation.delivery_shift,
            allocation.transaction_time
        FROM `tabDelivery Handover Allocation` allocation
        INNER JOIN `tabDelivery Handover` handover
            ON handover.name = allocation.parent
        WHERE {' AND '.join(conditions)}
        ORDER BY handover.creation ASC, allocation.idx ASC
        {row_lock}
        """,
        values,
        as_dict=True,
    )


def _legacy_handover_events(delivery_boy=None):
    filters = {
        "handover_method": "Cash",
        "docstatus": 1,
    }
    if delivery_boy:
        filters["delivery_boy"] = delivery_boy

    handovers = frappe.get_all(
        "Delivery Handover",
        filters=filters,
        fields=[
            "name",
            "delivery_boy",
            "amount",
            "received_at",
            "shift_reference",
            "driver_shortage",
        ],
        order_by="received_at asc, creation asc",
        limit_page_length=100000,
    )

    allocated_parents = {
        row.handover for row in _submitted_handover_allocations()
    }
    events = []
    for handover in handovers:
        if handover.name in allocated_parents:
            continue
        shortage_amount = 0
        if handover.driver_shortage and frappe.db.exists("Driver Shortage", handover.driver_shortage):
            shortage_amount = _money(
                frappe.db.get_value(
                    "Driver Shortage",
                    handover.driver_shortage,
                    "shortage_amount",
                )
            )
        events.append(
            frappe._dict(
                {
                    "name": handover.name,
                    "delivery_boy": handover.delivery_boy,
                    "amount": _money(handover.amount) + shortage_amount,
                    "received_at": handover.received_at,
                    "shift_reference": handover.shift_reference,
                }
            )
        )
    return events


def _delivery_outstanding_rows(delivery_boy=None, branch=None):
    rows = _all_delivery_cash_rows(delivery_boy)
    allocation_totals = {}
    for allocation in _submitted_handover_allocations(delivery_boy=delivery_boy):
        key = allocation.payment_source_key
        allocation_totals[key] = _money(
            allocation_totals.get(key, 0) + _money(allocation.amount)
        )

    for row in rows:
        row.allocated_amount = min(
            row.original_amount,
            _money(allocation_totals.get(row.payment_source_key, 0)),
        )
        row.remaining_amount = max(
            0,
            _money(row.original_amount - row.allocated_amount),
        )

    # Old handovers created before V2.16 have no allocation rows. Apply
    # their covered amount FIFO so they do not reappear as outstanding.
    by_driver = {}
    for row in rows:
        by_driver.setdefault(row.delivery_boy, []).append(row)

    for event in _legacy_handover_events(delivery_boy):
        credit = _money(event.amount)
        if credit <= TOLERANCE:
            continue
        driver_rows = by_driver.get(event.delivery_boy, [])
        event_time = get_datetime(event.received_at) if event.received_at else None
        eligible = [
            row
            for row in driver_rows
            if row.remaining_amount > TOLERANCE
            and (
                not event_time
                or get_datetime(row.transaction_time) <= event_time
            )
        ]
        if not eligible:
            eligible = [row for row in driver_rows if row.remaining_amount > TOLERANCE]
        for row in eligible:
            if credit <= TOLERANCE:
                break
            amount = min(credit, row.remaining_amount)
            row.allocated_amount = _money(row.allocated_amount + amount)
            row.remaining_amount = _money(row.remaining_amount - amount)
            credit = _money(credit - amount)

    branch = str(branch or "").strip()
    return [
        row
        for row in rows
        if row.remaining_amount > TOLERANCE
        and (not branch or row.pharmacy_branch == branch)
    ]


def _allocation_payload(row, amount, allocation_type, collection_shift):
    return {
        "payment_source_key": row.payment_source_key,
        "payment_entry": row.payment_entry or "",
        "sales_invoice": row.sales_invoice,
        "allocation_type": allocation_type,
        "amount": _money(amount),
        "sales_shift": row.get("sales_shift") or "",
        "delivery_shift": row.get("delivery_shift") or row.get("sales_shift") or "",
        "collection_shift": collection_shift,
        "transaction_time": row.transaction_time,
    }


def _build_delivery_allocations(outstanding, cash_amount, shortage_amount, collection_shift):
    allocations = []

    for allocation_type, requested in (
        ("Cash Handover", _money(cash_amount)),
        ("Shortage", _money(shortage_amount)),
    ):
        remaining = requested
        for row in outstanding:
            if remaining <= TOLERANCE:
                break
            available = _money(row.remaining_amount)
            if available <= TOLERANCE:
                continue
            amount = min(available, remaining)
            allocations.append(
                _allocation_payload(
                    row,
                    amount,
                    allocation_type,
                    collection_shift,
                )
            )
            row.remaining_amount = _money(available - amount)
            remaining = _money(remaining - amount)

        if remaining > TOLERANCE:
            frappe.throw(
                _("The handover allocation exceeds the driver's outstanding collections.")
            )

    return allocations


def _payment_collection_shift(references, sources, allocations):
    """A header shift is truthful only when every reference is covered in the same shift."""
    expected = {f"PE::{row.name}": abs(flt(row.allocated_amount)) for row in references
                if abs(flt(row.allocated_amount)) > TOLERANCE}
    eligible = {row.payment_source_key: _money(row.original_amount) for row in sources}
    if not expected or expected.keys() != eligible.keys():
        return ""
    allocated = {}
    shifts = set()
    for row in allocations:
        key = row.payment_source_key
        allocated[key] = allocated.get(key, 0) + flt(row.amount)
        shifts.add(row.collection_shift)
    if ("" in shifts or None in shifts or len(shifts) != 1 or expected.keys() != allocated.keys()
            or any(abs(expected[key] - eligible[key]) > TOLERANCE
                   or abs(expected[key] - allocated[key]) > TOLERANCE for key in expected)):
        return ""
    return next(iter(shifts))


def _refresh_payment_entry_collection_shifts(payment_entries):
    payment_entries = sorted({name for name in payment_entries if name})
    if not payment_entries or not _has_field("Payment Entry", COLLECTION_SHIFT_FIELD):
        return

    # Lock and evaluate the whole payment; the posting being finalized may touch only one reference.
    for payment_entry in payment_entries:
        payment = frappe.db.get_value(
            "Payment Entry", payment_entry, ["docstatus", COLLECTION_SHIFT_FIELD],
            as_dict=True, for_update=True,
        )
        if not payment or payment.docstatus != 1:
            continue
        references = frappe.db.get_values(
            "Payment Entry Reference", {"parent": payment_entry, "parenttype": "Payment Entry"},
            ["name", "allocated_amount"], as_dict=True, for_update=True,
        )
        sources = _all_delivery_cash_rows(payment_entries=[payment_entry], for_update=True)
        allocations = _submitted_handover_allocations(payment_entries=[payment_entry], for_update=True)
        value = _payment_collection_shift(references, sources, allocations)
        if (payment.get(COLLECTION_SHIFT_FIELD) or "") != value:
            frappe.db.set_value(
                "Payment Entry", payment_entry, COLLECTION_SHIFT_FIELD, value, update_modified=False,
            )


def _sales_invoice_payment_rows(shift):
    start_time, end_time = _shift_window(shift)

    order_type = (
        "COALESCE(si.custom_order_type, '')"
        if _has_field(
            "Sales Invoice",
            "custom_order_type",
        )
        else "''"
    )
    billing_type = (
        "COALESCE(si.custom_contract_billing_type, '')"
        if _has_field(
            "Sales Invoice",
            "custom_contract_billing_type",
        )
        else "''"
    )
    delivery_boy = (
        "COALESCE(si.custom_delivery_boy, '')"
        if _has_field(
            "Sales Invoice",
            "custom_delivery_boy",
        )
        else "''"
    )
    received_by = (
        "COALESCE(si.custom_collection_received_by, '')"
        if _has_field(
            "Sales Invoice",
            "custom_collection_received_by",
        )
        else "''"
    )
    terminal_expr = (
        "COALESCE(sip.custom_card_pos_terminal, '')"
        if _has_field(
            "Sales Invoice Payment",
            "custom_card_pos_terminal",
        )
        else "''"
    )
    invoice_shift_expr = (
        f"COALESCE(si.{SHIFT_LINK_FIELD}, '')"
        if _has_field(
            "Sales Invoice",
            SHIFT_LINK_FIELD,
        )
        else "''"
    )

    if _has_field(
        "Sales Invoice Payment",
        "reference_no",
    ):
        reference_expr = (
            "COALESCE(sip.reference_no, '')"
        )
    elif _has_field(
        "Sales Invoice Payment",
        "reference",
    ):
        reference_expr = (
            "COALESCE(sip.reference, '')"
        )
    else:
        reference_expr = "''"

    rows = frappe.db.sql(
        f"""
        SELECT
            sip.name AS payment_row_name,
            'Sales Invoice Payment' AS payment_source_type,
            sip.name AS payment_source_name,
            '' AS payment_entry,
            sip.parent AS sales_invoice,
            si.customer,
            si.customer_name,
            si.creation AS transaction_time,
            {order_type} AS order_type,
            {billing_type} AS contract_billing_type,
            {delivery_boy} AS delivery_boy,
            {received_by} AS collection_received_by,
            sip.mode_of_payment,
            {terminal_expr} AS card_pos_terminal,
            {reference_expr} AS reference_no,
            COALESCE(sip.account, '') AS destination_account,
            si.grand_total AS invoice_total,
            si.outstanding_amount,
            si.status AS payment_status,
            CASE
                WHEN si.is_return = 1
                    THEN -ABS(sip.amount)
                ELSE ABS(sip.amount)
            END AS amount,
            CASE
                WHEN si.is_return = 1
                    THEN 'Refund'
                ELSE 'Sale'
            END AS transaction_type
        FROM `tabSales Invoice Payment` sip
        INNER JOIN `tabSales Invoice` si
            ON si.name = sip.parent
        WHERE si.docstatus = 1 AND si.company = %(company)s
          AND (
                {invoice_shift_expr} = %(shift_name)s
                OR (
                    {invoice_shift_expr} = ''
                    AND si.creation >= %(start_time)s
                    AND si.creation <= %(end_time)s
                )
          )
        ORDER BY
            si.creation ASC,
            sip.idx ASC
        """,
        {
            "shift_name": shift.name,
            "company": shift.company,
            "start_time": start_time,
            "end_time": end_time,
        },
        as_dict=True,
    )

    return [
        _normalize_payment_row(row)
        for row in rows
    ]


def _payment_entry_rows(shift):
    start_time, end_time = _shift_window(shift)

    order_type = (
        "COALESCE(si.custom_order_type, '')"
        if _has_field("Sales Invoice", "custom_order_type")
        else "''"
    )
    billing_type = (
        "COALESCE(si.custom_contract_billing_type, '')"
        if _has_field("Sales Invoice", "custom_contract_billing_type")
        else "''"
    )
    delivery_boy = (
        "COALESCE(si.custom_delivery_boy, '')"
        if _has_field("Sales Invoice", "custom_delivery_boy")
        else "''"
    )
    received_by = (
        "COALESCE(si.custom_collection_received_by, '')"
        if _has_field("Sales Invoice", "custom_collection_received_by")
        else "''"
    )
    pe_terminal = (
        "COALESCE(pe.custom_card_pos_terminal, '')"
        if _has_field("Payment Entry", "custom_card_pos_terminal")
        else "''"
    )
    invoice_terminal = (
        "COALESCE(si.custom_delivery_card_pos_terminal, '')"
        if _has_field("Sales Invoice", "custom_delivery_card_pos_terminal")
        else "''"
    )
    terminal_expr = f"COALESCE(NULLIF({pe_terminal}, ''), NULLIF({invoice_terminal}, ''), '')"
    payment_shift_expr = (
        f"COALESCE(pe.{SHIFT_LINK_FIELD}, '')"
        if _has_field("Payment Entry", SHIFT_LINK_FIELD)
        else "''"
    )
    collection_shift_expr = (
        f"COALESCE(pe.{COLLECTION_SHIFT_FIELD}, '')"
        if _has_field("Payment Entry", COLLECTION_SHIFT_FIELD)
        else "''"
    )
    invoice_shift_expr = (
        f"COALESCE(si.{SHIFT_LINK_FIELD}, '')"
        if _has_field("Sales Invoice", SHIFT_LINK_FIELD)
        else "''"
    )
    delivery_shift_expr = (
        f"COALESCE(NULLIF(si.{DELIVERY_SHIFT_FIELD}, ''), NULLIF(si.{SHIFT_LINK_FIELD}, ''), '')"
        if _has_field("Sales Invoice", DELIVERY_SHIFT_FIELD)
        else invoice_shift_expr
    )

    rows = frappe.db.sql(
        f"""
        SELECT
            CONCAT('PE::', per.name) AS payment_row_name,
            'Payment Entry' AS payment_source_type,
            pe.name AS payment_source_name,
            pe.name AS payment_entry,
            per.reference_name AS sales_invoice,
            si.customer,
            si.customer_name,
            pe.creation AS transaction_time,
            {order_type} AS order_type,
            {billing_type} AS contract_billing_type,
            {delivery_boy} AS delivery_boy,
            {received_by} AS collection_received_by,
            pe.mode_of_payment,
            {terminal_expr} AS card_pos_terminal,
            COALESCE(pe.reference_no, '') AS reference_no,
            COALESCE(pe.paid_to, '') AS destination_account,
            {invoice_shift_expr} AS sales_shift,
            {delivery_shift_expr} AS delivery_shift,
            {collection_shift_expr} AS collection_shift,
            si.grand_total AS invoice_total,
            si.outstanding_amount,
            si.status AS payment_status,
            CASE
                WHEN pe.payment_type = 'Pay' OR si.is_return = 1
                    THEN -ABS(per.allocated_amount)
                ELSE ABS(per.allocated_amount)
            END AS amount,
            CASE
                WHEN pe.payment_type = 'Pay' OR si.is_return = 1
                    THEN 'Refund'
                ELSE 'Collection'
            END AS transaction_type
        FROM `tabPayment Entry Reference` per
        INNER JOIN `tabPayment Entry` pe ON pe.name = per.parent
        INNER JOIN `tabSales Invoice` si ON si.name = per.reference_name
        WHERE pe.docstatus = 1
          AND per.reference_doctype = 'Sales Invoice'
          AND si.docstatus = 1
          AND (
                {collection_shift_expr} = %(shift_name)s
                OR (
                    {collection_shift_expr} = ''
                    AND (
                        {payment_shift_expr} = %(shift_name)s
                        OR {invoice_shift_expr} = %(shift_name)s
                        OR (
                            {payment_shift_expr} = ''
                            AND {invoice_shift_expr} = ''
                            AND pe.creation >= %(start_time)s
                            AND pe.creation <= %(end_time)s
                        )
                    )
                )
          )
        ORDER BY pe.creation ASC, pe.name ASC, per.idx ASC
        """,
        {
            "shift_name": shift.name,
            "start_time": start_time,
            "end_time": end_time,
        },
        as_dict=True,
    )
    return [_normalize_payment_row(row) for row in rows]


def _payment_rows(
    shift,
    mode_of_payment=None,
    terminal=None,
):
    rows = []
    rows.extend(
        _sales_invoice_payment_rows(shift)
    )
    rows.extend(
        _payment_entry_rows(shift)
    )

    if mode_of_payment:
        normalized_mode = (
            _normalize_mode_of_payment(
                mode_of_payment
            )
        )
        rows = [
            row
            for row in rows
            if row.mode_of_payment
            == normalized_mode
        ]

    if terminal:
        rows = [
            row
            for row in rows
            if row.card_pos_terminal
            == terminal
        ]

    rows.sort(
        key=lambda row: (
            get_datetime(row.transaction_time),
            row.payment_source_name,
            row.payment_row_name,
        )
    )

    return rows


def _monthly_claim_rows(shift):
    if not _has_field(
        "Sales Invoice",
        "custom_order_type",
    ):
        return []

    if not _has_field(
        "Sales Invoice",
        "custom_contract_billing_type",
    ):
        return []

    start_time, end_time = _shift_window(shift)
    invoice_shift_expr = (
        f"COALESCE(si.{SHIFT_LINK_FIELD}, '')"
        if _has_field(
            "Sales Invoice",
            SHIFT_LINK_FIELD,
        )
        else "''"
    )

    rows = frappe.db.sql(
        f"""
        SELECT
            CONCAT('CLAIM::', si.name)
                AS payment_row_name,
            'Contract Monthly Claim'
                AS payment_source_type,
            si.name
                AS payment_source_name,
            '' AS payment_entry,
            si.name AS sales_invoice,
            si.customer,
            si.customer_name,
            si.creation AS transaction_time,
            COALESCE(si.custom_order_type, '')
                AS order_type,
            COALESCE(
                si.custom_contract_billing_type,
                ''
            ) AS contract_billing_type,
            '' AS delivery_boy,
            '' AS collection_received_by,
            'Monthly Claim'
                AS mode_of_payment,
            '' AS card_pos_terminal,
            '' AS reference_no,
            '' AS destination_account,
            si.grand_total AS invoice_total,
            si.outstanding_amount,
            si.status AS payment_status,
            0 AS amount,
            'Claim' AS transaction_type
        FROM `tabSales Invoice` si
        WHERE si.docstatus = 1
          AND si.custom_order_type = 'Corporate'
          AND si.custom_contract_billing_type
              = 'Monthly Claim'
          AND (
                {invoice_shift_expr} = %(shift_name)s
                OR (
                    {invoice_shift_expr} = ''
                    AND si.creation >= %(start_time)s
                    AND si.creation <= %(end_time)s
                )
          )
        ORDER BY si.creation ASC
        """,
        {
            "shift_name": shift.name,
            "start_time": start_time,
            "end_time": end_time,
        },
        as_dict=True,
    )

    return [
        _normalize_payment_row(row)
        for row in rows
    ]


def _unbatched_card_rows(shift, terminal=None):
    rows = _payment_rows(shift, "Credit Card", terminal)
    if not rows:
        return []
    names = [row.payment_row_name for row in rows]
    used = set(
        row[0]
        for row in frappe.db.sql(
            """
            SELECT item.payment_row_name
            FROM `tabCard Settlement Batch Item` item
            INNER JOIN `tabCard Settlement Batch` batch
                ON batch.name = item.parent
            WHERE item.payment_row_name IN %(names)s
              AND batch.docstatus != 2
            """,
            {"names": tuple(names)},
        )
    )
    return [row for row in rows if row.payment_row_name not in used]


def _cash_ledger(shift):
    """
    Calculate drawer cash from shift-linked documents instead of GL
    creation time. This keeps an old Under Review shift isolated from
    a newer Active shift even though both use Cashier Till - C.
    """
    account = shift.get("cash_account") or CASH_ACCOUNT

    cash_sales_rows = [
        row
        for row in _payment_rows(shift, "Cash")
        if str(row.destination_account or "") == account
    ]
    cash_sales = _money(
        sum(_money(row.amount) for row in cash_sales_rows)
    )

    movement_rows = frappe.get_all(
        "Shift Cash Movement",
        filters={
            "shift_reference": shift.name,
            "docstatus": 1,
        },
        fields=[
            "name",
            "movement_type",
            "direction",
            "amount",
            "source_account",
            "target_account",
        ],
        limit_page_length=5000,
    )

    movement_in = 0.0
    movement_out = 0.0

    for row in movement_rows:
        if row.movement_type in FINAL_CASH_MOVEMENT_TYPES:
            continue

        amount = _money(row.amount)

        if (
            row.direction == "In"
            and row.target_account == account
        ):
            movement_in += amount

        if (
            row.direction == "Out"
            and row.source_account == account
        ):
            movement_out += amount

    employee_advances = _money(
        sum(
            _money(row.advance_amount)
            for row in frappe.get_all(
                "Employee Cash Advance",
                filters={
                    "shift_reference": shift.name,
                    "docstatus": 1,
                },
                fields=["advance_amount"],
                limit_page_length=5000,
            )
        )
    )

    opening_movement = _opening_movement_name(shift)
    legacy_opening = (
        0.0
        if opening_movement
        else _money(shift.opening_balance)
    )

    handover_filters = {
        "shift_reference": shift.name,
        "handover_method": "Cash",
        "docstatus": 1,
    }
    delivery_handover_cash = _money(
        sum(
            _money(row.amount)
            for row in frappe.get_all(
                "Delivery Handover",
                filters=handover_filters,
                fields=["amount"],
                limit_page_length=5000,
            )
        )
    )

    cash_in = _money(
        legacy_opening
        + movement_in
        + cash_sales
        + delivery_handover_cash
    )
    cash_out = _money(
        movement_out + employee_advances
    )
    expected_cash = _money(cash_in - cash_out)

    return {
        "account": account,
        "cash_in": cash_in,
        "cash_out": cash_out,
        "cash_sales": cash_sales,
        "movement_in": _money(movement_in),
        "movement_out": _money(movement_out),
        "employee_advances": employee_advances,
        "delivery_handover_cash": delivery_handover_cash,
        "net_movement": expected_cash,
        "expected_cash": expected_cash,
        "opening_cash_movement": opening_movement,
        "closing_cash_movement": _closing_movement_name(shift),
    }


def _payment_summary(shift):
    grouped = {}

    for row in _payment_rows(shift):
        mode = (
            row.mode_of_payment
            or "Unknown"
        )
        data = grouped.setdefault(
            mode,
            {
                "mode_of_payment": mode,
                "amount": 0,
                "source_keys": set(),
            },
        )
        data["amount"] += _money(
            row.amount
        )
        data["source_keys"].add(
            row.payment_source_key
            or row.payment_row_name
        )

    output = []

    for row in grouped.values():
        output.append(
            frappe._dict(
                {
                    "mode_of_payment": (
                        row["mode_of_payment"]
                    ),
                    "amount": _money(
                        row["amount"]
                    ),
                    "transaction_count": len(
                        row["source_keys"]
                    ),
                }
            )
        )

    return sorted(
        output,
        key=lambda value: (
            value.mode_of_payment
        ),
    )



def _cashflow_row(
    category,
    direction,
    amount,
    doctype,
    name,
    party="",
    user="",
    timestamp=None,
    note="",
    *,
    open_doctype=None,
    open_name=None,
    can_cancel=False,
    cancel_doctype=None,
    cancel_name=None,
):
    return {
        "category": category,
        "direction": direction,
        "amount": _money(amount),
        "voucher_type": doctype,
        "voucher_no": name,
        "party": party or "",
        "user": user or "",
        "time": timestamp,
        "note": note or "",
        "open_doctype": open_doctype or doctype,
        "open_name": open_name or name,
        "can_cancel": bool(can_cancel),
        "cancel_doctype": cancel_doctype or "",
        "cancel_name": cancel_name or "",
    }


def _shift_gl_control(shift, account):
    start_time, end_time = _shift_window(shift)
    opening = frappe.db.sql(
        """
        select coalesce(sum(debit-credit), 0)
        from `tabGL Entry`
        where company=%s and account=%s and is_cancelled=0 and creation < %s
        """,
        (shift.company, account, start_time),
    )[0][0]
    movement = frappe.db.sql(
        """
        select coalesce(sum(debit), 0), coalesce(sum(credit), 0),
               coalesce(sum(debit-credit), 0)
        from `tabGL Entry`
        where company=%s and account=%s and is_cancelled=0
          and creation >= %s and creation <= %s
        """,
        (shift.company, account, start_time, end_time),
    )[0]
    closing = _money(opening + movement[2])
    return {
        "opening_balance": _money(opening),
        "cash_in": _money(movement[0]),
        "cash_out": _money(movement[1]),
        "net_movement": _money(movement[2]),
        "closing_balance": closing,
    }


def _full_cashflow_report(shift):
    """Explain every cash inflow/outflow for the selected shift.

    Sales are reported independently. Expected cash is then built from cash
    sales plus non-sales receipts minus all cash payments. Payment Entries that
    settle Sales Invoices are excluded from non-sales categories to prevent
    double counting.
    """
    account = shift.get("cash_account") or CASH_ACCOUNT
    start_time, end_time = _shift_window(shift)
    sales_rows = _payment_rows(shift)

    sales = {
        "cash": 0.0,
        "card": 0.0,
        "instapay": 0.0,
        "wallet": 0.0,
        "prepaid": 0.0,
        "returns": 0.0,
        "net_sales": 0.0,
    }
    details = []
    cash_refunds_from_sales = 0.0
    cash_sales_outside_till = 0.0
    payment_entry_names = sorted({
        row.payment_source_name
        for row in sales_rows
        if (
            row.payment_source_type == "Payment Entry"
            and row.payment_source_name
        )
    })
    payment_destinations = {}
    if payment_entry_names:
        payment_destinations = {
            row.name: row.paid_to
            for row in frappe.get_all(
                "Payment Entry",
                filters={"name": ["in", payment_entry_names]},
                fields=["name", "paid_to"],
                limit_page_length=len(payment_entry_names),
            )
        }
    for row in sales_rows:
        amount = _money(row.amount)
        mode = str(row.mode_of_payment or "").strip().lower()
        sales["net_sales"] += amount
        if amount < 0:
            sales["returns"] += abs(amount)
        if mode == "cash" or str(row.destination_account or "") == account:
            if amount >= 0:
                sales["cash"] += amount
                paid_to = payment_destinations.get(
                    row.payment_source_name
                )
                if paid_to and paid_to != account:
                    cash_sales_outside_till += amount
            elif not row.destination_account or row.destination_account == account:
                cash_refunds_from_sales += abs(amount)
        elif mode in ("credit card", "card"):
            sales["card"] += amount
        elif mode in ("insta pay", "instapay"):
            sales["instapay"] += amount
        elif mode in ("wallet", "mobile wallet"):
            sales["wallet"] += amount
        details.append(
            _cashflow_row(
                "Cash Sale" if mode == "cash" and amount >= 0 else "Sales / Returns",
                "In" if amount >= 0 else "Out",
                abs(amount),
                row.payment_source_type,
                row.payment_source_name,
                row.customer_name or row.customer,
                "",
                row.transaction_time,
                row.mode_of_payment,
                open_doctype=(
                    "Payment Entry"
                    if row.payment_source_type == "Payment Entry"
                    else "Sales Invoice"
                ),
                open_name=(
                    row.payment_source_name
                    if row.payment_source_type == "Payment Entry"
                    else row.sales_invoice
                ),
            )
        )

    if _has_field("Sales Invoice", "custom_prepaid_amount"):
        prepaid = frappe.db.sql(
            f"""
            select coalesce(sum(custom_prepaid_amount), 0)
            from `tabSales Invoice`
            where docstatus=1
              and coalesce({SHIFT_LINK_FIELD}, '')=%s
            """,
            (shift.name,),
        )[0][0]
        sales["prepaid"] = _money(prepaid)

    receipts = {
        "opening_float": 0.0,
        "main_safe_refill": 0.0,
        "supplier_receipts": 0.0,
        "driver_cash_deposits": 0.0,
        "other_cash_receipts": 0.0,
    }
    payments = {
        "supplier_payments": 0.0,
        "operating_expenses": 0.0,
        "employee_advances": 0.0,
        "transfers_to_main_safe": 0.0,
        "customer_cash_refunds": _money(cash_refunds_from_sales),
        "other_cash_payments": 0.0,
    }

    movement_fields = [
        "name", "movement_type", "direction", "amount", "source_account",
        "target_account", "supplier", "employee", "creation", "owner", "description",
        "journal_entry",
    ]
    if _has_field("Shift Cash Movement", "payment_entry"):
        movement_fields.append("payment_entry")
    movements = frappe.get_all(
        "Shift Cash Movement",
        filters={"shift_reference": shift.name, "docstatus": 1},
        fields=movement_fields,
        order_by="movement_date asc, creation asc",
        limit_page_length=5000,
    )
    linked_payment_entries = set()
    linked_journal_entries = set()
    movement_category = {
        "Opening Float": ("receipts", "opening_float", "Opening Float"),
        "Till Refill": ("receipts", "main_safe_refill", "Main Safe / Till Refill"),
        "Under Review Driver Cash Deposit": ("receipts", "driver_cash_deposits", "Driver Cash Deposit"),
        "Other Cash Receipt": ("receipts", "other_cash_receipts", "Other Cash Receipt"),
        "Supplier Payment": ("payments", "supplier_payments", "Supplier Payment"),
        "Operating Expense": ("payments", "operating_expenses", "Operating Expense"),
        "Employee Advance": ("payments", "employee_advances", "Employee Advance"),
        "Transfer to Main Safe": ("payments", "transfers_to_main_safe", "Transfer to Main Safe"),
        "Return Opening Float": ("payments", "transfers_to_main_safe", "Return Opening Float"),
        "Cash Sales Deposit": ("payments", "transfers_to_main_safe", "Cash Sales Deposit"),
        "Unused Till Refill Return": ("payments", "transfers_to_main_safe", "Unused Till Refill Return"),
        "Other Cash Return": ("payments", "other_cash_payments", "Other Cash Return"),
        "Customer Cash Refund": ("payments", "customer_cash_refunds", "Customer Cash Refund"),
        "Other Cash Payment": ("payments", "other_cash_payments", "Other Cash Payment"),
    }
    closing_names = {
        shift.get("closing_cash_movement"),
        shift.get("opening_float_return_movement"),
        shift.get("cash_sales_deposit_movement"),
        shift.get("till_refill_return_movement"),
        shift.get("other_cash_return_movement"),
    }
    for row in movements:
        if row.name in closing_names or row.movement_type in {
            "Return Opening Float",
            "Cash Sales Deposit",
            "Unused Till Refill Return",
            "Other Cash Return",
            "Approved Shift Cash Deposit",
        }:
            continue
        if row.get("payment_entry"):
            linked_payment_entries.add(row.payment_entry)
        if row.get("journal_entry"):
            linked_journal_entries.add(row.journal_entry)
        target = movement_category.get(row.movement_type)
        if not target:
            target = (
                "receipts" if row.direction == "In" else "payments",
                "other_cash_receipts" if row.direction == "In" else "other_cash_payments",
                row.movement_type or "Other Cash Movement",
            )
        bucket = receipts if target[0] == "receipts" else payments
        bucket[target[1]] = _money(bucket[target[1]] + row.amount)
        details.append(
            _cashflow_row(
                target[2], row.direction, row.amount, "Shift Cash Movement", row.name,
                row.supplier or row.employee or "", row.owner, row.creation, row.description,
                can_cancel=(row.movement_type != "Opening Float"),
                cancel_doctype="Shift Cash Movement",
                cancel_name=row.name,
            )
        )

    # Employee Cash Advance has its own official document and Journal Entry.
    advances = frappe.get_all(
        "Employee Cash Advance",
        filters={"shift_reference": shift.name, "docstatus": 1},
        fields=["name", "employee", "advance_amount", "creation", "owner", "purpose", "journal_entry"],
        limit_page_length=5000,
    )
    for row in advances:
        if row.get("journal_entry"):
            linked_journal_entries.add(row.journal_entry)
        payments["employee_advances"] = _money(payments["employee_advances"] + row.advance_amount)
        details.append(
            _cashflow_row(
                "Employee Advance",
                "Out",
                row.advance_amount,
                "Employee Cash Advance",
                row.name,
                row.employee,
                row.owner,
                row.creation,
                row.purpose,
                can_cancel=True,
                cancel_doctype="Employee Cash Advance",
                cancel_name=row.name,
            )
        )

    unposted_driver_cash_deposits = 0.0
    handovers = frappe.get_all(
        "Delivery Handover",
        filters={"shift_reference": shift.name, "handover_method": "Cash", "docstatus": 1},
        fields=["name", "delivery_boy", "amount", "creation", "owner", "notes", "journal_entry"],
        limit_page_length=5000,
    )
    for row in handovers:
        if row.get("journal_entry"):
            linked_journal_entries.add(row.journal_entry)
        receipts["driver_cash_deposits"] = _money(receipts["driver_cash_deposits"] + row.amount)
        if not row.get("journal_entry"):
            unposted_driver_cash_deposits = _money(
                unposted_driver_cash_deposits + row.amount
            )
        details.append(
            _cashflow_row(
                "Driver Cash Deposit",
                "In",
                row.amount,
                "Delivery Handover",
                row.name,
                row.delivery_boy,
                row.owner,
                row.creation,
                row.notes,
                can_cancel=True,
                cancel_doctype="Delivery Handover",
                cancel_name=row.name,
            )
        )

    pe_shift_terms = []
    for fieldname in (SHIFT_LINK_FIELD, COLLECTION_SHIFT_FIELD, "custom_sales_shift", "custom_delivery_shift"):
        if _has_field("Payment Entry", fieldname):
            pe_shift_terms.append(f"coalesce(pe.{fieldname}, '')=%(shift)s")
    pe_shift_clause = " or ".join(pe_shift_terms) or "0=1"
    pe_rows = frappe.db.sql(
        f"""
        select pe.name, pe.payment_type, pe.party_type, pe.party, pe.paid_from, pe.paid_to,
               pe.paid_amount, pe.received_amount, pe.creation, pe.owner, pe.remarks
        from `tabPayment Entry` pe
        where pe.docstatus=1
          and ({pe_shift_clause})
          and (pe.paid_from=%(account)s or pe.paid_to=%(account)s)
          and pe.creation >= %(start)s and pe.creation <= %(end)s
        order by pe.creation, pe.name
        """,
        {"shift": shift.name, "account": account, "start": start_time, "end": end_time},
        as_dict=True,
    )
    for pe in pe_rows:
        if pe.name in linked_payment_entries:
            continue
        has_sales_reference = frappe.db.exists(
            "Payment Entry Reference",
            {"parent": pe.name, "reference_doctype": "Sales Invoice"},
        )
        if has_sales_reference:
            continue
        incoming = pe.paid_to == account
        amount = _money(pe.received_amount if incoming else pe.paid_amount)
        if amount <= TOLERANCE:
            continue
        if incoming and pe.party_type == "Supplier":
            bucket, key, label = receipts, "supplier_receipts", "Supplier Receipt"
        elif not incoming and pe.party_type == "Supplier":
            bucket, key, label = payments, "supplier_payments", "Supplier Payment"
        elif not incoming and pe.party_type == "Customer":
            bucket, key, label = payments, "customer_cash_refunds", "Customer Cash Refund"
        elif not incoming and pe.party_type == "Employee":
            bucket, key, label = payments, "employee_advances", "Employee Advance"
        elif pe.payment_type == "Internal Transfer" and incoming:
            bucket, key, label = receipts, "main_safe_refill", "Main Safe / Till Refill"
        elif pe.payment_type == "Internal Transfer" and not incoming:
            bucket, key, label = payments, "transfers_to_main_safe", "Transfer to Main Safe"
        elif incoming:
            bucket, key, label = receipts, "other_cash_receipts", "Other Cash Receipt"
        else:
            bucket, key, label = payments, "other_cash_payments", "Other Cash Payment"
        bucket[key] = _money(bucket[key] + amount)
        details.append(
            _cashflow_row(
                label,
                "In" if incoming else "Out",
                amount,
                "Payment Entry",
                pe.name,
                pe.party,
                pe.owner,
                pe.creation,
                pe.remarks,
                can_cancel=True,
                cancel_doctype="Payment Entry",
                cancel_name=pe.name,
            )
        )

    # Direct Journal Entries are allowed only through the central guard and
    # canonical shift link. Count their net till effect unless an operational
    # Shift Cash Movement or Employee Cash Advance already explains the entry.
    if _has_field("Journal Entry", SHIFT_LINK_FIELD):
        journal_rows = frappe.db.sql(
            f"""
            select je.name, je.creation, je.owner, je.user_remark,
                   coalesce(sum(gle.debit - gle.credit), 0) as net_effect
            from `tabJournal Entry` je
            inner join `tabGL Entry` gle
                on gle.voucher_type='Journal Entry'
               and gle.voucher_no=je.name
               and gle.company=je.company
            where je.docstatus=1
              and coalesce(je.{SHIFT_LINK_FIELD}, '')=%(shift)s
              and gle.account=%(account)s
              and gle.is_cancelled=0
              and gle.creation >= %(start)s and gle.creation <= %(end)s
            group by je.name, je.creation, je.owner, je.user_remark
            order by je.creation, je.name
            """,
            {"shift": shift.name, "account": account, "start": start_time, "end": end_time},
            as_dict=True,
        )
        for journal in journal_rows:
            if journal.name in linked_journal_entries:
                continue
            net_effect = _money(journal.net_effect)
            if abs(net_effect) <= TOLERANCE:
                continue
            incoming = net_effect > 0
            amount = abs(net_effect)
            bucket = receipts if incoming else payments
            key = "other_cash_receipts" if incoming else "other_cash_payments"
            label = "Other Cash Receipt" if incoming else "Other Cash Payment"
            bucket[key] = _money(bucket[key] + amount)
            details.append(
                _cashflow_row(
                    label,
                    "In" if incoming else "Out",
                    amount,
                    "Journal Entry",
                    journal.name,
                    "",
                    journal.owner,
                    journal.creation,
                    journal.user_remark,
                    can_cancel=True,
                    cancel_doctype="Journal Entry",
                    cancel_name=journal.name,
                )
            )

    sales = {key: _money(value) for key, value in sales.items()}
    receipts = {key: _money(value) for key, value in receipts.items()}
    payments = {key: _money(value) for key, value in payments.items()}
    cash_sales_outside_till = _money(cash_sales_outside_till)
    cash_sales_in_till = _money(
        sales["cash"] - cash_sales_outside_till
    )
    non_sales_receipts = _money(sum(receipts.values()))
    total_payments = _money(sum(payments.values()))
    expected_cash = _money(
        cash_sales_in_till + non_sales_receipts - total_payments
    )
    gl = _shift_gl_control(shift, account)
    gl["ledger_closing_balance"] = _money(gl["closing_balance"])
    gl["pending_driver_cash_deposits"] = _money(
        unposted_driver_cash_deposits
    )
    gl["closing_balance"] = _money(
        gl["ledger_closing_balance"]
        + gl["pending_driver_cash_deposits"]
    )
    return {
        "account": account,
        "sales": sales,
        "cash_sales_in_till": cash_sales_in_till,
        "cash_sales_outside_till": cash_sales_outside_till,
        "receipts": receipts,
        "payments": payments,
        "non_sales_receipts": non_sales_receipts,
        "total_payments": total_payments,
        "expected_cash": expected_cash,
        "gl": gl,
        "control_difference": _money(expected_cash - gl["closing_balance"]),
        "details": sorted(details, key=lambda row: (str(row.get("time") or ""), row.get("voucher_no") or "")),
    }


def _orphan_till_gl_rows(shift):
    account = shift.get("cash_account") or CASH_ACCOUNT
    start_time, end_time = _shift_window(shift)
    rows = frappe.db.sql(
        """
        select name, posting_date, creation, voucher_type, voucher_no, debit, credit
        from `tabGL Entry`
        where company=%s and account=%s and is_cancelled=0
          and creation >= %s and creation <= %s
        order by creation, name
        """,
        (shift.company, account, start_time, end_time),
        as_dict=True,
    )
    orphan = []
    for row in rows:
        linked = ""
        if row.voucher_type == "Payment Entry" and frappe.db.exists("Payment Entry", row.voucher_no):
            fields = [field for field in (SHIFT_LINK_FIELD, COLLECTION_SHIFT_FIELD, "custom_sales_shift", "custom_delivery_shift") if _has_field("Payment Entry", field)]
            values = frappe.db.get_value("Payment Entry", row.voucher_no, fields, as_dict=True) or {}
            linked = values.get(SHIFT_LINK_FIELD) or values.get(COLLECTION_SHIFT_FIELD) or values.get("custom_sales_shift") or values.get("custom_delivery_shift") or ""
        elif row.voucher_type == "Sales Invoice" and frappe.db.exists("Sales Invoice", row.voucher_no):
            linked = frappe.db.get_value("Sales Invoice", row.voucher_no, SHIFT_LINK_FIELD) or ""
        elif row.voucher_type == "Journal Entry" and frappe.db.exists("Journal Entry", row.voucher_no):
            if _has_field("Journal Entry", SHIFT_LINK_FIELD):
                linked = frappe.db.get_value("Journal Entry", row.voucher_no, SHIFT_LINK_FIELD) or ""
            if not linked:
                linked = frappe.db.get_value("Shift Cash Movement", {"journal_entry": row.voucher_no, "docstatus": ["!=", 2]}, "shift_reference") or ""
            if not linked:
                linked = frappe.db.get_value("Employee Cash Advance", {"journal_entry": row.voucher_no, "docstatus": ["!=", 2]}, "shift_reference") or ""
        # A Cash Drawer GL row explicitly linked to another shift belongs
        # to that shift and is not orphaned for the current shift window.
        # Only rows with no operational shift link are true orphan rows.
        if not linked:
            row["detected_shift"] = ""
            orphan.append(row)
    return orphan


def _shift_warnings(shift):
    if _shift_operational_state(shift) != ACTIVE_SHIFT:
        return []
    hours = max(0, (now_datetime() - get_datetime(shift.start_time or shift.creation)).total_seconds() / 3600)
    if hours <= 16:
        return []
    return [{
        "code": "LONG_OPEN_SHIFT",
        "message": _("Shift {0} has remained open for {1:.1f} hours. Review and freeze/close it immediately.").format(shift.name, hours),
        "open_hours": flt(hours, 2),
    }]


def _terminal_summary(shift):
    terminals = frappe.get_all(
        "Card POS Terminal",
        filters={"company": shift.company or COMPANY, "enabled": 1},
        fields=[
            "name", "terminal_name", "terminal_code", "bank_label",
            "clearing_account", "destination_bank_account",
        ],
        order_by="bank_label asc, terminal_name asc",
        limit_page_length=500,
    )
    batches = frappe.get_all(
        "Card Settlement Batch",
        filters={"shift_reference": shift.name, "docstatus": ["!=", 2]},
        fields=[
            "name", "pos_terminal", "batch_number", "system_total", "machine_total",
            "difference", "status", "outstanding_amount", "docstatus", "close_time",
        ],
        order_by="creation desc",
        limit_page_length=1000,
    )
    by_terminal = {}
    for row in batches:
        by_terminal.setdefault(row.pos_terminal, []).append(row)
    output = []
    for terminal in terminals:
        rows = _unbatched_card_rows(shift, terminal.name)
        output.append(
            frappe._dict(
                {
                    **terminal,
                    "unbatched_count": len(rows),
                    "unbatched_total": _money(
                        sum(_money(row.amount) for row in rows)
                    ),
                    "batches": by_terminal.get(
                        terminal.name,
                        [],
                    ),
                }
            )
        )
    return output



def _outside_delivery_orders_for_shift(shift):
    """Orders whose driver has not physically returned for this delivery shift.

    Delivered orders are intentionally included until the driver presses
    "Returned to Pharmacy".  This keeps the operational trip open even when
    there is no cash to hand over (for example, prepaid deliveries).
    """
    if not shift:
        return []
    meta = frappe.get_meta("Sales Invoice")
    if not meta.has_field("custom_delivery_status") or not meta.has_field("custom_delivery_boy"):
        return []

    fields = [
        "name",
        "customer",
        "customer_name",
        "grand_total",
        "custom_delivery_status",
        "custom_delivery_boy",
        "creation",
    ]
    for fieldname in (DRIVER_RETURN_STATUS_FIELD, SALES_SHIFT_FIELD, DELIVERY_SHIFT_FIELD):
        if meta.has_field(fieldname):
            fields.append(fieldname)

    rows = frappe.get_all(
        "Sales Invoice",
        filters={
            "docstatus": 1,
            "is_return": 0,
            "custom_order_type": "Home Delivery",
            "custom_delivery_boy": ["!=", ""],
        },
        fields=fields,
        order_by="creation asc",
        limit_page_length=5000,
    )

    output = []
    for row in rows:
        if _effective_delivery_shift(row) != shift.name:
            continue
        delivery_status = str(row.get("custom_delivery_status") or "").strip()
        physical_status = str(row.get(DRIVER_RETURN_STATUS_FIELD) or "").strip()
        is_outside = physical_status in {DRIVER_OUT, DRIVER_RETURNING}
        if not physical_status and delivery_status in {"Out for Delivery", "Returning to Pharmacy"}:
            is_outside = True
        if is_outside:
            output.append(row)
    return output


def _active_delivery_orders(shift=None, delivery_boy=None):
    meta = frappe.get_meta("Sales Invoice")
    if not meta.has_field("custom_delivery_status"):
        return []

    filters = {"docstatus": 1, "is_return": 0}
    if meta.has_field("custom_order_type"):
        filters["custom_order_type"] = "Home Delivery"
    if delivery_boy and meta.has_field("custom_delivery_boy"):
        filters["custom_delivery_boy"] = delivery_boy

    fields = [
        "name",
        "customer",
        "customer_name",
        "grand_total",
        "outstanding_amount",
        "custom_delivery_status",
        "creation",
        "posting_date",
        "posting_time",
    ]
    for fieldname in [
        "custom_delivery_boy",
        SALES_INVOICE_BRANCH_FIELD,
        SALES_SHIFT_FIELD,
        DELIVERY_SHIFT_FIELD,
        "custom_original_delivery_shift",
    ]:
        if meta.has_field(fieldname):
            fields.append(fieldname)

    rows = frappe.get_all(
        "Sales Invoice",
        filters=filters,
        fields=fields,
        order_by="posting_date asc, posting_time asc, creation asc",
        limit_page_length=5000,
    )

    active = []
    for row in rows:
        status = str(row.custom_delivery_status or "").strip()
        if status in FINAL_DELIVERY_STATUSES:
            continue
        if shift and _effective_delivery_shift(row) != shift.name:
            continue
        active.append(row)
    return active


def _has_active_delivery_trip(invoice_name):
    if not frappe.db.exists("DocType", "Delivery Stop"):
        return False
    stop_meta = frappe.get_meta("Delivery Stop")
    invoice_field = None
    for candidate in ["custom_parent_delivery_invoice", "sales_invoice"]:
        if stop_meta.has_field(candidate):
            invoice_field = candidate
            break
    if not invoice_field:
        return False

    rows = frappe.get_all(
        "Delivery Stop",
        filters={invoice_field: invoice_name},
        fields=["parent"],
        limit_page_length=100,
    )
    parents = list({row.parent for row in rows if row.parent})
    if not parents:
        return False

    trips = frappe.get_all(
        "Delivery Trip",
        filters={
            "name": ["in", parents],
            "docstatus": ["!=", 2],
            "status": ["not in", ["Completed", "Cancelled"]],
        },
        pluck="name",
        limit_page_length=100,
    )
    return bool(trips)


def _transferable_delivery_orders(shift):
    rows = _active_delivery_orders(shift)
    output = []
    for row in rows:
        status = str(row.custom_delivery_status or "").strip()
        if status not in TRANSFERABLE_DELIVERY_STATUSES:
            continue
        if str(row.get("custom_delivery_boy") or "").strip():
            continue
        if _has_active_delivery_trip(row.name):
            continue
        output.append(row)
    return output


@frappe.whitelist()
def get_transferable_delivery_orders(shift_name):
    frappe.only_for("System Manager")
    shift = _get_shift(shift_name)
    rows = _transferable_delivery_orders(shift)
    return [
        {
            "invoice": row.name,
            "customer": row.customer_name or row.customer,
            "status": row.custom_delivery_status or "Draft",
            "amount": _money(row.grand_total),
            "sales_shift": row.get(SALES_SHIFT_FIELD) or "",
            "delivery_shift": _effective_delivery_shift(row),
        }
        for row in rows
    ]


def _expand_add_on_invoices(invoice_names):
    names = set(invoice_names or [])
    meta = frappe.get_meta("Sales Invoice")
    if not meta.has_field("custom_parent_delivery_invoice"):
        return list(names)

    queue = list(names)
    while queue:
        parent = queue.pop(0)
        children = frappe.get_all(
            "Sales Invoice",
            filters={
                "custom_parent_delivery_invoice": parent,
                "docstatus": 1,
            },
            pluck="name",
            limit_page_length=1000,
        )
        for child in children:
            if child not in names:
                names.add(child)
                queue.append(child)
    return list(names)


def _transfer_delivery_orders(old_shift, new_shift, invoice_names, reason=None):
    _old_shift, old_branch = require_attributed_shift(old_shift.name)
    _new_shift, new_branch = require_attributed_shift(new_shift.name)
    if old_branch != new_branch:
        frappe.throw(
            _(
                "Delivery orders cannot transfer across Branches ({0} to {1})."
            ).format(
                frappe.bold(old_branch),
                frappe.bold(new_branch),
            )
        )

    invoice_names = _expand_add_on_invoices(invoice_names)
    allowed = {row.name: row for row in _transferable_delivery_orders(old_shift)}
    transferred = []
    skipped = []
    reason = str(reason or "Shift rollover - unassigned delivery order").strip()

    for invoice_name in invoice_names:
        row = allowed.get(invoice_name)
        if not row:
            skipped.append({"invoice": invoice_name, "reason": "Order is no longer transferable."})
            continue
        invoice_branch = str(row.get(SALES_INVOICE_BRANCH_FIELD) or "").strip()
        if not invoice_branch:
            skipped.append(
                {
                    "invoice": invoice_name,
                    "reason": "Order has no canonical Branch attribution.",
                }
            )
            continue
        if invoice_branch != old_branch:
            skipped.append(
                {
                    "invoice": invoice_name,
                    "reason": "Order Branch does not match the source Shift Branch.",
                }
            )
            continue

        invoice = frappe.get_doc("Sales Invoice", invoice_name, for_update=True)
        if (invoice.get("custom_delivery_boy") or invoice.get("custom_delivery_settlement")
                or _effective_delivery_shift(invoice) != old_shift.name):
            skipped.append({"invoice": invoice_name, "reason": "Order is assigned or its shift changed."})
            continue

        original_delivery_shift = (
            row.get("custom_original_delivery_shift")
            or _effective_delivery_shift(row)
            or old_shift.name
        )
        transfer = frappe.new_doc("Delivery Shift Transfer")
        transfer.sales_invoice = invoice_name
        transfer.original_sales_shift = row.get(SALES_SHIFT_FIELD) or ""
        transfer.original_delivery_shift = original_delivery_shift
        transfer.from_delivery_shift = old_shift.name
        transfer.to_delivery_shift = new_shift.name
        transfer.delivery_status = row.custom_delivery_status or "Draft"
        transfer.transferred_by = frappe.session.user
        transfer.transferred_at = now_datetime()
        transfer.reason = reason
        transfer.flags.ignore_permissions = True
        transfer.insert(ignore_permissions=True)
        transfer.flags.ignore_permissions = True
        transfer.submit()

        values = {DELIVERY_SHIFT_FIELD: new_shift.name}
        if _has_field("Sales Invoice", "custom_original_delivery_shift"):
            values["custom_original_delivery_shift"] = original_delivery_shift
        if _has_field("Sales Invoice", "custom_last_delivery_transfer"):
            values["custom_last_delivery_transfer"] = transfer.name
        frappe.db.set_value("Sales Invoice", invoice_name, values, update_modified=False)
        transferred.append({"invoice": invoice_name, "transfer": transfer.name})

    return {"transferred": transferred, "skipped": skipped}


@frappe.whitelist()
def diagnose_pending_delivery_orders(shift_name):
    frappe.only_for("System Manager")

    shift = frappe.get_doc(
        "Pharmacy Shift Closing",
        shift_name,
    )
    rows = _active_delivery_orders(shift)

    return {
        "shift": shift.name,
        "active_count": len(rows),
        "orders": [
            {
                "invoice": row.name,
                "status": row.custom_delivery_status or "",
                "delivery_boy": row.custom_delivery_boy or "",
                "amount": _money(row.grand_total),
                "pharmacy_shift": row.get(SHIFT_LINK_FIELD) or "",
                "delivery_shift": _effective_delivery_shift(row),
            }
            for row in rows
        ],
        "ready": not bool(rows),
    }


def _driver_shortages_for_shift(
    shift,
    delivery_boy,
):
    if not frappe.db.exists(
        "DocType",
        "Driver Shortage",
    ):
        return []

    return frappe.get_all(
        "Driver Shortage",
        filters={
            "shift_reference": shift.name,
            "employee": delivery_boy,
            "docstatus": ["!=", 2],
        },
        fields=[
            "name",
            "shortage_amount",
            "docstatus",
            "creation",
        ],
        order_by="creation desc",
        limit_page_length=5000,
    )


def _delivery_cash_rows(shift, delivery_boy=None):
    rows = []

    for row in _payment_rows(shift, "Cash"):
        if row.channel != "Delivery":
            continue
        if not row.delivery_boy:
            continue
        if delivery_boy and row.delivery_boy != delivery_boy:
            continue
        if row.collection_received_by != "Delivery Boy":
            continue
        if _money(row.amount) <= TOLERANCE:
            continue
        if (
            row.destination_account
            and row.destination_account
            != "Delivery Cash In Transit - C"
        ):
            continue

        rows.append(row)

    return rows


def _delivery_driver_summaries(shift):
    branch = str(shift.get(BRANCH_FIELD) or "").strip()
    outstanding_rows = _delivery_outstanding_rows(branch=branch)
    outstanding_by_driver = {}
    for row in outstanding_rows:
        outstanding_by_driver.setdefault(row.delivery_boy, []).append(row)

    handovers = frappe.get_all(
        "Delivery Handover",
        filters={
            "shift_reference": shift.name,
            "handover_method": "Cash",
            "docstatus": 1,
        },
        fields=[
            "name",
            "delivery_boy",
            "delivery_settlement",
            "handover_type",
            "amount",
            "driver_shortage",
            "received_at",
        ],
        order_by="creation asc",
        limit_page_length=5000,
    )
    handovers_by_driver = {}
    for row in handovers:
        handovers_by_driver.setdefault(row.delivery_boy, []).append(row)

    shortages = frappe.get_all(
        "Driver Shortage",
        filters={
            "shift_reference": shift.name,
            "docstatus": ["!=", 2],
        },
        fields=["name", "employee", "shortage_amount", "delivery_settlement"],
        limit_page_length=5000,
    ) if frappe.db.exists("DocType", "Driver Shortage") else []
    shortages_by_driver = {}
    for row in shortages:
        shortages_by_driver.setdefault(row.employee, []).append(row)

    settlements = frappe.get_all(
        "Delivery Settlement",
        filters={
            "shift_reference": shift.name,
            "docstatus": ["!=", 2],
        },
        fields=[
            "name",
            "delivery_boy",
            BRANCH_FIELD,
            "docstatus",
            "settlement_status",
            "total_expected",
            "total_handed_over",
            "remaining_with_driver",
            "creation",
        ],
        order_by="creation desc",
        limit_page_length=5000,
    )
    settlement_by_driver = {}
    for row in settlements:
        settlement_by_driver.setdefault(row.delivery_boy, row)

    outside_shift_orders = _outside_delivery_orders_for_shift(shift)
    outside_by_driver = {}
    for row in outside_shift_orders:
        if row.custom_delivery_boy:
            outside_by_driver.setdefault(row.custom_delivery_boy, []).append(row)

    drivers = (
        set(outstanding_by_driver)
        | set(handovers_by_driver)
        | set(shortages_by_driver)
        | set(outside_by_driver)
    )
    employee_names = {
        row.name: row.employee_name
        for row in frappe.get_all(
            "Employee",
            filters={"name": ["in", list(drivers)]} if drivers else {"name": ""},
            fields=["name", "employee_name"],
            limit_page_length=5000,
        )
    } if drivers else {}

    output = []
    for delivery_boy in drivers:
        driver_outstanding = outstanding_by_driver.get(delivery_boy, [])
        driver_handovers = handovers_by_driver.get(delivery_boy, [])
        driver_shortages = shortages_by_driver.get(delivery_boy, [])
        settlement = settlement_by_driver.get(delivery_boy)

        outstanding_amount = _money(sum(_money(row.remaining_amount) for row in driver_outstanding))
        handed_over = _money(sum(_money(row.amount) for row in driver_handovers))
        shortage_amount = _money(sum(_money(row.shortage_amount) for row in driver_shortages))
        expected_amount = _money(outstanding_amount + handed_over + shortage_amount)
        remaining = max(0, _money(expected_amount - handed_over - shortage_amount))

        final_handover = next(
            (row for row in reversed(driver_handovers) if row.handover_type == "Final Settlement"),
            None,
        )
        settlement_finalized = bool(
            settlement
            and settlement.docstatus == 1
            and settlement.settlement_status in ("Settled", "Disputed")
        )
        active_orders = _active_delivery_orders(shift, delivery_boy)
        # Global outside state prevents receiving this driver's cash in any
        # collection shift.  Shift-local outside rows also ensure prepaid or
        # zero-cash trips still appear and block their delivery shift.
        outside_orders = driver_outside_orders(delivery_boy)
        if not outside_orders and outside_by_driver.get(delivery_boy):
            outside_orders = [
                frappe._dict(
                    {
                        "name": row.name,
                        "customer_name": row.customer_name or row.customer,
                        "grand_total": row.grand_total,
                        "status": row.custom_delivery_status,
                        "driver_return_status": row.get(DRIVER_RETURN_STATUS_FIELD) or DRIVER_OUT,
                    }
                )
                for row in outside_by_driver.get(delivery_boy, [])
            ]
        can_receive_handover = not bool(outside_orders)
        final_submitted = bool(
            remaining <= TOLERANCE
            and not active_orders
            and can_receive_handover
            and (
                final_handover
                or settlement_finalized
                or outstanding_amount <= TOLERANCE
            )
        )

        output.append(
            frappe._dict(
                {
                    "delivery_boy": delivery_boy,
                    "employee_name": employee_names.get(delivery_boy, delivery_boy),
                    "expected_amount": expected_amount,
                    "handed_over_amount": handed_over,
                    "remaining_amount": remaining,
                    "final_submitted": 1 if final_submitted else 0,
                    "shortage_amount": shortage_amount,
                    "shortage": driver_shortages[0].name if driver_shortages else "",
                    "settlement": settlement.name if settlement else "",
                    "settlement_status": settlement.settlement_status if settlement else "Not Started",
                    "payment_count": len(driver_outstanding),
                    "active_order_count": len(active_orders),
                    "can_receive_handover": 1 if can_receive_handover else 0,
                    "driver_return_state": "At Pharmacy" if can_receive_handover else "Outside Pharmacy",
                    "outside_order_count": len(outside_orders),
                    "outside_orders": [
                        {
                            "name": row.name,
                            "customer_name": row.customer_name,
                            "grand_total": _money(row.grand_total),
                            "status": row.status,
                            "driver_return_status": row.driver_return_status,
                        }
                        for row in outside_orders
                    ],
                    "active_orders": [
                        {
                            "name": row.name,
                            "customer_name": row.customer_name or row.customer,
                            "grand_total": _money(row.grand_total),
                            "status": row.custom_delivery_status,
                            "delivery_shift": _effective_delivery_shift(row),
                        }
                        for row in active_orders
                    ],
                }
            )
        )

    output.sort(key=lambda row: (row.employee_name, row.delivery_boy))
    return output


def _custody_cash_rows(settlement, *, for_update=False):
    names = {row.invoice_number for row in settlement.invoices}
    sources = _all_delivery_cash_rows(
        settlement.delivery_boy, invoice_names=names, for_update=for_update,
    )
    allocated = {}
    for allocation in _submitted_handover_allocations(invoice_names=names, for_update=for_update):
        key = allocation.payment_source_key
        allocated[key] = allocated.get(key, 0) + flt(allocation.amount)
    for row in sources:
        row.remaining_amount = max(0, _money(row.original_amount - allocated.get(row.payment_source_key, 0)))
    return sources


def _custody_cash_summary(settlement, *, for_update=False):
    sources = _custody_cash_rows(settlement, for_update=for_update)
    remaining = _money(sum(row.remaining_amount for row in sources))
    handovers = frappe.db.get_values(
        "Delivery Handover",
        filters={"delivery_settlement": settlement.name, "handover_method": "Cash", "docstatus": 1},
        fieldname=["amount", "received_at"],
        order_by="creation asc", as_dict=True, for_update=for_update,
    )
    received = _money(sum(flt(row.amount) for row in handovers))
    invoices = cycle_invoices(settlement.name, for_update=for_update)
    by_name = {row.name: row for row in invoices}
    active = [row for row in invoices if row.custom_delivery_status not in FINAL_DELIVERY_STATUSES]
    outside = [
        row for row in invoices
        if (physical_order(row, by_name).custom_driver_return_status in OUTSIDE
            or (row.custom_delivery_status == "Delivered"
                and physical_order(row, by_name).custom_driver_return_status != "Returned to Pharmacy"))
    ]
    return frappe._dict(
        delivery_boy=settlement.delivery_boy,
        employee_name=frappe.db.get_value("Employee", settlement.delivery_boy, "employee_name"),
        settlement=settlement.name,
        settlement_status=settlement.settlement_status,
        expected_amount=_money(received + remaining),
        handed_over_amount=received,
        remaining_amount=remaining,
        handover_count=len(handovers),
        last_handover_at=handovers[-1].received_at if handovers else None,
        active_orders=[dict(name=row.name, status=row.custom_delivery_status,
                            delivery_shift=settlement.shift_reference) for row in active],
        can_receive_handover=not outside,
        outside_orders=[dict(name=row.name, status=row.custom_delivery_status) for row in outside],
        final_submitted=False,
        can_finalize=bool(invoices and not active and not outside),
        cash_sources=sources,
    )


def _open_custody_summaries(shift):
    names = frappe.get_all(
        "Delivery Settlement",
        filters={"shift_reference": shift.name, "branch": shift.branch, "docstatus": 0,
                 "settlement_status": ["in", ["Open", "Partial Handover"]]},
        pluck="name",
    )
    summaries = []
    for name in names:
        settlement = frappe.get_doc("Delivery Settlement", name)
        if settlement.invoices:
            summary = _custody_cash_summary(settlement)
            del summary["cash_sources"]
            summaries.append(summary)
    return summaries


def _ensure_driver_shortage(
    settlement,
    final_handover,
    expected_amount,
    handed_over_amount,
    reason,
):
    shortage_amount = max(
        0,
        _money(
            expected_amount - handed_over_amount
        ),
    )

    if shortage_amount <= TOLERANCE:
        return None

    existing = frappe.db.get_value(
        "Driver Shortage",
        {
            "delivery_settlement": settlement.name,
            "docstatus": ["!=", 2],
        },
        "name",
    )
    if existing:
        return frappe.get_doc(
            "Driver Shortage",
            existing,
        )

    shortage = frappe.new_doc(
        "Driver Shortage"
    )
    shortage.company = frappe.db.get_value("Pharmacy Shift Closing", settlement.shift_reference, "company")
    shortage.employee = settlement.delivery_boy
    shortage.shift_reference = settlement.shift_reference
    shortage.delivery_settlement = settlement.name
    shortage.shortage_date = nowdate()
    shortage.currency = frappe.db.get_value(
        "Company",
        COMPANY,
        "default_currency",
    ) or "EGP"
    shortage.delivery_transit_account = (
        "Delivery Cash In Transit - C"
    )
    shortage.employee_shortage_account = (
        "Employee Shortage - C"
    )
    shortage.expected_amount = expected_amount
    shortage.handed_over_amount = handed_over_amount
    shortage.shortage_amount = shortage_amount
    shortage.recovered_amount = 0
    shortage.outstanding_amount = shortage_amount
    shortage.recovery_method = "Salary Deduction"
    shortage.reason = (
        reason
        or _(
            "Shortage recorded during final driver settlement."
        )
    )
    shortage.status = "Open"
    shortage.payroll_status = "Not Scheduled"
    shortage.delivery_handover = (
        final_handover.name
        if final_handover
        else ""
    )
    shortage.flags.ignore_permissions = True
    shortage.insert(ignore_permissions=True)

    # The shortage is approved and posted only when the shift review
    # is finally approved. Keeping it in Draft avoids posting balances
    # while the shift is still Under Review.

    if final_handover and _has_field(
        "Delivery Handover",
        "driver_shortage",
    ):
        frappe.db.set_value(
            "Delivery Handover",
            final_handover.name,
            "driver_shortage",
            shortage.name,
            update_modified=False,
        )

    return shortage


@frappe.whitelist()
def get_delivery_handover_summary(shift_name):
    frappe.only_for("System Manager")
    return _open_custody_summaries(_get_shift(shift_name))


@frappe.whitelist(methods=["POST"])
def submit_delivery_handover(shift_name, delivery_boy, handover_type, amount, notes=None,
                             settlement_name=None, request_id=None):
    frappe.only_for("System Manager")
    shift = lock_shift(shift_name, allow_review=True)
    if (handover_type not in {"Partial Handover", "Final Settlement"}
            or not settlement_name or not re.fullmatch(r"[a-f0-9]{32}", request_id or "")):
        frappe.throw(_("Select a custody cycle and provide a valid handover request."))

    settlement = frappe.get_doc("Delivery Settlement", settlement_name, for_update=True)
    if (settlement.shift_reference != shift.name or settlement.branch != shift.branch
            or settlement.delivery_boy != delivery_boy):
        frappe.throw(_("The delivery custody cycle does not match this shift, branch and driver."))

    amount = _money(amount)
    notes = (notes or "").strip()
    previous = frappe.db.get_value(
        "Delivery Handover",
        {"delivery_settlement": settlement.name, "reference_number": request_id},
        ["name", "docstatus", "amount", "handover_type", "driver_shortage"], as_dict=True, for_update=True,
    )
    if previous:
        if previous.docstatus != 1:
            frappe.throw(_("This handover request already belongs to a non-submitted record."))
        if _money(previous.amount) != amount or previous.handover_type != handover_type:
            frappe.throw(_("This handover request was already used with different details."))
        return _custody_handover_result(settlement, previous.name, handover_type, previous.driver_shortage)
    if not is_open_cycle(settlement):
        # An approval with no final handover may be prepaid or fully covered by partial receipts.
        if (handover_type == "Final Settlement" and amount == 0
                and _approved_without_final_handover(settlement)):
            return _custody_handover_result(settlement, None, handover_type, None)
        frappe.throw(_("This delivery custody cycle is already closed."))
    current = open_cycle(shift, delivery_boy)
    if not current or current.name != settlement.name:
        frappe.throw(_("Select the current open delivery custody cycle."))

    assert_cycle_membership(settlement, for_update=True, verify_rows=True)
    summary = _custody_cash_summary(settlement, for_update=True)
    members = {row.invoice_number for row in settlement.invoices}
    if not members or not summary.can_receive_handover or driver_outside_orders(delivery_boy):
        frappe.throw(_("The driver must return to the pharmacy before handover."))
    if handover_type == "Final Settlement" and not summary.can_finalize:
        frappe.throw(_("Finish the orders in this custody cycle before final approval."))
    remaining = summary.remaining_amount
    if amount < 0 or amount > remaining + TOLERANCE:
        frappe.throw(_("Handover amount must be within the cash remaining in this cycle."))
    if handover_type == "Partial Handover" and amount <= TOLERANCE:
        frappe.throw(_("Partial handover amount must be greater than zero."))

    final = handover_type == "Final Settlement"
    shortage_amount = _money(max(0, remaining - amount)) if final else 0
    if shortage_amount > TOLERANCE and not notes:
        frappe.throw(_("Enter the reason for the shortage before final settlement."))

    allocations = _build_delivery_allocations(
        summary.cash_sources, amount, shortage_amount, shift.name,
    )
    if abs(sum(flt(row["amount"]) for row in allocations) - amount - shortage_amount) > TOLERANCE:
        frappe.throw(_("Custody handover allocations do not match the cash and shortage."))
    handover = shortage = None
    with custody_write():
        if amount > TOLERANCE or shortage_amount > TOLERANCE:
            handover = frappe.new_doc("Delivery Handover")
            handover.update(dict(
                delivery_settlement=settlement.name, delivery_boy=delivery_boy, shift_reference=shift.name,
                branch=shift.branch, handover_type=handover_type, handover_method="Cash", amount=amount,
                received_by=frappe.session.user, received_at=now_datetime(), notes=notes,
                reference_number=request_id,
            ))
            if _has_field("Delivery Handover", COLLECTION_SHIFT_FIELD):
                handover.set(COLLECTION_SHIFT_FIELD, shift.name)
            for values in allocations:
                handover.append("custom_allocations", values)
            handover.insert(ignore_permissions=True)
            handover.flags.ignore_permissions = True
            handover.submit()

        total_handed_over = _money(summary.handed_over_amount + amount)
        for member in settlement.invoices:
            sources = [row for row in summary.cash_sources if row.sales_invoice == member.invoice_number]
            if sources:
                member.amount = _money(sum(row.original_amount for row in sources))
                member.confirmed_collection_amount = member.amount
                member.collection_received_by = "Delivery Boy"
                member.collection_status = "Confirmed"
                member.mode_of_payment = "Cash"
                member.payment_entry = sources[0].payment_entry or None
        settlement.total_expected = summary.expected_amount
        settlement.total_collected_by_driver = summary.expected_amount
        settlement.paid_cash = summary.expected_amount
        settlement.total_handed_over = total_handed_over
        settlement.handover_count = summary.handover_count + bool(handover)
        settlement.last_handover_at = handover.received_at if handover else summary.last_handover_at
        settlement.remaining_with_driver = 0 if final else _money(remaining - amount)
        if final:
            if shortage_amount > TOLERANCE:
                shortage = _ensure_driver_shortage(
                    settlement, handover, summary.expected_amount, total_handed_over, notes,
                )
            settlement.final_difference = _money(total_handed_over - summary.expected_amount)
            settlement.difference_reason = notes if shortage else ""
            settlement.settlement_status = "Disputed" if shortage else "Settled"
        else:
            settlement.settlement_status = "Partial Handover"

        settlement.save(ignore_permissions=True)
        if final:
            settlement.flags.ignore_permissions = True
            settlement.submit()

    _refresh_payment_entry_collection_shifts(
        [row["payment_entry"] for row in allocations if row.get("payment_entry")],
    )
    # Frappe commits the POST only after successful completion.
    return _custody_handover_result(settlement, handover.name if handover else None,
                                   handover_type, shortage.name if shortage else None)


def _approved_without_final_handover(settlement):
    if (settlement.docstatus != 1 or settlement.settlement_status != "Settled"
            or settlement.remaining_with_driver or settlement.final_difference
            or abs(flt(settlement.total_expected) - flt(settlement.total_handed_over)) > TOLERANCE):
        return False
    return not frappe.db.get_value(
        "Delivery Handover",
        {"delivery_settlement": settlement.name, "handover_type": "Final Settlement", "docstatus": 1},
        "name", for_update=True,
    )


def _custody_handover_result(settlement, handover, handover_type, shortage):
    return {
        "settlement": settlement.name,
        "handover": handover,
        "handover_type": handover_type,
        "expected_amount": settlement.total_expected,
        "handed_over_amount": settlement.total_handed_over,
        "shortage_amount": abs(flt(settlement.final_difference)) if shortage else 0,
        "shortage": shortage,
        "settlement_status": settlement.settlement_status,
    }


def _blockers(
    shift,
    terminals,
    include_electronic=True,
    ignored_delivery_invoices=None,
):
    blockers = []
    ignored_delivery_invoices = set(ignored_delivery_invoices or [])
    for terminal in terminals:
        if terminal.unbatched_count:
            blockers.append(
                {
                    "code": "UNBATCHED_CARD",
                    "message": _("توجد عمليات فيزا لم تدخل في تقفيلة ماكينة بعد. اعمل تقفيل للماكينة ثم اعتمد الـBatch قبل إغلاق الوردية."),
                    "rows": [{"terminal": terminal.terminal_name, "count": terminal.unbatched_count, "amount": terminal.unbatched_total}],
                }
            )
        draft = [row for row in terminal.batches if row.docstatus == 0]
        if draft:
            blockers.append({"code": "DRAFT_CARD_BATCH", "message": _("توجد تقفيلات ماكينة فيزا ما زالت Draft. افتحها وراجعها ثم اعمل Submit."), "rows": draft})

    if include_electronic:
        summary = {row.mode_of_payment: _money(row.amount) for row in _payment_summary(shift)}
        for mode in ("Insta Pay", "Wallet"):
            if abs(summary.get(mode, 0)) <= TOLERANCE:
                continue
            reconciliations = frappe.get_all(
                "Shift Payment Reconciliation",
                filters={
                    "shift_reference": shift.name,
                    "mode_of_payment": mode,
                    "docstatus": 1,
                },
                fields=[
                    "name",
                    "reviewed_amount",
                    "journal_entry",
                ],
                limit_page_length=1000,
            )

            reconciled_amount = _money(
                sum(
                    _money(row.reviewed_amount)
                    for row in reconciliations
                )
            )

            difference = _money(
                summary[mode] - reconciled_amount
            )

            if abs(difference) > TOLERANCE:
                blockers.append(
                    {
                        "code": "MOP_NOT_RECONCILED",
                        "message": _(
                            "{0} has not been fully reviewed and confirmed."
                        ).format(mode),
                        "rows": [
                            {
                                "sales_total": summary[mode],
                                "reconciled_total": reconciled_amount,
                                "difference": difference,
                            }
                        ],
                    }
                )

    driver_summaries = _delivery_driver_summaries(shift)
    drivers_not_returned = [
        row
        for row in driver_summaries
        if not row.final_submitted
        and not cint(row.can_receive_handover)
    ]
    if drivers_not_returned:
        blockers.append(
            {
                "code": "DRIVER_NOT_RETURNED",
                "message": _(
                    "يوجد طيارون لم يسجلوا الرجوع للصيدلية بعد. يجب تسجيل الرجوع أولًا، ثم استلام أي عهدة نقدية إن وجدت."
                ),
                "rows": drivers_not_returned,
            }
        )

    active_delivery_orders = [
        row
        for row in _active_delivery_orders(shift)
        if row.name not in ignored_delivery_invoices
    ]
    if active_delivery_orders:
        blockers.append(
            {
                "code": "ACTIVE_DELIVERY_ORDERS",
                "message": _(
                    "توجد أوردرات دليفري ما زالت نشطة. يجب تسليمها أو إلغاؤها أو ترحيلها رسميًا قبل إغلاق الوردية."
                ),
                "rows": [
                    {
                        "invoice": row.name,
                        "customer": (
                            row.customer_name
                            or row.customer
                        ),
                        "delivery_boy": (
                            row.custom_delivery_boy
                        ),
                        "status": (
                            row.custom_delivery_status
                        ),
                        "grand_total": _money(
                            row.grand_total
                        ),
                    }
                    for row in active_delivery_orders
                ],
            }
        )

    if frappe.db.exists("DocType", "Delivery Return Request"):
        return_requests = frappe.get_all(
            "Delivery Return Request",
            filters={
                "delivery_shift": shift.name,
                "status": ["not in", ["Partial Return Completed", "Full Return Completed", "Cancelled"]],
            },
            fields=["name", "sales_invoice", "return_type", "status", "delivery_boy", "estimated_return_amount"],
            order_by="creation asc",
            limit_page_length=1000,
        )
        if return_requests:
            blockers.append(
                {
                    "code": "OPEN_DELIVERY_RETURN_REQUESTS",
                    "message": _(
                        "توجد طلبات مرتجع دليفري لم تكتمل. استلم البضاعة وأنشئ أو اعتمد Credit Note قبل إغلاق الوردية."
                    ),
                    "rows": return_requests,
                }
            )

    unsettled = [
        row
        for row in driver_summaries
        if row.remaining_amount > TOLERANCE
        and not row.final_submitted
    ]
    if unsettled:
        blockers.append(
            {
                "code": "DELIVERY_NOT_SETTLED",
                "message": _(
                    "توجد متحصلات نقدية ما زالت مع الطيارين. استلمها جزئيًا أو نفّذ التقفيل النهائي قبل إغلاق الوردية."
                ),
                "rows": unsettled,
            }
        )

    open_cycles = _open_custody_summaries(shift)
    if open_cycles:
        blockers.append({
            "code": "OPEN_DELIVERY_CUSTODY",
            "message": _("Approve final settlement for each open delivery custody cycle."),
            "rows": open_cycles,
        })

    orphan_rows = _orphan_till_gl_rows(shift)
    if orphan_rows:
        blockers.append({
            "code": "ORPHAN_TILL_GL",
            "message": _("There are Cash Drawer GL Entries inside the shift window that are not linked to this shift."),
            "rows": orphan_rows,
        })

    for doctype, code, message in [
        ("Shift Cash Movement", "DRAFT_CASH_MOVEMENT", _("توجد حركات نقدية ما زالت Draft.")),
        ("Employee Cash Advance", "DRAFT_ADVANCE", _("توجد سلف موظفين ما زالت Draft.")),
    ]:
        rows = frappe.get_all(doctype, filters={"shift_reference": shift.name, "docstatus": 0}, pluck="name", limit_page_length=1000)
        if rows:
            blockers.append({"code": code, "message": message, "rows": rows})
    return blockers



def _rollover_summary(shift):
    state = _shift_operational_state(shift)
    current_due = _money(
        _cash_ledger(shift)["expected_cash"]
    )

    if state != UNDER_REVIEW_SHIFT:
        return {
            "new_shift": "",
            "new_opening_balance": 0.0,
            "net_safe_cash": 0.0,
            "remaining_cash_due": current_due,
        }

    new_shift_name = (
        shift.get("custom_rollover_new_shift")
        if _has_field(
            "Pharmacy Shift Closing",
            "custom_rollover_new_shift",
        )
        else ""
    )
    new_opening_balance = _money(
        shift.get("custom_rollover_new_opening_balance")
    )
    counted_cash = _money(
        shift.get("custom_review_actual_cash")
    )

    return {
        "new_shift": new_shift_name or "",
        "new_opening_balance": new_opening_balance,
        # No old-shift cash is posted to Main Safe at freeze time.
        "net_safe_cash": 0.0,
        "remaining_cash_due": counted_cash,
    }


@frappe.whitelist()
def get_dashboard(shift_name=None, branch=None):
    frappe.only_for("System Manager")

    branch = str(branch or "").strip()
    active = _current_open_shift(branch=branch)
    review_rows = _under_review_shift_rows(branch=branch)
    shift = _get_shift(shift_name) if shift_name else (
        frappe.get_doc(
            "Pharmacy Shift Closing",
            active.name,
        )
        if active
        else None
    )

    under_review = [
        {
            "name": row.name,
            "branch": row.get(BRANCH_FIELD) or "",
            "cashier": row.cashier,
            "company": row.company,
            "start_time": row.start_time or row.creation,
            "cutoff_time": row.get(SHIFT_CUTOFF_FIELD) or row.end_time,
            "expected_cash": _money(row.get("custom_review_expected_cash")),
            "actual_cash": _money(row.get("custom_review_actual_cash")),
            "difference": _money(row.get("custom_review_difference")),
            "cash_reference": row.get("custom_review_cash_reference") or "",
            "review_started_at": row.get("custom_review_started_at"),
            "review_started_by": row.get("custom_review_started_by"),
        }
        for row in review_rows
    ]

    if not shift:
        return {
            "has_open_shift": False,
            "has_active_shift": False,
            "active_shift": "",
            "under_review_shifts": under_review,
        }

    state = _shift_operational_state(shift)
    terminals = _terminal_summary(shift)
    rollover = _rollover_summary(shift)

    return {
        "has_open_shift": True,
        "has_active_shift": bool(active),
        "active_shift": active.name if active else "",
        "under_review_shifts": under_review,
        "shift": {
            "name": shift.name,
            "branch": shift.get(BRANCH_FIELD) or "",
            "cashier": shift.cashier,
            "company": shift.company,
            "status": shift.status,
            "operational_status": state,
            "is_under_review": state == UNDER_REVIEW_SHIFT,
            "start_time": shift.start_time or shift.creation,
            "cutoff_time": shift.get(SHIFT_CUTOFF_FIELD) or shift.end_time,
            "opening_balance": _money(shift.opening_balance),
            "actual_cash": _money(shift.actual_cash),
            "cash_drawer": shift.get(CASH_DRAWER_FIELD) or "",
            "cash_account": shift.get("cash_account") or CASH_ACCOUNT,
            "opening_cash_movement": _opening_movement_name(shift),
            "closing_cash_movement": _closing_movement_name(shift),
            "review_expected_cash": _money(shift.get("custom_review_expected_cash")),
            "review_actual_cash": _money(shift.get("custom_review_actual_cash")),
            "review_difference": _money(shift.get("custom_review_difference")),
            "review_cash_reference": shift.get("custom_review_cash_reference") or "",
            "review_notes": shift.get("custom_review_notes") or "",
            "review_gl_balance": _money(shift.get("custom_review_gl_balance")),
            "review_snapshot_frozen": bool(shift.get("custom_review_cashflow_snapshot")),
            "can_cancel_review": bool(
                state == UNDER_REVIEW_SHIFT
                and not shift.get("custom_rollover_new_shift")
                and not shift.get("custom_final_posted_at")
            ),
            "cash_difference_resolution": shift.get("custom_cash_difference_resolution") or "",
            "cash_difference_employee": shift.get("custom_cash_difference_employee") or "",
            "cash_difference_account": shift.get("custom_cash_difference_account") or "",
            "cash_difference_journal": shift.get("custom_cash_difference_journal") or "",
            "rollover_new_shift": rollover["new_shift"],
            "rollover_new_opening_balance": rollover["new_opening_balance"],
            "rollover_net_safe_cash": rollover["net_safe_cash"],
            "remaining_cash_due": rollover["remaining_cash_due"],
        },
        "cash": _cash_ledger(shift),
        "cashflow": _full_cashflow_report(shift),
        "warnings": _shift_warnings(shift),
        "payment_summary": _payment_summary(shift),
        "delivery_drivers": _delivery_driver_summaries(shift),
        "terminals": terminals,
        "reconciliations": frappe.get_all(
            "Shift Payment Reconciliation",
            filters={"shift_reference": shift.name, "docstatus": ["!=", 2]},
            fields=["name", "mode_of_payment", "expected_amount", "reviewed_amount", "difference", "status", "journal_entry", "docstatus"],
            order_by="creation desc",
            limit_page_length=1000,
        ),
        "pending_bank_batches": frappe.get_all(
            "Card Settlement Batch",
            filters={"docstatus": 1, "status": ["in", ["Awaiting Bank Settlement", "Partially Settled"]]},
            fields=["name", "pos_terminal", "batch_number", "system_total", "settled_amount", "outstanding_amount", "status", "shift_reference"],
            order_by="close_time asc",
            limit_page_length=1000,
        ),
        "blockers": _blockers(shift, terminals),
    }


@frappe.whitelist()
def get_payment_details(
    shift_name,
    mode_of_payment=None,
    include_monthly_claims=1,
):
    frappe.only_for("System Manager")
    shift = _get_shift(shift_name)
    rows = _payment_rows(
        shift,
        mode_of_payment,
    )

    if (
        cint(include_monthly_claims)
        and not mode_of_payment
    ):
        rows.extend(
            _monthly_claim_rows(shift)
        )

    rows.sort(
        key=lambda row: (
            get_datetime(row.transaction_time),
            row.payment_source_name,
            row.payment_row_name,
        )
    )

    return rows


@frappe.whitelist()
def diagnose_shift_payments(shift_name=None):
    frappe.only_for("System Manager")
    shift = _get_shift(shift_name)
    rows = _payment_rows(shift)
    breakdown = {}

    for row in rows:
        key = (
            row.channel,
            row.mode_of_payment,
        )
        data = breakdown.setdefault(
            key,
            {
                "channel": row.channel,
                "mode_of_payment": (
                    row.mode_of_payment
                ),
                "amount": 0,
                "sources": set(),
            },
        )
        data["amount"] += _money(
            row.amount
        )
        data["sources"].add(
            row.payment_source_key
            or row.payment_row_name
        )

    summary = []

    for data in breakdown.values():
        summary.append(
            {
                "channel": data["channel"],
                "mode_of_payment": (
                    data["mode_of_payment"]
                ),
                "amount": _money(
                    data["amount"]
                ),
                "transaction_count": len(
                    data["sources"]
                ),
            }
        )

    summary.sort(
        key=lambda row: (
            row["channel"],
            row["mode_of_payment"],
        )
    )

    return {
        "shift": shift.name,
        "summary": summary,
        "rows": rows,
        "monthly_claims": (
            _monthly_claim_rows(shift)
        ),
    }


@frappe.whitelist()
def get_invoice_items(invoice_name):
    """Return invoice items for an in-page details dialog."""
    frappe.only_for("System Manager")

    if not frappe.db.exists("Sales Invoice", invoice_name):
        frappe.throw(_("Sales Invoice not found."))

    invoice = frappe.get_doc("Sales Invoice", invoice_name)
    item_meta = frappe.get_meta("Sales Invoice Item")

    rows = []
    for item in invoice.items:
        row = {
            "item_code": item.item_code,
            "item_name": item.item_name,
            "qty": _money(item.qty),
            "uom": item.uom,
            "rate": _money(item.rate),
            "amount": _money(item.amount),
            "discount_percentage": _money(item.discount_percentage),
            "warehouse": item.warehouse,
            "batch_no": "",
            "serial_and_batch_bundle": "",
        }

        if item_meta.has_field("batch_no"):
            row["batch_no"] = item.get("batch_no") or ""

        if item_meta.has_field("serial_and_batch_bundle"):
            row["serial_and_batch_bundle"] = item.get("serial_and_batch_bundle") or ""

        rows.append(row)

    return {
        "invoice": invoice.name,
        "customer": invoice.customer,
        "customer_name": invoice.customer_name,
        "posting_date": invoice.posting_date,
        "grand_total": _money(invoice.grand_total),
        "items": rows,
    }


def _create_shift_cash_movement(
    shift,
    movement_type,
    direction,
    amount,
    description,
    source_account,
    target_account,
    employee=None,
    supplier=None,
    expense_account=None,
    purchase_invoice=None,
    movement_date=None,
):
    doc = frappe.new_doc("Shift Cash Movement")
    doc.shift_reference = shift.name
    doc.company = shift.company
    doc.movement_date = (
        movement_date or now_datetime()
    )
    doc.movement_type = movement_type
    doc.direction = direction
    doc.amount = _money(amount)
    doc.source_account = source_account
    doc.target_account = target_account
    doc.employee = employee
    doc.supplier = supplier
    doc.expense_account = expense_account
    doc.description = description

    if _has_field("Shift Cash Movement", "purchase_invoice"):
        doc.purchase_invoice = purchase_invoice

    if movement_type in FINAL_CASH_MOVEMENT_TYPES and _shift_operational_state(shift) == UNDER_REVIEW_SHIFT:
        doc.flags.allow_under_review_shift_posting = True
    doc.flags.ignore_permissions = True
    doc.insert(ignore_permissions=True)
    doc.flags.ignore_permissions = True
    doc.submit()

    return {
        "doctype": doc.doctype,
        "name": doc.name,
        "journal_entry": frappe.db.get_value(
            doc.doctype,
            doc.name,
            "journal_entry",
        ),
        "payment_entry": (
            frappe.db.get_value(doc.doctype, doc.name, "payment_entry")
            if _has_field("Shift Cash Movement", "payment_entry")
            else ""
        ),
    }



def _submitted_journal_exists(journal_entry):
    if not journal_entry:
        return False

    return (
        frappe.db.get_value(
            "Journal Entry",
            journal_entry,
            "docstatus",
        )
        == 1
    )


def _ensure_cash_movement_journal(doc):
    linked = frappe.db.get_value(
        "Shift Cash Movement",
        doc.name,
        "journal_entry",
    )

    if _submitted_journal_exists(linked):
        return linked

    amount = _money(doc.amount)

    journal = frappe.new_doc("Journal Entry")
    journal.voucher_type = "Journal Entry"
    journal.company = doc.company
    journal.posting_date = frappe.utils.getdate(
        doc.movement_date or nowdate()
    )
    journal.user_remark = (
        "Shift cash movement "
        + doc.name
        + " - "
        + (doc.description or doc.movement_type)
    )

    debit_row = {
        "account": doc.target_account,
        "debit_in_account_currency": amount,
        "credit_in_account_currency": 0,
    }
    credit_row = {
        "account": doc.source_account,
        "debit_in_account_currency": 0,
        "credit_in_account_currency": amount,
    }

    if (
        doc.movement_type == "Supplier Payment"
        and doc.supplier
    ):
        debit_row["party_type"] = "Supplier"
        debit_row["party"] = doc.supplier

        if doc.get("purchase_invoice"):
            debit_row["reference_type"] = (
                "Purchase Invoice"
            )
            debit_row["reference_name"] = (
                doc.purchase_invoice
            )

    journal.append("accounts", debit_row)
    journal.append("accounts", credit_row)
    if journal.meta.has_field("custom_pharmacy_shift"):
        journal.custom_pharmacy_shift = doc.shift_reference
    journal.flags.ignore_permissions = True
    journal.insert(ignore_permissions=True)
    journal.flags.ignore_permissions = True
    journal.submit()

    frappe.db.set_value(
        "Shift Cash Movement",
        doc.name,
        {
            "journal_entry": journal.name,
            "status": "Posted",
            "posted_by": frappe.session.user,
            "posted_at": frappe.utils.now(),
        },
        update_modified=False,
    )

    return journal.name


def _shift_movement_total(
    shift_name,
    movement_type,
    direction=None,
):
    filters = {
        "shift_reference": shift_name,
        "movement_type": movement_type,
        "docstatus": 1,
    }

    if direction:
        filters["direction"] = direction

    rows = frappe.get_all(
        "Shift Cash Movement",
        filters=filters,
        fields=["amount"],
        limit_page_length=1000,
    )

    return _money(
        sum(_money(row.amount) for row in rows)
    )


def _closing_cash_breakdown(
    shift,
    actual_cash,
):
    """
    Split the physical drawer transfer into clear operational sources.

    Priority:
    1. Return the opening float.
    2. Deposit cash sales.
    3. Return unused till refills.
    4. Put any remaining amount in Other Cash Return.

    Cash expenses and advances already reduce the drawer through their
    own Journal Entries, so the allocation never exceeds actual cash.
    """
    remaining = _money(actual_cash)

    opening_total = _shift_movement_total(
        shift.name,
        "Opening Float",
        "In",
    )

    if opening_total <= TOLERANCE:
        opening_total = _money(
            shift.opening_balance
        )

    cash_account = shift.get("cash_account") or CASH_ACCOUNT
    cash_sales_total = _money(
        sum(
            _money(row.amount)
            for row in _payment_rows(
                shift,
                "Cash",
            )
            if str(row.destination_account or "") == cash_account
        )
    )

    refill_total = _shift_movement_total(
        shift.name,
        "Till Refill",
        "In",
    )

    desired = [
        (
            "Return Opening Float",
            opening_total,
            "Return opening float for shift ",
        ),
        (
            "Cash Sales Deposit",
            cash_sales_total,
            "Deposit cash sales for shift ",
        ),
        (
            "Unused Till Refill Return",
            refill_total,
            "Return unused till refill for shift ",
        ),
    ]

    allocations = []

    for movement_type, source_amount, description in desired:
        amount = min(
            max(_money(source_amount), 0),
            max(remaining, 0),
        )

        if amount > TOLERANCE:
            allocations.append(
                {
                    "movement_type": movement_type,
                    "amount": _money(amount),
                    "description": (
                        description + shift.name
                    ),
                }
            )
            remaining = _money(
                remaining - amount
            )

    if remaining > TOLERANCE:
        allocations.append(
            {
                "movement_type": "Other Cash Return",
                "amount": _money(remaining),
                "description": (
                    "Return other drawer cash for shift "
                    + shift.name
                ),
            }
        )

    return allocations


def _create_closing_cash_movements(
    shift,
    actual_cash,
):
    legacy = frappe.db.get_value(
        "Shift Cash Movement",
        {
            "shift_reference": shift.name,
            "movement_type": "Transfer to Main Safe",
            "docstatus": 1,
        },
        "name",
    )

    if legacy:
        return [
            {
                "movement_type": "Transfer to Main Safe",
                "name": legacy,
                "amount": _money(
                    frappe.db.get_value(
                        "Shift Cash Movement",
                        legacy,
                        "amount",
                    )
                ),
                "journal_entry": frappe.db.get_value(
                    "Shift Cash Movement",
                    legacy,
                    "journal_entry",
                ),
            }
        ]

    results = []
    cash_account = (
        shift.get("cash_account")
        or CASH_ACCOUNT
    )

    for row in _closing_cash_breakdown(
        shift,
        actual_cash,
    ):
        existing = frappe.db.get_value(
            "Shift Cash Movement",
            {
                "shift_reference": shift.name,
                "movement_type": row[
                    "movement_type"
                ],
                "docstatus": 1,
            },
            "name",
        )

        if existing:
            result = {
                "movement_type": row[
                    "movement_type"
                ],
                "name": existing,
                "amount": _money(
                    frappe.db.get_value(
                        "Shift Cash Movement",
                        existing,
                        "amount",
                    )
                ),
                "journal_entry": frappe.db.get_value(
                    "Shift Cash Movement",
                    existing,
                    "journal_entry",
                ),
            }
        else:
            created = _create_shift_cash_movement(
                shift=shift,
                movement_type=row[
                    "movement_type"
                ],
                direction="Out",
                amount=row["amount"],
                description=row[
                    "description"
                ],
                source_account=cash_account,
                target_account="Main Safe - C",
                movement_date=now_datetime(),
            )

            result = {
                "movement_type": row[
                    "movement_type"
                ],
                "amount": row["amount"],
                **created,
            }

        results.append(result)

        fieldname = CLOSING_MOVEMENT_FIELDS.get(
            row["movement_type"]
        )

        if (
            fieldname
            and _has_field(
                "Pharmacy Shift Closing",
                fieldname,
            )
        ):
            frappe.db.set_value(
                "Pharmacy Shift Closing",
                shift.name,
                fieldname,
                result["name"],
                update_modified=False,
            )

    if (
        results
        and _has_field(
            "Pharmacy Shift Closing",
            "closing_cash_movement",
        )
    ):
        frappe.db.set_value(
            "Pharmacy Shift Closing",
            shift.name,
            "closing_cash_movement",
            results[0]["name"],
            update_modified=False,
        )

    return results


def _ensure_reconciliation_journal(doc):
    linked = frappe.db.get_value(
        "Shift Payment Reconciliation",
        doc.name,
        "journal_entry",
    )

    if _submitted_journal_exists(linked):
        return linked

    gross_amount = _money(doc.reviewed_amount)
    fee_amount = _money(doc.fee_amount)
    net_amount = _money(
        gross_amount - fee_amount
    )

    if gross_amount <= 0:
        frappe.throw(
            _(
                "Reviewed amount must be greater than zero."
            )
        )

    journal = frappe.new_doc("Journal Entry")
    journal.voucher_type = "Journal Entry"
    journal.company = doc.company
    journal.posting_date = frappe.utils.getdate(
        doc.to_time or nowdate()
    )
    journal.user_remark = (
        "Shift payment reconciliation "
        + doc.name
        + " / "
        + doc.mode_of_payment
        + " / "
        + doc.shift_reference
    )

    if net_amount > 0:
        journal.append(
            "accounts",
            {
                "account": doc.destination_account,
                "debit_in_account_currency": net_amount,
                "credit_in_account_currency": 0,
            },
        )

    if fee_amount > 0:
        if not doc.fee_account:
            frappe.throw(
                _(
                    "Fee Account is required when a fee is entered."
                )
            )

        journal.append(
            "accounts",
            {
                "account": doc.fee_account,
                "debit_in_account_currency": fee_amount,
                "credit_in_account_currency": 0,
            },
        )

    journal.append(
        "accounts",
        {
            "account": doc.clearing_account,
            "debit_in_account_currency": 0,
            "credit_in_account_currency": gross_amount,
        },
    )

    journal.flags.ignore_permissions = True
    journal.insert(ignore_permissions=True)
    journal.flags.ignore_permissions = True
    journal.submit()

    frappe.db.set_value(
        "Shift Payment Reconciliation",
        doc.name,
        {
            "journal_entry": journal.name,
            "status": "Submitted",
        },
        update_modified=False,
    )

    return journal.name


def _new_payment_reconciliation(
    shift,
    mode_of_payment,
    expected_amount,
    rows,
    from_time=None,
    to_time=None,
    fee_amount=0,
):
    setup_name = frappe.db.get_value(
        "Payment Method Clearing Setup",
        {
            "company": shift.company,
            "mode_of_payment": mode_of_payment,
            "enabled": 1,
        },
        "name",
    )

    if not setup_name:
        frappe.throw(
            _(
                "No enabled clearing setup was found for {0}."
            ).format(mode_of_payment)
        )

    setup = frappe.get_doc(
        "Payment Method Clearing Setup",
        setup_name,
    )

    doc = frappe.new_doc(
        "Shift Payment Reconciliation"
    )
    doc.shift_reference = shift.name
    doc.company = shift.company
    doc.mode_of_payment = mode_of_payment
    doc.setup_reference = setup.name
    doc.from_time = (
        from_time
        or shift.start_time
        or shift.creation
    )
    doc.to_time = to_time or now_datetime()
    doc.clearing_account = setup.clearing_account
    doc.destination_account = (
        setup.destination_account
    )
    doc.settlement_policy = (
        setup.settlement_policy
    )
    doc.fee_account = setup.fee_account
    doc.expected_amount = _money(
        expected_amount
    )
    doc.reviewed_amount = _money(
        expected_amount
    )
    doc.fee_amount = _money(fee_amount)
    doc.difference = 0
    doc.net_transfer_amount = _money(
        expected_amount - fee_amount
    )

    for row in rows or []:
        doc.append(
            "transactions",
            {
                "sales_invoice": row.sales_invoice,
                "customer": row.customer,
                "order_type": row.order_type,
                "transaction_date": row.transaction_time,
                "reference_number": row.reference_no,
                "amount": row.amount,
                "verified": 1,
            },
        )

    doc.flags.ignore_permissions = True
    doc.insert(ignore_permissions=True)
    doc.flags.ignore_permissions = True
    doc.submit()

    _ensure_reconciliation_journal(doc)

    return doc


def _auto_reconcile_shift_modes(shift):
    created = []

    for mode in ("Insta Pay", "Wallet"):
        payment_rows = _payment_rows(
            shift,
            mode,
        )
        sales_total = _money(
            sum(
                _money(row.amount)
                for row in payment_rows
            )
        )

        reconciliations = frappe.get_all(
            "Shift Payment Reconciliation",
            filters={
                "shift_reference": shift.name,
                "mode_of_payment": mode,
                "docstatus": 1,
            },
            fields=[
                "name",
                "reviewed_amount",
                "to_time",
                "journal_entry",
            ],
            order_by="creation asc",
            limit_page_length=1000,
        )

        reconciled_total = 0
        latest_to_time = None

        for row in reconciliations:
            reconciled_total += _money(
                row.reviewed_amount
            )
            latest_to_time = (
                row.to_time or latest_to_time
            )

            doc = frappe.get_doc(
                "Shift Payment Reconciliation",
                row.name,
            )
            _ensure_reconciliation_journal(doc)

        difference = _money(
            sales_total - reconciled_total
        )

        if abs(difference) <= TOLERANCE:
            continue

        if difference < 0:
            frappe.throw(
                _(
                    "{0} reconciliations exceed the shift sales total. Review the existing reconciliation documents."
                ).format(mode)
            )

        delta_rows = payment_rows

        if latest_to_time:
            latest_dt = get_datetime(
                latest_to_time
            )
            delta_rows = [
                row
                for row in payment_rows
                if get_datetime(
                    row.transaction_time
                )
                > latest_dt
            ]

        doc = _new_payment_reconciliation(
            shift=shift,
            mode_of_payment=mode,
            expected_amount=difference,
            rows=delta_rows,
            from_time=(
                latest_to_time
                or shift.start_time
                or shift.creation
            ),
            to_time=(
                shift.end_time
                or now_datetime()
            ),
            fee_amount=0,
        )

        created.append(
            {
                "name": doc.name,
                "mode_of_payment": mode,
                "amount": difference,
                "journal_entry": frappe.db.get_value(
                    doc.doctype,
                    doc.name,
                    "journal_entry",
                ),
            }
        )

    return created


@frappe.whitelist()
def create_cash_action(
    shift_name,
    action_type,
    amount,
    description=None,
    movement_type=None,
    source_account=None,
    employee=None,
    purpose=None,
    recovery_method=None,
    expense_account=None,
    supplier=None,
    purchase_invoice=None,
    target_account=None,
):
    """Create and submit a cash-in, expense, supplier payment, or advance."""
    frappe.only_for("System Manager")

    shift = _get_shift(shift_name)
    amount = _money(amount)
    description = (description or purpose or "").strip()

    if amount <= 0:
        frappe.throw(_("Amount must be greater than zero."))

    cash_account = shift.get("cash_account") or CASH_ACCOUNT

    if action_type == "Cash In":
        source_account = source_account or "Main Safe - C"
        movement_type = movement_type or "Till Refill"
        result = _create_shift_cash_movement(
            shift=shift,
            movement_type=movement_type,
            direction="In",
            amount=amount,
            description=description or movement_type,
            source_account=source_account,
            target_account=cash_account,
        )

    elif action_type == "Employee Advance":
        if not employee:
            frappe.throw(_("Employee is required."))
        if not purpose:
            frappe.throw(_("Purpose is required."))

        doc = frappe.new_doc("Employee Cash Advance")
        doc.company = shift.company
        doc.employee = employee
        doc.shift_reference = shift.name
        doc.advance_date = nowdate()
        doc.cash_account = cash_account
        doc.employee_advance_account = "Employee Advances - C"
        doc.advance_amount = amount
        doc.purpose = purpose
        doc.recovery_method = recovery_method or "Cash Repayment"
        doc.notes = description or purpose
        doc.flags.ignore_permissions = True
        doc.insert(ignore_permissions=True)
        doc.flags.ignore_permissions = True
        doc.submit()

        result = {
            "doctype": doc.doctype,
            "name": doc.name,
            "journal_entry": frappe.db.get_value(doc.doctype, doc.name, "journal_entry"),
        }

    elif action_type == "Operating Expense":
        if not expense_account:
            frappe.throw(_("Expense Account is required."))
        result = _create_shift_cash_movement(
            shift=shift,
            movement_type="Operating Expense",
            direction="Out",
            amount=amount,
            description=description or "Operating Expense",
            source_account=cash_account,
            target_account=expense_account,
            expense_account=expense_account,
        )

    elif action_type == "Transfer to Main Safe":
        result = _create_shift_cash_movement(
            shift=shift,
            movement_type="Transfer to Main Safe",
            direction="Out",
            amount=amount,
            description=description or "Transfer to Main Safe",
            source_account=cash_account,
            target_account=target_account or MAIN_SAFE_ACCOUNT,
        )

    elif action_type == "Other Cash Payment":
        if not target_account:
            frappe.throw(_("Target Account is required."))
        result = _create_shift_cash_movement(
            shift=shift,
            movement_type="Other Cash Payment",
            direction="Out",
            amount=amount,
            description=description or "Other Cash Payment",
            source_account=cash_account,
            target_account=target_account,
        )

    elif action_type == "Supplier Payment":
        if not supplier:
            frappe.throw(_("Supplier is required."))

        payable_account = get_party_account("Supplier", supplier, shift.company)
        result = _create_shift_cash_movement(
            shift=shift,
            movement_type="Supplier Payment",
            direction="Out",
            amount=amount,
            description=description or "Supplier Payment",
            source_account=cash_account,
            target_account=payable_account,
            supplier=supplier,
            purchase_invoice=purchase_invoice,
        )

    else:
        frappe.throw(_("Unsupported cash action type."))

    frappe.db.commit()
    return result


@frappe.whitelist()
def get_card_bank_defaults(destination_bank_account=None, clearing_account=None):
    """Resolve clearing and fee accounts from active card terminals."""
    frappe.only_for("System Manager")

    filters = {"company": COMPANY, "enabled": 1}
    if destination_bank_account:
        filters["destination_bank_account"] = destination_bank_account
    if clearing_account:
        filters["clearing_account"] = clearing_account

    rows = frappe.get_all(
        "Card POS Terminal",
        filters=filters,
        fields=["clearing_account", "destination_bank_account", "fee_account"],
        order_by="creation asc",
        limit_page_length=100,
    )
    if not rows:
        return {}

    unique = {
        (row.clearing_account, row.destination_bank_account, row.fee_account or "")
        for row in rows
    }
    if len(unique) != 1:
        return {}

    clearing, destination, fee = next(iter(unique))
    return {
        "clearing_account": clearing,
        "destination_bank_account": destination,
        "fee_account": fee,
    }


def _drawer_for_shift(cash_drawer=None, company=None):
    company = company or COMPANY
    name = cash_drawer
    if not name:
        name = frappe.db.get_value(
            "Cash Drawer",
            {"company": company, "enabled": 1},
            "name",
            order_by="creation asc",
        )
    if not name:
        frappe.throw(_("No enabled Cash Drawer is configured for this company."))
    drawer = frappe.get_doc("Cash Drawer", name)
    if not drawer.enabled or drawer.company != company:
        frappe.throw(_("Invalid or disabled Cash Drawer."))
    if not drawer.cash_account:
        frappe.throw(_("The Cash Drawer has no Cash Account."))
    return drawer


def _create_shift_document(
    opening_balance=0,
    company=None,
    cash_drawer=None,
    branch=None,
):
    opening_balance = _money(opening_balance)
    company = company or COMPANY
    branch = resolve_operational_branch(
        company=company,
        requested_branch=branch,
    )
    drawer = _drawer_for_shift(cash_drawer, company)

    doc = frappe.new_doc("Pharmacy Shift Closing")
    doc.company = company
    doc.set(BRANCH_FIELD, branch)
    doc.cashier = frappe.session.user
    doc.status = "Open"
    doc.start_time = now_datetime()
    doc.opening_balance = opening_balance
    if _has_field("Pharmacy Shift Closing", "cash_account"):
        doc.cash_account = drawer.cash_account
    if _has_field("Pharmacy Shift Closing", CASH_DRAWER_FIELD):
        doc.set(CASH_DRAWER_FIELD, drawer.name)
    if _has_field("Pharmacy Shift Closing", SHIFT_STATE_FIELD):
        doc.set(SHIFT_STATE_FIELD, ACTIVE_SHIFT)

    doc.flags.ignore_permissions = True
    doc.insert(ignore_permissions=True)

    frappe.db.set_value(
        "Cash Drawer",
        drawer.name,
        {
            "current_responsible_user": frappe.session.user,
            "current_active_shift": doc.name,
        },
        update_modified=False,
    )

    opening_result = None
    if opening_balance > 0:
        opening_result = _create_shift_cash_movement(
            shift=doc,
            movement_type="Opening Float",
            direction="In",
            amount=opening_balance,
            description="Opening float for shift " + doc.name,
            source_account=MAIN_SAFE_ACCOUNT,
            target_account=drawer.cash_account,
            movement_date=doc.start_time,
        )
        if _has_field("Pharmacy Shift Closing", "opening_cash_movement"):
            frappe.db.set_value(
                "Pharmacy Shift Closing",
                doc.name,
                "opening_cash_movement",
                opening_result["name"],
                update_modified=False,
            )
    return doc, opening_result


@frappe.whitelist()
def create_shift(opening_balance=0, company=None, cash_drawer=None, branch=None):
    frappe.only_for("System Manager")
    company = company or COMPANY
    branch = resolve_operational_branch(
        company=company,
        requested_branch=branch,
    )
    if _current_open_shift(company, branch=branch):
        frappe.throw(
            _(
                "Branch {0} already has an active shift. Move it to Under Review or close it first."
            ).format(frappe.bold(branch))
        )

    doc, opening_result = _create_shift_document(
        opening_balance,
        company,
        cash_drawer,
        branch,
    )
    frappe.db.commit()
    return {
        "name": doc.name,
        "branch": doc.get(BRANCH_FIELD) or "",
        "cash_drawer": doc.get(CASH_DRAWER_FIELD) or "",
        "cash_account": doc.get("cash_account") or "",
        "opening_cash_movement": opening_result["name"] if opening_result else None,
        "opening_journal_entry": opening_result["journal_entry"] if opening_result else None,
    }



def _review_draft_documents(shift):
    draft_documents = []
    for doctype in ("Shift Cash Movement", "Employee Cash Advance"):
        names = frappe.get_all(
            doctype,
            filters={"shift_reference": shift.name, "docstatus": 0},
            pluck="name",
            limit_page_length=1000,
        )
        draft_documents.extend([doctype + ": " + name for name in names])

    if _has_field("Sales Invoice", SHIFT_LINK_FIELD):
        draft_invoices = frappe.get_all(
            "Sales Invoice",
            filters={SHIFT_LINK_FIELD: shift.name, "docstatus": 0},
            pluck="name",
            limit_page_length=1000,
        )
        draft_documents.extend(["Sales Invoice: " + name for name in draft_invoices])

    if _has_field("Payment Entry", SHIFT_LINK_FIELD):
        draft_payments = frappe.get_all(
            "Payment Entry",
            filters={SHIFT_LINK_FIELD: shift.name, "docstatus": 0},
            pluck="name",
            limit_page_length=1000,
        )
        draft_documents.extend(["Payment Entry: " + name for name in draft_payments])

    if _has_field("Journal Entry", SHIFT_LINK_FIELD):
        draft_journals = frappe.get_all(
            "Journal Entry",
            filters={SHIFT_LINK_FIELD: shift.name, "docstatus": 0},
            pluck="name",
            limit_page_length=1000,
        )
        draft_documents.extend(["Journal Entry: " + name for name in draft_journals])
    return draft_documents


def _validate_review_freeze_ready(shift):
    draft_documents = _review_draft_documents(shift)
    if draft_documents:
        frappe.throw(
            _("Resolve or cancel the following draft documents before moving the shift to review: {0}").format(
                ", ".join(draft_documents)
            )
        )

    orphan_rows = _orphan_till_gl_rows(shift)
    if orphan_rows:
        frappe.throw(
            _("Resolve orphan Cash Drawer GL Entries before freezing the shift: {0}").format(
                ", ".join(row.voucher_no for row in orphan_rows)
            )
        )


def _freeze_shift_for_review(
    shift,
    counted_cash,
    cash_reference=None,
    review_notes=None,
):
    """Freeze an active shift inside the current database transaction."""
    shift = _lock_shift_for_cash_review(shift.name, require_active=True)
    if _shift_operational_state(shift) != ACTIVE_SHIFT:
        frappe.throw(_("Only an active shift can be moved to review."))

    _validate_review_freeze_ready(shift)

    cashflow = _full_cashflow_report(shift)
    if abs(_money(cashflow.get("control_difference"))) > TOLERANCE:
        frappe.throw(_("Expected Cash does not match the Cash Drawer GL balance."))

    expected_cash = _money(cashflow["expected_cash"])
    counted_cash = _money(counted_cash)
    if counted_cash < -TOLERANCE:
        frappe.throw(_("Actual cash cannot be negative."))

    difference = _money(counted_cash - expected_cash)
    cutoff = now_datetime()

    shift.reload()
    shift.end_time = cutoff
    shift.actual_cash = counted_cash
    shift.expected_cash = expected_cash
    shift.difference = difference
    shift.total_cash_sales = _money(cashflow["sales"]["cash"])
    shift.total_expenses = _money(cashflow["total_payments"])
    shift.cash_additions = _money(cashflow["non_sales_receipts"])
    if _has_field("Pharmacy Shift Closing", SHIFT_STATE_FIELD):
        shift.set(SHIFT_STATE_FIELD, UNDER_REVIEW_SHIFT)
    if _has_field("Pharmacy Shift Closing", SHIFT_CUTOFF_FIELD):
        shift.set(SHIFT_CUTOFF_FIELD, cutoff)

    values = {
        "custom_review_started_at": cutoff,
        "custom_review_started_by": frappe.session.user,
        "custom_review_expected_cash": expected_cash,
        "custom_review_actual_cash": counted_cash,
        "custom_review_difference": difference,
        "custom_review_notes": str(review_notes or "").strip(),
        "custom_review_cash_reference": str(cash_reference or "").strip(),
        "custom_review_cashflow_snapshot": json.dumps(
            cashflow, ensure_ascii=False, default=str
        ),
        "custom_review_gl_balance": _money(cashflow["gl"]["closing_balance"]),
    }
    for fieldname, value in values.items():
        if _has_field("Pharmacy Shift Closing", fieldname):
            shift.set(fieldname, value)

    shift.flags.ignore_permissions = True
    shift.save(ignore_permissions=True)
    shift.add_comment(
        "Comment",
        _("Cashflow review snapshot frozen by {0}. Expected: {1}; counted: {2}; difference: {3}.").format(
            frappe.session.user,
            expected_cash,
            counted_cash,
            difference,
        ),
    )

    return {
        "name": shift.name,
        "operational_status": UNDER_REVIEW_SHIFT,
        "expected_cash": expected_cash,
        "gl_balance": _money(cashflow["gl"]["closing_balance"]),
        "actual_cash": counted_cash,
        "difference": difference,
        "cash_reference": str(cash_reference or "").strip(),
        "snapshot_frozen": True,
        "new_shift": "",
    }


@frappe.whitelist()
def begin_shift_review(
    shift_name,
    counted_cash,
    cash_reference=None,
    review_notes=None,
):
    """Freeze one shift for exceptional review without posting final GL."""
    frappe.only_for("System Manager")
    shift = _get_shift(shift_name, require_active=True)
    result = _freeze_shift_for_review(
        shift=shift,
        counted_cash=counted_cash,
        cash_reference=cash_reference,
        review_notes=review_notes,
    )
    frappe.db.commit()
    return result


@frappe.whitelist()
def cancel_shift_review(shift_name, reason):
    """Discard a review-only snapshot and reopen the same shift safely."""
    frappe.only_for("System Manager")
    shift = _get_shift(shift_name)
    if _shift_operational_state(shift) != UNDER_REVIEW_SHIFT:
        frappe.throw(_("This shift is not under review."))

    reason = str(reason or "").strip()
    if not reason:
        frappe.throw(_("Enter a reason for cancelling the shift review."))

    rollover_shift_name = (
        shift.get("custom_rollover_new_shift")
        if _has_field("Pharmacy Shift Closing", "custom_rollover_new_shift")
        else ""
    )
    if rollover_shift_name:
        frappe.throw(
            _("This review opened a new shift ({0}) and cannot be reopened from this action.").format(
                rollover_shift_name
            )
        )

    active = _current_open_shift(shift.company)
    if active and active.name != shift.name:
        frappe.throw(
            _("Another active shift already exists: {0}.").format(active.name)
        )

    if shift.get("custom_final_posted_at"):
        frappe.throw(_("Final accounting entries were already posted for this shift."))

    live = _full_cashflow_report(shift)
    # The shift window still ends at the frozen cutoff. No cash movement is
    # allowed while under review, so reopening is safe only when GL still
    # matches the frozen snapshot.
    frozen_gl = _money(shift.get("custom_review_gl_balance"))
    if abs(_money(live["gl"]["closing_balance"]) - frozen_gl) > TOLERANCE:
        frappe.throw(_("Cash Drawer GL changed after review freeze. Investigate before reopening."))

    shift.end_time = None
    shift.actual_cash = 0
    shift.difference = 0
    if _has_field("Pharmacy Shift Closing", SHIFT_STATE_FIELD):
        shift.set(SHIFT_STATE_FIELD, ACTIVE_SHIFT)
    if _has_field("Pharmacy Shift Closing", SHIFT_CUTOFF_FIELD):
        shift.set(SHIFT_CUTOFF_FIELD, None)

    clear_values = {
        "custom_review_started_at": None,
        "custom_review_started_by": None,
        "custom_review_expected_cash": 0,
        "custom_review_actual_cash": 0,
        "custom_review_difference": 0,
        "custom_review_notes": "",
        "custom_review_cash_reference": "",
        "custom_review_cashflow_snapshot": "",
        "custom_review_gl_balance": 0,
    }
    for fieldname, value in clear_values.items():
        if _has_field("Pharmacy Shift Closing", fieldname):
            shift.set(fieldname, value)

    shift.flags.ignore_permissions = True
    shift.save(ignore_permissions=True)

    drawer_name = shift.get(CASH_DRAWER_FIELD) if _has_field("Pharmacy Shift Closing", CASH_DRAWER_FIELD) else ""
    if drawer_name and frappe.db.exists("Cash Drawer", drawer_name):
        frappe.db.set_value(
            "Cash Drawer",
            drawer_name,
            {
                "current_active_shift": shift.name,
                "current_responsible_user": shift.cashier or shift.owner,
            },
            update_modified=False,
        )

    shift.add_comment(
        "Comment",
        _("Shift review cancelled and shift reopened by {0}. Reason: {1}").format(
            frappe.session.user, reason
        ),
    )
    frappe.db.commit()
    return {
        "name": shift.name,
        "operational_status": ACTIVE_SHIFT,
        "reopened": True,
    }


@frappe.whitelist()
def cancel_cashflow_document(shift_name, doctype, name, reason):
    """Cancel a trusted shift cashflow row while the shift is active."""
    frappe.only_for("System Manager")
    shift = _get_shift(shift_name, require_active=True)
    reason = str(reason or "").strip()
    if not reason:
        frappe.throw(_("Enter a cancellation reason."))

    doctype = str(doctype or "").strip()
    name = str(name or "").strip()
    supported = {
        "Shift Cash Movement",
        "Payment Entry",
        "Employee Cash Advance",
        "Delivery Handover",
        "Journal Entry",
    }
    if doctype not in supported or not name:
        frappe.throw(_("This cashflow row cannot be cancelled from Shift Management."))

    report = _full_cashflow_report(shift)
    trusted_row = next(
        (
            row
            for row in report.get("details", [])
            if row.get("can_cancel")
            and row.get("cancel_doctype") == doctype
            and row.get("cancel_name") == name
        ),
        None,
    )
    if not trusted_row:
        frappe.throw(_("The document is not an active cancellable cashflow row for this shift."))

    doc = frappe.get_doc(doctype, name)
    if doc.docstatus != 1:
        frappe.throw(_("Only submitted cashflow documents can be cancelled."))

    if doctype == "Payment Entry" and _has_field("Payment Entry", "custom_shift_cash_movement"):
        linked_movement = str(doc.get("custom_shift_cash_movement") or "").strip()
        if linked_movement:
            frappe.throw(
                _("Cancel linked Shift Cash Movement {0} instead.").format(linked_movement)
            )

    doc.add_comment(
        "Comment",
        _("Cancelled from Shift Cashflow Review by {0}. Reason: {1}").format(
            frappe.session.user, reason
        ),
    )
    doc.flags.ignore_permissions = True
    doc.cancel()

    shift.reload()
    after = _full_cashflow_report(shift)
    if abs(_money(after.get("control_difference"))) > TOLERANCE:
        frappe.throw(
            _("Cancellation would leave Expected Cash different from the Cash Drawer GL balance.")
        )

    frappe.db.commit()
    return {
        "cancelled_doctype": doctype,
        "cancelled_name": name,
        "expected_cash": _money(after["expected_cash"]),
        "gl_balance": _money(after["gl"]["closing_balance"]),
        "control_difference": _money(after["control_difference"]),
    }


@frappe.whitelist()
def rollover_shift(
    shift_name,
    new_opening_balance=0,
    transfer_invoices=None,
    transfer_reason=None,
    counted_cash=None,
    review_notes=None,
    cash_reference=None,
    secured_cash=None,
):
    """Freeze old shift, open a new shift, and optionally move unassigned
    delivery orders to the new Delivery Shift. Sales Shift never changes.
    """
    frappe.only_for("System Manager")
    shift = _lock_shift_for_cash_review(shift_name, require_active=True)

    _validate_review_freeze_ready(shift)

    cashflow = _full_cashflow_report(shift)
    expected_cash = _money(cashflow["expected_cash"])
    cutoff = now_datetime()
    shift.reload()
    shift.end_time = cutoff
    shift.actual_cash = 0
    shift.expected_cash = expected_cash
    shift.difference = 0
    shift.total_cash_sales = _money(cashflow["sales"]["cash"])
    shift.total_expenses = _money(cashflow["total_payments"])
    shift.cash_additions = _money(cashflow["non_sales_receipts"])
    if _has_field("Pharmacy Shift Closing", SHIFT_STATE_FIELD):
        shift.set(SHIFT_STATE_FIELD, UNDER_REVIEW_SHIFT)
    if _has_field("Pharmacy Shift Closing", SHIFT_CUTOFF_FIELD):
        shift.set(SHIFT_CUTOFF_FIELD, cutoff)

    review_values = {
        "custom_review_started_at": cutoff,
        "custom_review_started_by": frappe.session.user,
        "custom_review_expected_cash": expected_cash,
        "custom_review_actual_cash": None,
        "custom_review_difference": None,
        "custom_review_notes": "",
        "custom_review_cash_reference": "",
        "custom_review_cashflow_snapshot": json.dumps(cashflow, ensure_ascii=False, default=str),
        "custom_review_gl_balance": _money(cashflow["gl"]["closing_balance"]),
    }
    for fieldname, value in review_values.items():
        if _has_field("Pharmacy Shift Closing", fieldname):
            shift.set(fieldname, value)
    shift.flags.ignore_permissions = True
    shift.save(ignore_permissions=True)

    drawer_name = shift.get(CASH_DRAWER_FIELD) if _has_field("Pharmacy Shift Closing", CASH_DRAWER_FIELD) else None
    new_shift, opening_result = _create_shift_document(
        new_opening_balance,
        shift.company,
        drawer_name,
        shift.get(BRANCH_FIELD),
    )

    if isinstance(transfer_invoices, str):
        transfer_invoices = frappe.parse_json(transfer_invoices) if transfer_invoices else []
    transfer_result = _transfer_delivery_orders(
        shift,
        new_shift,
        transfer_invoices or [],
        transfer_reason,
    )

    rollover_values = {}
    if _has_field("Pharmacy Shift Closing", "custom_rollover_new_shift"):
        rollover_values["custom_rollover_new_shift"] = new_shift.name
    if _has_field("Pharmacy Shift Closing", "custom_rollover_new_opening_balance"):
        rollover_values["custom_rollover_new_opening_balance"] = _money(new_opening_balance)
    if _has_field("Pharmacy Shift Closing", "custom_rollover_net_safe_cash"):
        rollover_values["custom_rollover_net_safe_cash"] = 0
    if rollover_values:
        frappe.db.set_value("Pharmacy Shift Closing", shift.name, rollover_values, update_modified=False)

    frappe.db.commit()
    return {
        "under_review_shift": shift.name,
        "new_shift": new_shift.name,
        "cash_drawer": new_shift.get(CASH_DRAWER_FIELD) or "",
        "expected_cash_snapshot": expected_cash,
        "final_cash_count_pending": True,
        "new_opening_balance": _money(new_opening_balance),
        "closing_cash_movements": [],
        "new_opening_cash_movement": opening_result["name"] if opening_result else None,
        "delivery_transfers": transfer_result,
    }


def _fill_batch(doc, rows):
    doc.set("items", [])
    for row in rows:
        doc.append(
            "items",
            {
                "payment_row_name": row.payment_row_name,
                "sales_invoice": row.sales_invoice,
                "customer": row.customer,
                "customer_name": row.customer_name,
                "transaction_time": row.transaction_time,
                "transaction_type": row.transaction_type,
                "reference_no": row.reference_no,
                "amount": row.amount,
                "pos_terminal": row.card_pos_terminal,
            },
        )
    doc.transaction_count = len(rows)
    doc.system_total = _money(sum(_money(row.amount) for row in rows))
    doc.difference = _money(_money(doc.machine_total) - doc.system_total)
    doc.outstanding_amount = _money(doc.system_total - _money(doc.settled_amount))


@frappe.whitelist()
def create_card_batch(shift_name, pos_terminal, machine_total, batch_number=None, close_time=None):
    frappe.only_for("System Manager")
    shift = _get_shift(shift_name)
    terminal = frappe.get_doc("Card POS Terminal", pos_terminal)
    if not terminal.enabled or terminal.company != shift.company:
        frappe.throw(_("Invalid or disabled terminal."))
    rows = _unbatched_card_rows(shift, terminal.name)
    if not rows:
        frappe.throw(_("There are no unbatched card transactions for this terminal."))
    doc = frappe.new_doc("Card Settlement Batch")
    doc.company = shift.company
    doc.shift_reference = shift.name
    doc.pos_terminal = terminal.name
    doc.bank_label = terminal.bank_label
    doc.batch_number = batch_number or ""
    doc.from_time = rows[0].transaction_time
    doc.to_time = rows[-1].transaction_time
    doc.close_time = close_time or now_datetime()
    doc.machine_total = _money(machine_total)
    doc.clearing_account = terminal.clearing_account
    doc.destination_bank_account = terminal.destination_bank_account
    doc.fee_account = terminal.fee_account
    doc.status = "Draft"
    _fill_batch(doc, rows)
    doc.flags.ignore_permissions = True
    doc.insert(ignore_permissions=True)

    submitted = 0
    if abs(_money(doc.difference)) <= TOLERANCE:
        doc.flags.ignore_permissions = True
        doc.submit()
        submitted = 1

    frappe.db.commit()

    return {
        "name": doc.name,
        "system_total": doc.system_total,
        "machine_total": doc.machine_total,
        "difference": doc.difference,
        "transaction_count": doc.transaction_count,
        "submitted": submitted,
        "docstatus": doc.docstatus,
        "status": doc.status,
    }


@frappe.whitelist()
def refresh_card_batch(batch_name):
    frappe.only_for("System Manager")
    doc = frappe.get_doc("Card Settlement Batch", batch_name)
    if doc.docstatus != 0:
        frappe.throw(_("Only a Draft batch can be refreshed."))
    shift = _get_shift(doc.shift_reference)
    all_rows = _payment_rows(shift, "Credit Card", doc.pos_terminal)
    current = {row.payment_row_name for row in doc.items}
    available = {row.payment_row_name: row for row in _unbatched_card_rows(shift, doc.pos_terminal)}
    all_by_name = {row.payment_row_name: row for row in all_rows}
    names = list(current)
    names.extend(name for name in available if name not in current)
    _fill_batch(doc, [all_by_name[name] for name in names if name in all_by_name])
    doc.flags.ignore_permissions = True
    doc.save(ignore_permissions=True)
    frappe.db.commit()
    return {"name": doc.name, "system_total": doc.system_total, "difference": doc.difference, "transaction_count": doc.transaction_count}


@frappe.whitelist()
def create_payment_reconciliation(shift_name, mode_of_payment, reviewed_amount, fee_amount=0):
    frappe.only_for("System Manager")
    if mode_of_payment not in ("Insta Pay", "Wallet"):
        frappe.throw(_("This action is only for Insta Pay and Wallet."))
    shift = _get_shift(shift_name)
    existing = frappe.db.get_value(
        "Shift Payment Reconciliation",
        {"shift_reference": shift.name, "mode_of_payment": mode_of_payment, "docstatus": ["!=", 2]},
        "name",
    )
    if existing:
        frappe.throw(_("A reconciliation already exists: {0}").format(existing))
    setup_name = frappe.db.get_value(
        "Payment Method Clearing Setup",
        {"company": shift.company, "mode_of_payment": mode_of_payment, "enabled": 1},
        "name",
    )
    if not setup_name:
        frappe.throw(_("No enabled clearing setup was found."))
    setup = frappe.get_doc("Payment Method Clearing Setup", setup_name)
    rows = _payment_rows(shift, mode_of_payment)
    expected = _money(sum(_money(row.amount) for row in rows))
    doc = frappe.new_doc("Shift Payment Reconciliation")
    doc.shift_reference = shift.name
    doc.company = shift.company
    doc.mode_of_payment = mode_of_payment
    doc.setup_reference = setup.name
    doc.from_time = shift.start_time or shift.creation
    doc.to_time = now_datetime()
    doc.clearing_account = setup.clearing_account
    doc.destination_account = setup.destination_account
    doc.settlement_policy = setup.settlement_policy
    doc.fee_account = setup.fee_account
    doc.expected_amount = expected
    doc.reviewed_amount = _money(reviewed_amount)
    doc.fee_amount = _money(fee_amount)
    doc.difference = _money(doc.reviewed_amount - expected)
    doc.net_transfer_amount = _money(doc.reviewed_amount - doc.fee_amount)
    for row in rows:
        doc.append(
            "transactions",
            {
                "sales_invoice": row.sales_invoice,
                "customer": row.customer,
                "order_type": row.order_type,
                "transaction_date": row.transaction_time,
                "reference_number": row.reference_no,
                "amount": row.amount,
                "verified": 1,
            },
        )
    doc.flags.ignore_permissions = True
    doc.insert(ignore_permissions=True)
    doc.flags.ignore_permissions = True
    doc.submit()

    frappe.db.commit()

    return {
        "name": doc.name,
        "expected_amount": doc.expected_amount,
        "reviewed_amount": doc.reviewed_amount,
        "journal_entry": "",
        "posting_status": "Pending Final Shift Approval",
    }


@frappe.whitelist()
def get_awaiting_card_batches(clearing_account=None, destination_bank_account=None):
    frappe.only_for("System Manager")
    filters = {
        "docstatus": 1,
        "status": ["in", ["Awaiting Bank Settlement", "Partially Settled"]],
        "outstanding_amount": [">", 0],
    }
    if clearing_account:
        filters["clearing_account"] = clearing_account
    if destination_bank_account:
        filters["destination_bank_account"] = destination_bank_account
    return frappe.get_all(
        "Card Settlement Batch",
        filters=filters,
        fields=["name", "pos_terminal", "batch_number", "close_time", "system_total", "settled_amount", "outstanding_amount", "clearing_account", "destination_bank_account", "fee_account"],
        order_by="close_time asc",
        limit_page_length=5000,
    )


def _ensure_delivery_handover_journal(handover, shift):
    linked = handover.get("journal_entry") or ""
    if _submitted_journal_exists(linked):
        return linked

    amount = _money(handover.amount)
    if amount <= TOLERANCE:
        return ""

    journal = frappe.new_doc("Journal Entry")
    journal.voucher_type = "Journal Entry"
    journal.company = shift.company
    journal.posting_date = frappe.utils.getdate(
        shift.get(SHIFT_CUTOFF_FIELD)
        or shift.end_time
        or nowdate()
    )
    if journal.meta.has_field("custom_pharmacy_shift"):
        journal.custom_pharmacy_shift = shift.name
    journal.flags.allow_under_review_shift_posting = True
    journal.user_remark = (
        "Driver cash handover / "
        + handover.name
        + " / shift "
        + shift.name
    )
    journal.append(
        "accounts",
        {
            "account": shift.get("cash_account") or CASH_ACCOUNT,
            "debit_in_account_currency": amount,
            "credit_in_account_currency": 0,
        },
    )
    journal.append(
        "accounts",
        {
            "account": DELIVERY_TRANSIT_ACCOUNT,
            "debit_in_account_currency": 0,
            "credit_in_account_currency": amount,
        },
    )
    journal.flags.ignore_permissions = True
    journal.insert(ignore_permissions=True)
    journal.flags.allow_under_review_shift_posting = True
    journal.flags.ignore_permissions = True
    journal.submit()

    if _has_field("Delivery Handover", "journal_entry"):
        frappe.db.set_value(
            "Delivery Handover",
            handover.name,
            "journal_entry",
            journal.name,
            update_modified=False,
        )

    return journal.name


def _ensure_driver_shortage_journal(shortage, shift):
    linked = shortage.get("journal_entry") or ""
    if _submitted_journal_exists(linked):
        return linked

    amount = _money(shortage.shortage_amount)
    if amount <= TOLERANCE:
        return ""

    journal = frappe.new_doc("Journal Entry")
    journal.voucher_type = "Journal Entry"
    journal.company = shift.company
    journal.posting_date = frappe.utils.getdate(
        shift.get(SHIFT_CUTOFF_FIELD)
        or shift.end_time
        or nowdate()
    )
    journal.user_remark = (
        "Driver shortage / "
        + shortage.name
        + " / shift "
        + shift.name
    )

    debit_row = {
        "account": shortage.employee_shortage_account
        or EMPLOYEE_SHORTAGE_ACCOUNT,
        "debit_in_account_currency": amount,
        "credit_in_account_currency": 0,
    }
    if shortage.employee:
        debit_row["party_type"] = "Employee"
        debit_row["party"] = shortage.employee

    journal.append("accounts", debit_row)
    journal.append(
        "accounts",
        {
            "account": shortage.delivery_transit_account
            or DELIVERY_TRANSIT_ACCOUNT,
            "debit_in_account_currency": 0,
            "credit_in_account_currency": amount,
        },
    )
    journal.flags.ignore_permissions = True
    journal.insert(ignore_permissions=True)
    journal.flags.ignore_permissions = True
    journal.submit()

    frappe.db.set_value(
        "Driver Shortage",
        shortage.name,
        {
            "journal_entry": journal.name,
            "status": shortage.status or "Open",
        },
        update_modified=False,
    )

    return journal.name


def _post_delivery_review_entries(shift):
    results = {"handovers": [], "shortages": []}

    handovers = frappe.get_all(
        "Delivery Handover",
        filters={
            "shift_reference": shift.name,
            "handover_method": "Cash",
            "docstatus": 1,
        },
        fields=["name"],
        order_by="creation asc",
        limit_page_length=5000,
    )

    for row in handovers:
        handover = frappe.get_doc("Delivery Handover", row.name)
        journal = _ensure_delivery_handover_journal(handover, shift)
        results["handovers"].append(
            {"name": handover.name, "journal_entry": journal}
        )

    shortages = frappe.get_all(
        "Driver Shortage",
        filters={
            "shift_reference": shift.name,
            "docstatus": ["!=", 2],
        },
        fields=["name", "docstatus"],
        order_by="creation asc",
        limit_page_length=5000,
    )

    for row in shortages:
        shortage = frappe.get_doc("Driver Shortage", row.name)
        if shortage.docstatus == 0:
            shortage.flags.ignore_permissions = True
            shortage.submit()
            shortage.reload()
        journal = _ensure_driver_shortage_journal(shortage, shift)
        results["shortages"].append(
            {"name": shortage.name, "journal_entry": journal}
        )

    return results


def _post_electronic_review_entries(shift):
    results = []
    rows = frappe.get_all(
        "Shift Payment Reconciliation",
        filters={
            "shift_reference": shift.name,
            "docstatus": 1,
        },
        fields=["name"],
        order_by="creation asc",
        limit_page_length=1000,
    )

    for row in rows:
        doc = frappe.get_doc("Shift Payment Reconciliation", row.name)
        journal = _ensure_reconciliation_journal(doc)
        results.append(
            {
                "name": doc.name,
                "mode_of_payment": doc.mode_of_payment,
                "journal_entry": journal,
            }
        )

    return results


def _create_cash_difference_journal(
    shift,
    difference,
    resolution=None,
    responsible_employee=None,
    reason=None,
):
    difference = _money(difference)
    reason = str(reason or "").strip()

    if abs(difference) <= TOLERANCE:
        return {
            "journal_entry": "",
            "account": "",
            "resolution": "No Difference",
        }

    existing = shift.get("custom_cash_difference_journal") or ""
    if _submitted_journal_exists(existing):
        return {
            "journal_entry": existing,
            "account": shift.get("custom_cash_difference_account") or "",
            "resolution": shift.get("custom_cash_difference_resolution") or "",
        }

    cash_account = shift.get("cash_account") or CASH_ACCOUNT
    journal = frappe.new_doc("Journal Entry")
    journal.voucher_type = "Journal Entry"
    journal.company = shift.company
    journal.posting_date = frappe.utils.getdate(
        shift.get(SHIFT_CUTOFF_FIELD)
        or shift.end_time
        or nowdate()
    )

    if difference < -TOLERANCE:
        if resolution not in ("Employee Liability", "Company Expense"):
            frappe.throw(
                _("Select how the cash shortage will be resolved.")
            )
        if not reason:
            frappe.throw(_("Enter the reason for the cash shortage."))

        shortage_amount = abs(difference)
        if resolution == "Employee Liability":
            if not responsible_employee:
                frappe.throw(
                    _("Select the employee responsible for the shortage.")
                )
            difference_account = EMPLOYEE_SHORTAGE_ACCOUNT
            debit_row = {
                "account": difference_account,
                "debit_in_account_currency": shortage_amount,
                "credit_in_account_currency": 0,
                "party_type": "Employee",
                "party": responsible_employee,
            }
        else:
            difference_account = CASH_SHORTAGE_EXPENSE_ACCOUNT
            debit_row = {
                "account": difference_account,
                "debit_in_account_currency": shortage_amount,
                "credit_in_account_currency": 0,
            }

        journal.user_remark = (
            "Shift cash shortage / " + shift.name + " / " + reason
        )
        journal.append("accounts", debit_row)
        journal.append(
            "accounts",
            {
                "account": cash_account,
                "debit_in_account_currency": 0,
                "credit_in_account_currency": shortage_amount,
            },
        )

    else:
        resolution = "Overage Income"
        if not reason:
            frappe.throw(_("Enter the reason or note for the cash overage."))
        difference_account = CASH_OVERAGE_INCOME_ACCOUNT
        journal.user_remark = (
            "Shift cash overage / " + shift.name + " / " + reason
        )
        journal.append(
            "accounts",
            {
                "account": cash_account,
                "debit_in_account_currency": difference,
                "credit_in_account_currency": 0,
            },
        )
        journal.append(
            "accounts",
            {
                "account": difference_account,
                "debit_in_account_currency": 0,
                "credit_in_account_currency": difference,
            },
        )

    if journal.meta.has_field("custom_pharmacy_shift"):
        journal.custom_pharmacy_shift = shift.name
    journal.flags.allow_under_review_shift_posting = True
    journal.flags.ignore_permissions = True
    journal.insert(ignore_permissions=True)
    journal.flags.allow_under_review_shift_posting = True
    journal.flags.ignore_permissions = True
    journal.submit()

    return {
        "journal_entry": journal.name,
        "account": difference_account,
        "resolution": resolution,
    }


def _close_shift_core(
    shift_name,
    actual_cash=None,
    difference_resolution=None,
    responsible_employee=None,
    difference_reason=None,
    ignored_delivery_invoices=None,
    commit=True,
):

    shift = _lock_shift_for_cash_review(shift_name)
    shift_state = _shift_operational_state(shift)
    if shift_state != UNDER_REVIEW_SHIFT:
        frappe.throw(_("Start Review & Freeze before final shift close."))
    terminals = _terminal_summary(shift)

    blockers = _blockers(
        shift,
        terminals,
        include_electronic=True,
        ignored_delivery_invoices=ignored_delivery_invoices,
    )
    if blockers:
        frappe.throw(
            "<br>".join(row["message"] for row in blockers)
        )

    cashflow = _full_cashflow_report(shift)
    snapshot = None
    if _has_field("Pharmacy Shift Closing", "custom_review_cashflow_snapshot"):
        raw_snapshot = shift.get("custom_review_cashflow_snapshot") or ""
        if raw_snapshot:
            try:
                snapshot = json.loads(raw_snapshot)
            except Exception:
                frappe.throw(_("The frozen cashflow snapshot is invalid. Cancel review and freeze the shift again."))
    if shift_state == UNDER_REVIEW_SHIFT:
        if not snapshot:
            frappe.throw(_("A frozen cashflow snapshot is required before final close."))
        expected_cash = _money(snapshot.get("expected_cash"))
        cashflow_for_close = snapshot
        frozen_gl = _money(snapshot.get("gl", {}).get("closing_balance"))
        live_gl = _money(cashflow.get("gl", {}).get("closing_balance"))
        if abs(live_gl - frozen_gl) > TOLERANCE:
            frappe.throw(
                _("Cash Drawer GL changed after the review snapshot. Cancel review and investigate.")
            )
        if abs(_money(cashflow.get("control_difference"))) > TOLERANCE:
            frappe.throw(_("Live Expected Cash no longer matches the Cash Drawer GL balance."))
    else:
        expected_cash = _money(cashflow["expected_cash"])
        cashflow_for_close = cashflow

    if actual_cash in (None, ""):
        frappe.throw(
            _("Enter the final counted cash before approving the shift.")
        )

    counted_cash = _money(actual_cash)
    frozen_reference = str(shift.get("custom_review_cash_reference") or "").strip()
    if frozen_reference:
        frozen_count = _money(shift.get("custom_review_actual_cash"))
        if abs(counted_cash - frozen_count) > TOLERANCE:
            frappe.throw(
                _("The counted cash was frozen at {0}. Cancel review before changing it.").format(
                    frozen_count
                )
            )
    difference = _money(counted_cash - expected_cash)

    if counted_cash < -TOLERANCE:
        frappe.throw(_("Actual cash cannot be negative."))

    # Review confirmations are stored first; their accounting entries are
    # posted only in this final approval transaction.
    electronic_entries = _post_electronic_review_entries(shift)
    delivery_entries = _post_delivery_review_entries(shift)
    difference_entry = _create_cash_difference_journal(
        shift=shift,
        difference=difference,
        resolution=difference_resolution,
        responsible_employee=responsible_employee,
        reason=difference_reason,
    )

    closing_movements = (
        _create_closing_cash_movements(shift, counted_cash)
        if counted_cash > TOLERANCE
        else []
    )

    cash_sales_total = _money(cashflow_for_close.get("sales", {}).get("cash"))

    shift.reload()
    shift.actual_cash = counted_cash
    shift.expected_cash = expected_cash
    shift.difference = difference
    shift.total_cash_sales = cash_sales_total
    shift.total_expenses = _money(cashflow_for_close.get("total_payments"))
    shift.cash_additions = _money(cashflow_for_close.get("non_sales_receipts"))
    shift.status = "Closed"

    if shift_state == UNDER_REVIEW_SHIFT:
        shift.end_time = (
            shift.get(SHIFT_CUTOFF_FIELD)
            or shift.end_time
            or now_datetime()
        )
    else:
        shift.end_time = now_datetime()

    if _has_field("Pharmacy Shift Closing", SHIFT_STATE_FIELD):
        shift.set(SHIFT_STATE_FIELD, CLOSED_SHIFT)

    final_values = {
        "custom_review_actual_cash": counted_cash,
        "custom_review_difference": difference,
        "custom_review_notes": difference_reason or "",
        "custom_cash_difference_resolution": difference_entry["resolution"],
        "custom_cash_difference_employee": responsible_employee or "",
        "custom_cash_difference_account": difference_entry["account"],
        "custom_cash_difference_journal": difference_entry["journal_entry"],
        "custom_final_posted_at": now_datetime(),
        "custom_final_posted_by": frappe.session.user,
    }
    for fieldname, value in final_values.items():
        if _has_field("Pharmacy Shift Closing", fieldname):
            shift.set(fieldname, value)

    if _has_field("Pharmacy Shift Closing", "closed_by"):
        shift.closed_by = frappe.session.user
    if _has_field("Pharmacy Shift Closing", "closed_at"):
        shift.closed_at = now_datetime()

    shift.flags.ignore_permissions = True
    shift.save(ignore_permissions=True)
    shift.flags.ignore_permissions = True
    shift.submit()

    drawer_name = (
        shift.get(CASH_DRAWER_FIELD)
        if _has_field("Pharmacy Shift Closing", CASH_DRAWER_FIELD)
        else ""
    )
    if drawer_name and frappe.db.exists("Cash Drawer", drawer_name):
        current_active_shift = frappe.db.get_value(
            "Cash Drawer", drawer_name, "current_active_shift"
        )
        if current_active_shift == shift.name:
            frappe.db.set_value(
                "Cash Drawer",
                drawer_name,
                {
                    "current_active_shift": "",
                    "current_responsible_user": "",
                },
                update_modified=False,
            )

    if commit:
        frappe.db.commit()

    return {
        "name": shift.name,
        "expected_cash": expected_cash,
        "actual_cash": counted_cash,
        "difference": difference,
        "difference_entry": difference_entry,
        "closing_cash_movements": closing_movements,
        "electronic_entries": electronic_entries,
        "delivery_entries": delivery_entries,
        "auto_finalized_delivery_settlements": [],
    }




@frappe.whitelist()
def close_shift(
    shift_name,
    actual_cash=None,
    difference_resolution=None,
    responsible_employee=None,
    difference_reason=None,
):
    """Finalize a shift that is already frozen and under review."""
    frappe.only_for("System Manager")
    return _close_shift_core(
        shift_name=shift_name,
        actual_cash=actual_cash,
        difference_resolution=difference_resolution,
        responsible_employee=responsible_employee,
        difference_reason=difference_reason,
        commit=True,
    )


@frappe.whitelist()
def direct_close_shift(
    shift_name,
    actual_cash,
    cash_reference=None,
    difference_resolution=None,
    responsible_employee=None,
    difference_reason=None,
):
    """Freeze, validate, post, and close one active shift in one request."""
    frappe.only_for("System Manager")
    shift = _get_shift(shift_name, require_active=True)
    _freeze_shift_for_review(
        shift=shift,
        counted_cash=actual_cash,
        cash_reference=cash_reference,
        review_notes=difference_reason,
    )
    result = _close_shift_core(
        shift_name=shift_name,
        actual_cash=actual_cash,
        difference_resolution=difference_resolution,
        responsible_employee=responsible_employee,
        difference_reason=difference_reason,
        commit=True,
    )
    result["direct_close"] = True
    return result


@frappe.whitelist()
def close_and_open_shift(
    shift_name,
    actual_cash,
    new_opening_balance=0,
    cash_reference=None,
    difference_resolution=None,
    responsible_employee=None,
    difference_reason=None,
    transfer_invoices=None,
    transfer_reason=None,
):
    """Close the current shift and open its successor atomically."""
    frappe.only_for("System Manager")
    shift = _get_shift(shift_name, require_active=True, for_update=True)
    new_opening_balance = _money(new_opening_balance)
    if new_opening_balance < -TOLERANCE:
        frappe.throw(_("New shift opening balance cannot be negative."))

    if isinstance(transfer_invoices, str):
        transfer_invoices = (
            frappe.parse_json(transfer_invoices)
            if transfer_invoices
            else []
        )
    transfer_invoices = list(dict.fromkeys(transfer_invoices or []))
    expanded_transfer_invoices = _expand_add_on_invoices(transfer_invoices)
    allowed = {row.name for row in _transferable_delivery_orders(shift)}
    invalid = [name for name in expanded_transfer_invoices if name not in allowed]
    if invalid:
        frappe.throw(
            _("These delivery orders are no longer transferable: {0}").format(
                ", ".join(invalid)
            )
        )

    _freeze_shift_for_review(
        shift=shift,
        counted_cash=actual_cash,
        cash_reference=cash_reference,
        review_notes=difference_reason,
    )

    close_result = _close_shift_core(
        shift_name=shift_name,
        actual_cash=actual_cash,
        difference_resolution=difference_resolution,
        responsible_employee=responsible_employee,
        difference_reason=difference_reason,
        ignored_delivery_invoices=expanded_transfer_invoices,
        commit=False,
    )

    drawer_name = (
        shift.get(CASH_DRAWER_FIELD)
        if _has_field("Pharmacy Shift Closing", CASH_DRAWER_FIELD)
        else None
    )
    new_shift, opening_result = _create_shift_document(
        opening_balance=new_opening_balance,
        company=shift.company,
        cash_drawer=drawer_name,
        branch=shift.get(BRANCH_FIELD),
    )
    transfer_result = _transfer_delivery_orders(
        shift,
        new_shift,
        transfer_invoices,
        transfer_reason,
    )
    if transfer_result.get("skipped"):
        frappe.throw(
            _("One or more delivery orders changed during processing. No shift was closed or opened.")
        )

    rollover_values = {}
    if _has_field("Pharmacy Shift Closing", "custom_rollover_new_shift"):
        rollover_values["custom_rollover_new_shift"] = new_shift.name
    if _has_field("Pharmacy Shift Closing", "custom_rollover_new_opening_balance"):
        rollover_values["custom_rollover_new_opening_balance"] = new_opening_balance
    if _has_field("Pharmacy Shift Closing", "custom_rollover_net_safe_cash"):
        rollover_values["custom_rollover_net_safe_cash"] = _money(
            _money(actual_cash) - new_opening_balance
        )
    if rollover_values:
        frappe.db.set_value(
            "Pharmacy Shift Closing",
            shift.name,
            rollover_values,
            update_modified=False,
        )

    frappe.db.commit()
    return {
        "closed_shift": close_result.get("name"),
        "new_shift": new_shift.name,
        "cash_drawer": new_shift.get(CASH_DRAWER_FIELD) or "",
        "closed_expected_cash": close_result.get("expected_cash"),
        "closed_actual_cash": close_result.get("actual_cash"),
        "closed_difference": close_result.get("difference"),
        "closing_cash_movements": close_result.get("closing_cash_movements") or [],
        "new_opening_balance": new_opening_balance,
        "new_opening_cash_movement": (
            opening_result.get("name") if opening_result else None
        ),
        "new_opening_journal_entry": (
            opening_result.get("journal_entry") if opening_result else None
        ),
        "delivery_transfers": transfer_result,
        "net_to_main_safe": _money(_money(actual_cash) - new_opening_balance),
    }


@frappe.whitelist()
def repair_shift_financial_flow(shift_name):
    """
    Backfill opening float, electronic reconciliations, and split closing
    cash movements for an existing test shift.

    Existing submitted movements are reused.
    """
    frappe.only_for("System Manager")

    shift = frappe.get_doc(
        "Pharmacy Shift Closing",
        shift_name,
    )
    results = {
        "shift": shift.name,
        "opening": None,
        "electronic_reconciliations": [],
        "closing_cash_movements": [],
    }

    opening_balance = _money(
        shift.opening_balance
    )
    opening_name = _opening_movement_name(
        shift
    )

    if opening_balance > 0 and not opening_name:
        opening = _create_shift_cash_movement(
            shift=shift,
            movement_type="Opening Float",
            direction="In",
            amount=opening_balance,
            description=(
                "Opening float repair for shift "
                + shift.name
            ),
            source_account="Main Safe - C",
            target_account=(
                shift.get("cash_account")
                or CASH_ACCOUNT
            ),
            movement_date=(
                shift.start_time
                or shift.creation
            ),
        )
        opening_name = opening["name"]
        results["opening"] = opening

    elif opening_name:
        results["opening"] = {
            "name": opening_name,
            "journal_entry": frappe.db.get_value(
                "Shift Cash Movement",
                opening_name,
                "journal_entry",
            ),
        }

    if (
        opening_name
        and _has_field(
            "Pharmacy Shift Closing",
            "opening_cash_movement",
        )
    ):
        frappe.db.set_value(
            "Pharmacy Shift Closing",
            shift.name,
            "opening_cash_movement",
            opening_name,
            update_modified=False,
        )

    results[
        "electronic_reconciliations"
    ] = _auto_reconcile_shift_modes(shift)

    is_closed = (
        shift.docstatus == 1
        or shift.status == "Closed"
        or bool(shift.end_time)
    )
    actual_cash = _money(
        shift.actual_cash
    )

    if is_closed and actual_cash > TOLERANCE:
        results[
            "closing_cash_movements"
        ] = _create_closing_cash_movements(
            shift,
            actual_cash,
        )

    frappe.db.commit()
    frappe.clear_cache()

    return results

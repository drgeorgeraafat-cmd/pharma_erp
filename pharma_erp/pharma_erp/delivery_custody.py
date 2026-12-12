"""Custody membership and permission checks shared by the delivery workflows."""

from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from pharma_erp.pharma_erp.driver_delivery_entitlement import guard_invoice_zone

SETTLEMENT_FIELD = "custom_delivery_settlement"
PARENT_INVOICE_FIELD = "custom_parent_delivery_invoice"
HISTORY_ROLES = {"System Manager", "Sales Manager", "Accounts Manager", "Accounts User",
                 "Pharmacy Financial Reporting"}
OUTSIDE = {"Out With Driver", "Returning to Pharmacy"}


@contextmanager
def custody_write():
    previous = getattr(frappe.flags, "delivery_custody_write", False)
    frappe.flags.delivery_custody_write = True
    try:
        yield
    finally:
        frappe.flags.delivery_custody_write = previous


def effective_shift(invoice):
    return invoice.get("custom_delivery_shift") or invoice.get("custom_pharmacy_shift")


def lock_shift(shift_name, *, allow_review=False):
    if not shift_name:
        frappe.throw(_("A delivery custody cycle requires an attributed shift."))
    shift = frappe.db.get_value(
        "Pharmacy Shift Closing", shift_name,
        ["name", "company", "branch", "docstatus", "status", "end_time"],
        as_dict=True, for_update=True,
    )
    if (not shift or not shift.branch or shift.docstatus != 0 or shift.status == "Closed"
            or (not allow_review and (shift.end_time or shift.status != "Open"))):
        frappe.throw(_("The delivery shift must be open and attributed to a branch."))
    return shift


def invoice_cycle(invoice, *, for_update=False):
    name = invoice.get(SETTLEMENT_FIELD)
    if not name:
        return None
    return frappe.db.get_value(
        "Delivery Settlement", name,
        ["name", "docstatus", "settlement_status", "delivery_boy", "shift_reference", "branch"],
        as_dict=True, for_update=for_update,
    )


def matches_cycle(invoice, cycle):
    return (
        cycle
        and invoice.get("custom_delivery_boy") == cycle.delivery_boy
        and effective_shift(invoice) == cycle.shift_reference
        and invoice.get("custom_pharmacy_branch") == cycle.branch
    )


def is_open_cycle(cycle):
    return bool(cycle and cycle.docstatus == 0
                and cycle.settlement_status in {"Open", "Partial Handover"})


def open_cycle(shift, employee, *, create=False):
    """The caller holds the operational shift row lock for writes."""
    names = frappe.db.get_values(
        "Delivery Settlement",
        filters={"shift_reference": shift.name, "branch": shift.branch, "delivery_boy": employee,
                 "docstatus": 0, "settlement_status": ["!=", "Cancelled"]},
        fieldname="name", pluck=True, limit=2, for_update=True,
    )
    if len(names) > 1:
        frappe.throw(_("Multiple open delivery custody cycles require management review."))
    if names:
        cycle = frappe.get_doc("Delivery Settlement", names[0], for_update=True)
        if not is_open_cycle(cycle):
            frappe.throw(_("Review the existing draft before opening another delivery custody cycle."))
        return cycle
    if create:
        values = dict(doctype="Delivery Settlement", delivery_boy=employee,
                      shift_reference=shift.name, branch=shift.branch, settlement_status="Open",
                      date=now_datetime())
        if frappe.get_meta("Delivery Settlement").has_field("custom_collection_shift"):
            values["custom_collection_shift"] = shift.name
        with custody_write():
            return frappe.get_doc(values).insert(ignore_permissions=True)
    return None


def require_eligible_driver(employee, company):
    user_id = frappe.db.get_value(
        "Employee", {"name": employee, "company": company, "status": "Active"}, "user_id",
    )
    if (not user_id
            or not frappe.db.exists("User", {"name": user_id, "enabled": 1, "user_type": "System User"})
            or "Delivery" not in frappe.get_roles(user_id)):
        frappe.throw(_("Select an active employee with an enabled Delivery login for this company."))


def has_membership(invoice_name, cycle_name, *, for_update=False):
    parents = frappe.db.get_values(
        "Delivery Settlement Item",
        {"invoice_number": invoice_name, "parenttype": "Delivery Settlement", "parentfield": "invoices"},
        "parent", pluck=True, limit=2, for_update=for_update,
    )
    return parents == [cycle_name]


def assert_cycle_membership(cycle, *, for_update=False, verify_rows=False):
    names = [row.invoice_number for row in cycle.invoices]
    linked = cycle_invoices(cycle.name, for_update=for_update) if cycle.name else []
    if (None in names or "" in names or len(names) != len(set(names))
            or set(names) != {row.name for row in linked}):
        frappe.throw(_("Delivery custody invoice links and membership rows are inconsistent."))
    if verify_rows and any(not has_membership(name, cycle.name, for_update=for_update) for name in names):
        frappe.throw(_("An order has stale or duplicate custody membership."))
    return linked


def _set_membership(invoice, cycle_name):
    # Membership is updated inside the shift-locked transaction owning the child-table edit.
    frappe.db.set_value("Sales Invoice", invoice.name, SETTLEMENT_FIELD, cycle_name, update_modified=False)
    invoice.set(SETTLEMENT_FIELD, cycle_name)


def guard_invoice_membership(doc, method=None):
    before = doc.get_doc_before_save()
    previous_link = before.get(SETTLEMENT_FIELD) if before else None
    if (doc.get(SETTLEMENT_FIELD) or None) != (previous_link or None):
        if not before and doc.get("is_return"):
            # Credit note builders may copy invoice attributes. The credit note itself has no custody.
            doc.set(SETTLEMENT_FIELD, None)
        else:
            frappe.throw(_("Change the custody link through the delivery workflow."), frappe.PermissionError)
    if not before:
        return
    guard_invoice_zone(doc, before)
    scope_changed = (
        doc.get("custom_delivery_boy") != before.get("custom_delivery_boy")
        or effective_shift(doc) != effective_shift(before)
    )
    if (before.docstatus == 1 and scope_changed
            and (previous_link or before.get("custom_order_type") == "Home Delivery"
                 or doc.get("custom_order_type") == "Home Delivery")):
        require_custody_write()
    if not previous_link:
        return
    if any(doc.get(field) != before.get(field) for field in (
        "company", "custom_pharmacy_branch", "custom_order_type", "is_return", PARENT_INVOICE_FIELD,
    )):
        frappe.throw(_("The delivery custody invoice identity cannot be changed."))
    if scope_changed:
        cycle = invoice_cycle(before)
        if not is_open_cycle(cycle) or not has_membership(doc.name, previous_link):
            frappe.throw(_("An inconsistent or closed custody membership cannot be reassigned."))


def require_custody_write(doc=None, method=None):
    if not getattr(frappe.flags, "delivery_custody_write", False):
        frappe.throw(_("Manage delivery custody through the delivery workflow."), frappe.PermissionError)


def assign_invoice(invoice):
    """Enroll an explicitly assigned, ready order or an add-on of an open order."""
    employee = invoice.get("custom_delivery_boy")
    if (invoice.docstatus != 1 or invoice.get("is_return")
            or invoice.get("custom_order_type") != "Home Delivery" or not employee):
        return
    shift = lock_shift(effective_shift(invoice))
    if invoice.company != shift.company or invoice.get("custom_pharmacy_branch") != shift.branch:
        frappe.throw(_("The delivery order and shift must belong to the same company and branch."))

    require_eligible_driver(employee, shift.company)
    previous = invoice_cycle(invoice, for_update=True)
    if previous and not is_open_cycle(previous):
        frappe.throw(_("A closed delivery custody cycle cannot be changed."))
    previous_name = invoice.get(SETTLEMENT_FIELD)
    if previous_name and (not previous or not has_membership(invoice.name, previous_name, for_update=True)):
        frappe.throw(_("The existing delivery custody membership requires review."))
    if matches_cycle(invoice, previous):
        return
    if invoice.get("custom_delivery_status") not in {"Draft", "Ready for Delivery", ""}:
        frappe.throw(_("Only an order awaiting departure may enter a different custody cycle."))
    if previous:
        if invoice.get("custom_delivery_trip"):
            from pharma_erp.pharma_erp.delivery_trip import get_active_trip_for_invoice
            if get_active_trip_for_invoice(invoice):
                frappe.throw(_("Remove the order from its active trip before reassignment."))
        detach_invoice(invoice, previous)

    parent_name = invoice.get(PARENT_INVOICE_FIELD)
    if parent_name:
        parent = frappe.get_doc("Sales Invoice", parent_name)
        require_driver_invoice(parent, employee)
        if effective_shift(parent) != shift.name or parent.company != invoice.company:
            frappe.throw(_("A delivery add-on must follow the original order's custody."))
    cycle = open_cycle(shift, employee, create=True)
    if parent_name and parent.get(SETTLEMENT_FIELD) != cycle.name:
        frappe.throw(_("A delivery add-on must follow the original order's custody."))
    assert_cycle_membership(cycle, for_update=True)
    if frappe.db.exists("Delivery Settlement Item", {"invoice_number": invoice.name}):
        frappe.throw(_("This order already has a custody membership row."))
    with custody_write():
        cycle.append("invoices", {"invoice_number": invoice.name, "customer_name": invoice.customer_name})
        _set_membership(invoice, cycle.name)
        cycle.save(ignore_permissions=True)


def detach_invoice(invoice, cycle=None):
    cycle = cycle or invoice_cycle(invoice)
    if not cycle:
        return
    if not is_open_cycle(cycle):
        frappe.throw(_("A closed delivery custody cycle cannot be changed."))
    doc = frappe.get_doc("Delivery Settlement", cycle.name, for_update=True)
    assert_cycle_membership(doc, for_update=True)
    if not has_membership(invoice.name, cycle.name, for_update=True):
        frappe.throw(_("The existing delivery custody membership requires review."))
    from pharma_erp.pharma_erp.payment_card_management import _all_delivery_cash_rows
    if _all_delivery_cash_rows(invoice_names=[invoice.name], for_update=True):
        frappe.throw(_("An order with custody collections cannot be moved to another cycle."))
    row = next((row for row in doc.invoices if row.invoice_number == invoice.name), None)
    if row and (row.payment_entry or row.confirmed_collection_amount):
        frappe.throw(_("An order with custody collections cannot be moved to another cycle."))
    with custody_write():
        doc.remove(row)
        _set_membership(invoice, None)
        doc.save(ignore_permissions=True)


def on_invoice_submit(doc, method=None):
    assign_invoice(doc)


def on_invoice_reassignment(doc, method=None):
    before = doc.get_doc_before_save()
    if (doc.get("custom_order_type") != "Home Delivery" or doc.get("is_return") or not before):
        return
    if (before.get("custom_delivery_boy") != doc.get("custom_delivery_boy")
            or effective_shift(before) != effective_shift(doc)):
        if doc.get("custom_delivery_boy"):
            assign_invoice(doc)
        else:
            lock_shift(effective_shift(before))
            detach_invoice(doc, invoice_cycle(before))


def before_invoice_cancel(doc, method=None):
    link = doc.get(SETTLEMENT_FIELD)
    if not link and doc.get("custom_order_type") != "Home Delivery":
        return
    cycle = invoice_cycle(doc)
    if ((link and not cycle) or (not link and frappe.db.exists(
        "Delivery Settlement Item", {"invoice_number": doc.name},
    ))):
        frappe.throw(_("The existing delivery custody membership requires review."))
    if cycle:
        lock_shift(cycle.shift_reference)
        from pharma_erp.pharma_erp.delivery_trip import get_active_trip_for_invoice
        if get_active_trip_for_invoice(doc):
            frappe.throw(_("Resolve the order through its active delivery trip before cancelling."))
        if frappe.db.exists("Sales Invoice", {PARENT_INVOICE_FIELD: doc.name, "docstatus": 1}):
            frappe.throw(_("Resolve the submitted add-ons before cancelling the original order."))
        detach_invoice(doc, invoice_cycle(doc, for_update=True))


def cycle_invoices(cycle_name, *, for_update=False):
    return frappe.db.get_values(
        "Sales Invoice", filters={SETTLEMENT_FIELD: cycle_name},
        fieldname=["name", "docstatus", "company", "custom_pharmacy_branch", "custom_delivery_boy",
                "custom_delivery_shift", "custom_pharmacy_shift", "custom_delivery_status",
                "custom_driver_return_status", "custom_collection_verification_status",
                "custom_driver_reported_collected_amount", PARENT_INVOICE_FIELD],
        as_dict=True, for_update=for_update,
    )


def physical_order(invoice, members):
    return members.get(invoice.get(PARENT_INVOICE_FIELD), invoice)


def lock_delivery_invoice(invoice_name, *, allow_review=False):
    invoice = frappe.get_doc("Sales Invoice", invoice_name)
    shift = lock_shift(effective_shift(invoice), allow_review=allow_review)
    invoice = frappe.get_doc("Sales Invoice", invoice_name, for_update=True)
    if (effective_shift(invoice) != shift.name or invoice.company != shift.company
            or invoice.get("custom_pharmacy_branch") != shift.branch):
        frappe.throw(_("The delivery order no longer belongs to this shift and branch."))
    return invoice


def invoice_in_open_custody(invoice, employee, *, for_update=False):
    if (not employee or invoice.docstatus != 1 or cint(invoice.get("is_return"))
            or invoice.get("custom_order_type") != "Home Delivery"
            or invoice.get("custom_delivery_boy") != employee):
        return False
    cycle = invoice_cycle(invoice, for_update=for_update)
    if (not is_open_cycle(cycle) or not matches_cycle(invoice, cycle)
            or not has_membership(invoice.name, cycle.name, for_update=for_update)):
        return False
    shift = frappe.db.get_value(
        "Pharmacy Shift Closing", cycle.shift_reference, ["company", "branch"], as_dict=True,
    )
    if not shift or shift.company != invoice.company or shift.branch != cycle.branch:
        return False
    parent_name = invoice.get(PARENT_INVOICE_FIELD)
    if not parent_name:
        return True
    parent = frappe.get_doc("Sales Invoice", parent_name, for_update=for_update)
    return bool(parent.docstatus == 1 and parent.get(SETTLEMENT_FIELD) == cycle.name
                and parent.company == invoice.company and matches_cycle(parent, cycle)
                and not parent.get(PARENT_INVOICE_FIELD)
                and has_membership(parent.name, cycle.name, for_update=for_update))


def require_driver_invoice(invoice, employee, *, for_update=False):
    if not invoice_in_open_custody(invoice, employee, for_update=for_update):
        frappe.throw(_("This order is outside your open delivery custody."), frappe.PermissionError)


def trip_in_open_custody(trip, employee, *, for_update=False):
    if not employee or trip.get("employee") != employee or trip.docstatus == 2:
        return False
    invoices = {row.get(PARENT_INVOICE_FIELD) for row in trip.get("delivery_stops") or []}
    if not invoices or None in invoices or "" in invoices:
        return False
    cycle_names = set()
    for name in sorted(invoices):
        invoice = frappe.get_doc("Sales Invoice", name, for_update=for_update)
        if (effective_shift(invoice) != trip.get("custom_shift_reference")
                or invoice.company != trip.get("company")
                or not invoice_in_open_custody(invoice, employee, for_update=for_update)):
            return False
        cycle_names.add(invoice.get(SETTLEMENT_FIELD))
    return len(cycle_names) == 1


def require_driver_trip(trip, employee, *, for_update=False):
    if not trip_in_open_custody(trip, employee, for_update=for_update):
        frappe.throw(_("This trip is outside your open delivery custody."), frappe.PermissionError)


def driver_only(user=None):
    roles = set(frappe.get_roles(user or frappe.session.user))
    return "Delivery" in roles and not roles.intersection(HISTORY_ROLES)


def employee_for_user(user=None):
    return frappe.db.get_value("Employee", {"status": "Active", "user_id": user or frappe.session.user},
                               "name")

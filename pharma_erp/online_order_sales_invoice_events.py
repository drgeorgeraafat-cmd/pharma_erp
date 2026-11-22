from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime

from pharma_erp.pharma_erp import payment_card_management as shift_finance

from pharma_erp.pharma_erp.doctype.online_order.online_order import (
    _active_conversion_rows,
    _default_invoice_warehouse,
    _delivery_fee_item,
    _sync_home_delivery_order_from_invoice,
)

MONEY_TOLERANCE = 0.01
QTY_TOLERANCE = 0.000001
LATE_EXECUTION_STATUSES = {"Out for Delivery", "Delivered", "Returned", "Completed"}
def _reset_delivery_completion_control(order, sync_status="Pending"):
    for fieldname, value in (
        ("custom_delivery_sync_status", sync_status),
        ("custom_delivery_sync_notes", ""),
        ("custom_delivery_synced_by", None),
        ("custom_delivery_synced_at", None),
        ("custom_delivery_completion_readiness_status", "Pending"),
        ("custom_delivery_completion_readiness_notes", ""),
        ("custom_delivery_completion_checked_by", None),
        ("custom_delivery_completion_checked_at", None),
    ):
        if order.meta.has_field(fieldname):
            order.set(fieldname, value)


def _online_order_name(doc) -> str:
    return str(doc.get("custom_online_order") or "").strip()


def _get_order(doc):
    order_name = _online_order_name(doc)
    if not order_name:
        return None
    if not frappe.db.exists("Online Order", order_name):
        frappe.throw(_("Linked Online Order {0} was not found.").format(order_name))
    return frappe.get_doc("Online Order", order_name)


def _assert_equal(label, actual, expected):
    if (actual or "") != (expected or ""):
        frappe.throw(
            _("Online Order submit guard failed: {0} must be {1}, not {2}.").format(
                label, expected or _("blank"), actual or _("blank")
            )
        )


def _assert_close(label, actual, expected, tolerance=MONEY_TOLERANCE):
    if abs(flt(actual) - flt(expected)) > tolerance:
        frappe.throw(
            _("Online Order submit guard failed: {0} must be {1}, not {2}.").format(
                label, flt(expected), flt(actual)
            )
        )


def _expected_item_code(order_row):
    if cint(order_row.alternative_accepted) and order_row.alternative_item:
        return order_row.alternative_item
    return order_row.item_code


def _invoice_rows_for_order(order, invoice):
    rows_by_name = {row.name: row for row in invoice.items if row.name}
    active_rows = _active_conversion_rows(order)
    resolved = []
    used_names = set()

    for index, order_row in enumerate(active_rows):
        invoice_row = None
        if order_row.sales_invoice_item:
            invoice_row = rows_by_name.get(order_row.sales_invoice_item)
        if not invoice_row and index < len(invoice.items):
            invoice_row = invoice.items[index]
        if not invoice_row:
            frappe.throw(
                _("Online Order submit guard failed: invoice row for Online Order row {0} is missing.").format(
                    order_row.idx
                )
            )
        if invoice_row.name:
            used_names.add(invoice_row.name)
        resolved.append((order_row, invoice_row))

    remaining = [row for row in invoice.items if not row.name or row.name not in used_names]
    return resolved, remaining


def validate_linked_online_order_invoice(doc, method=None):
    order = _get_order(doc)
    if not order:
        return

    from pharma_erp.online_stock import managed, managed_return, validate_return, validate_invoice
    if managed_return(doc):
        validate_return(doc)
        return
    if managed(order):
        validate_invoice(order, doc, final=method == "before_submit")
        return
    if cint(doc.is_return):
        frappe.throw(_("A return/credit note cannot be the active invoice of an Online Order."))
    if cint(doc.is_pos):
        frappe.throw(_("Online Order conversion must remain a non-POS Sales Invoice."))
    if cint(doc.update_stock):
        frappe.throw(_("Online Order Sales Invoice must keep Update Stock disabled."))
    if order.sales_order:
        frappe.throw(_("This Online Order is using the Sales Order conversion path."))
    if order.sales_invoice and order.sales_invoice != doc.name:
        frappe.throw(
            _("Online Order {0} is linked to another Sales Invoice: {1}.").format(
                order.name, order.sales_invoice
            )
        )

    _assert_equal(_("Customer"), doc.customer, order.customer)
    _assert_equal(_("Company"), doc.company, order.company)
    _assert_equal(_("Currency"), doc.currency, order.currency)
    _assert_equal(_("Selling Price List"), doc.selling_price_list, order.price_list)
    _assert_equal(
        _("Order Type"),
        doc.get("custom_order_type"),
        "Home Delivery" if order.fulfilment_method == "Home Delivery" else "Walk In",
    )

    if order.fulfilment_method == "Home Delivery":
        _assert_equal(_("Customer Address"), doc.customer_address, order.customer_address)
        _assert_equal(_("Shipping Address"), doc.shipping_address_name, order.customer_address)
        _assert_equal(_("Delivery Zone"), doc.get("custom_delivery_zone"), order.delivery_zone)
        _assert_close(_("Delivery Fee"), doc.get("custom_delivery_fee"), order.delivery_fee)

    expected_warehouse = _default_invoice_warehouse(order)
    mapped_rows, remaining_rows = _invoice_rows_for_order(order, doc)
    for order_row, invoice_row in mapped_rows:
        expected_item = _expected_item_code(order_row)
        _assert_equal(_("Item in row {0}").format(order_row.idx), invoice_row.item_code, expected_item)
        _assert_close(
            _("Quantity in row {0}").format(order_row.idx),
            invoice_row.qty,
            order_row.approved_qty,
            QTY_TOLERANCE,
        )
        _assert_close(
            _("Rate in row {0}").format(order_row.idx),
            invoice_row.rate,
            order_row.approved_rate or order_row.listed_rate,
        )
        _assert_close(
            _("Discount % in row {0}").format(order_row.idx),
            invoice_row.discount_percentage,
            order_row.discount_percentage,
            QTY_TOLERANCE,
        )
        if cint(frappe.db.get_value("Item", expected_item, "is_stock_item")):
            _assert_equal(
                _("Warehouse in row {0}").format(order_row.idx),
                invoice_row.warehouse,
                order_row.warehouse or expected_warehouse,
            )

    expected_fee_item = _delivery_fee_item() if flt(order.delivery_fee) > 0 else ""
    if expected_fee_item:
        if len(remaining_rows) != 1:
            frappe.throw(_("Online Order submit guard failed: exactly one delivery fee row is required."))
        fee_row = remaining_rows[0]
        _assert_equal(_("Delivery Fee Item"), fee_row.item_code, expected_fee_item)
        _assert_close(_("Delivery Fee Qty"), fee_row.qty, 1, QTY_TOLERANCE)
        _assert_close(_("Delivery Fee Rate"), fee_row.rate, order.delivery_fee)
    elif remaining_rows:
        frappe.throw(_("Online Order submit guard failed: unexpected Sales Invoice item rows exist."))

    _assert_close(_("Invoice Grand Total"), doc.grand_total, order.grand_total)
    _assert_close(
        _("Invoice Net Total"),
        doc.net_total,
        flt(order.products_subtotal) + flt(order.delivery_fee),
    )
    _assert_close(_("Invoice Discount Amount"), doc.discount_amount, order.discount_amount)

    if (
        method == "validate"
        and cint(doc.docstatus) == 0
        and not doc.flags.get("controlled_online_order_submit")
        and not doc.flags.get("controlled_online_order_conversion")
    ):
        changed = False
        for fieldname, value in (
            ("custom_post_conversion_integrity_status", "Pending"),
            ("custom_post_conversion_integrity_notes", ""),
            ("custom_post_conversion_checked_by", None),
            ("custom_post_conversion_checked_at", None),
            ("custom_submit_readiness_status", "Pending"),
            ("custom_submit_readiness_notes", ""),
            ("custom_submit_readiness_checked_by", None),
            ("custom_submit_readiness_checked_at", None),
            ("custom_submit_execution_status", "Pending"),
            ("custom_submit_execution_notes", ""),
            ("custom_submitted_by", None),
            ("custom_submitted_at", None),
        ):
            if order.meta.has_field(fieldname) and order.get(fieldname) != value:
                order.set(fieldname, value)
                changed = True
        if changed:
            order.save(ignore_permissions=True)


def _bind_home_delivery_invoice_to_active_shift(doc, order):
    """Bind a controlled Online Order delivery invoice to the open shift.

    Delivery Management is intentionally scoped to the active Pharmacy Shift.
    A submitted Home Delivery invoice without a shift link becomes invisible
    on the operational board, so submission must not proceed without this
    binding.
    """
    if order.fulfilment_method != "Home Delivery":
        return ""

    active_shift = shift_finance._current_open_shift(doc.company)
    if not active_shift:
        frappe.throw(
            _(
                "An open Pharmacy Shift is required before submitting a Home "
                "Delivery Sales Invoice. Open the shift first, then retry."
            )
        )

    active_shift_name = active_shift.name

    current_shift = str(
        doc.get("custom_delivery_shift")
        or doc.get("custom_pharmacy_shift")
        or ""
    ).strip()

    if current_shift and current_shift != active_shift_name:
        frappe.throw(
            _(
                "Sales Invoice is linked to delivery shift {0}, but the active "
                "shift is {1}. Use the controlled shift transfer process."
            ).format(current_shift, active_shift_name)
        )

    for fieldname in (
        "custom_pharmacy_shift",
        "custom_delivery_shift",
    ):
        if doc.meta.has_field(fieldname):
            doc.set(fieldname, active_shift_name)

    if (
        doc.meta.has_field("custom_original_delivery_shift")
        and not doc.get("custom_original_delivery_shift")
    ):
        doc.custom_original_delivery_shift = active_shift_name

    return active_shift_name

def _bind_pharmacy_pickup_invoice_to_active_shift(doc, order):
    """Bind a controlled Pharmacy Pickup invoice to the active sales shift.

    Pickup is represented as Walk In on Sales Invoice, but it is still an
    Online Order collection that must be posted inside the active Pharmacy
    Shift. Delivery-shift fields are intentionally left blank because no
    driver or Delivery Management execution is involved.
    """
    if order.fulfilment_method != "Pharmacy Pickup":
        return ""

    active_shift = shift_finance._current_open_shift(doc.company)
    if not active_shift:
        frappe.throw(
            _(
                "An open Pharmacy Shift is required before submitting a "
                "Pharmacy Pickup Sales Invoice. Open the shift first, then retry."
            )
        )

    active_shift_name = str(active_shift.name or "").strip()
    current_sales_shift = str(doc.get("custom_pharmacy_shift") or "").strip()
    current_delivery_shift = str(doc.get("custom_delivery_shift") or "").strip()

    if current_sales_shift and current_sales_shift != active_shift_name:
        frappe.throw(
            _(
                "Sales Invoice is linked to Pharmacy Shift {0}, but the active "
                "shift is {1}. Use the controlled shift process."
            ).format(current_sales_shift, active_shift_name)
        )

    if current_delivery_shift:
        frappe.throw(
            _(
                "Pharmacy Pickup Sales Invoice must not use Delivery Shift {0}."
            ).format(current_delivery_shift)
        )

    if doc.meta.has_field("custom_pharmacy_shift"):
        doc.custom_pharmacy_shift = active_shift_name

    return active_shift_name


def before_submit_linked_online_order_invoice(doc, method=None):
    from pharma_erp.online_stock import managed_return
    if managed_return(doc):
        return
    order = _get_order(doc)
    if not order:
        return
    validate_linked_online_order_invoice(doc, method)

    if order.sales_invoice != doc.name:
        frappe.throw(_("The Online Order must actively link this Sales Invoice before submit."))
    if order.status not in {"Confirmed", "Preparing"}:
        frappe.throw(
            _("Online Order must be Confirmed or Preparing before Sales Invoice submit.")
        )
    order._guard_confirmation_ready()
    if (
        order.meta.has_field("custom_post_conversion_integrity_status")
        and order.custom_post_conversion_integrity_status != "Ready"
    ):
        frappe.throw(
            _(
                "Verify Controlled Post-Conversion Integrity before submitting "
                "the linked Sales Invoice."
            )
        )
    if (
        order.meta.has_field("custom_submit_readiness_status")
        and order.custom_submit_readiness_status != "Ready"
    ):
        frappe.throw(
            _("Verify Controlled Sales Invoice Submit Readiness before submit.")
        )

    _bind_home_delivery_invoice_to_active_shift(doc, order)
    _bind_pharmacy_pickup_invoice_to_active_shift(doc, order)

    if order.status == "Confirmed":
        order.status = "Preparing"
        order.save(ignore_permissions=True)
        order.reload()

    if order.fulfilment_method == "Home Delivery" and doc.meta.has_field(
        "custom_delivery_status"
    ):
        doc.custom_delivery_status = "Ready for Delivery"


def _save_order_status(order, target_status, delivery_snapshot=""):
    if order.status != target_status:
        order.flags.ignore_online_order_transition = True
        order.status = target_status
    if order.meta.has_field("delivery_status_snapshot"):
        order.delivery_status_snapshot = delivery_snapshot or ""
    order.save(ignore_permissions=True)


def on_submit_linked_online_order_invoice(doc, method=None):
    from pharma_erp.online_stock import managed_return
    if managed_return(doc):
        return
    order = _get_order(doc)
    if not order:
        return
    if order.sales_invoice != doc.name:
        frappe.throw(_("Online Order active Sales Invoice link changed during submit."))

    if order.fulfilment_method == "Home Delivery":
        result = _sync_home_delivery_order_from_invoice(order, doc, save=True)
        target = result["online_order_status"]
    else:
        target = "Ready for Pickup"
        _save_order_status(order, target, "")

    for fieldname, value in (
        ("custom_submit_execution_status", "Submitted"),
        ("custom_submitted_by", frappe.session.user),
        ("custom_submitted_at", now_datetime()),
        ("custom_delivery_sync_status", "Synchronized"),
        ("custom_delivery_sync_notes", "Initial synchronization after controlled submit."),
        ("custom_delivery_synced_by", frappe.session.user),
        ("custom_delivery_synced_at", now_datetime()),
        ("custom_delivery_completion_readiness_status", "Pending"),
        ("custom_delivery_completion_readiness_notes", ""),
        ("custom_delivery_completion_checked_by", None),
        ("custom_delivery_completion_checked_at", None),
    ):
        if order.meta.has_field(fieldname):
            order.set(fieldname, value)
    order.save(ignore_permissions=True)

    order.add_comment(
        "Info",
        _("Sales Invoice {0} submitted; Online Order moved to {1}.").format(
            doc.name, target
        ),
    )


def sync_online_order_after_invoice_update(doc, method=None):
    from pharma_erp.online_stock import managed_return
    if managed_return(doc):
        return
    order = _get_order(doc)
    if not order or cint(doc.docstatus) != 1:
        return
    if order.fulfilment_method != "Home Delivery":
        return

    _sync_home_delivery_order_from_invoice(order, doc, save=False)
    _reset_delivery_completion_control(order, sync_status="Synchronized")
    if order.meta.has_field("custom_delivery_synced_by"):
        order.custom_delivery_synced_by = frappe.session.user
    if order.meta.has_field("custom_delivery_synced_at"):
        order.custom_delivery_synced_at = now_datetime()
    order.save(ignore_permissions=True)


def before_cancel_linked_online_order_invoice(doc, method=None):
    from pharma_erp.online_stock import managed_return
    if managed_return(doc):
        return
    order = _get_order(doc)
    if not order:
        return
    if order.sales_invoice != doc.name:
        frappe.throw(_("This Sales Invoice is not the active invoice linked to the Online Order."))
    if order.status in LATE_EXECUTION_STATUSES:
        frappe.throw(
            _(
                "Sales Invoice cannot be cancelled after delivery execution has started. "
                "Use the controlled return/reversal process."
            )
        )
    payment_links = {
        str(order.payment_entry or "").strip(),
        str(doc.get("custom_collection_payment_entry") or "").strip(),
        str(doc.get("custom_prepaid_payment_entry") or "").strip(),
    }
    payment_links.discard("")
    for payment_name in sorted(payment_links):
        if not frappe.db.exists("Payment Entry", payment_name):
            continue
        payment_docstatus = cint(
            frappe.db.get_value("Payment Entry", payment_name, "docstatus")
        )
        if payment_docstatus < 2:
            frappe.throw(
                _(
                    "Cancel or delete active collection Payment Entry {0} before cancelling this Sales Invoice."
                ).format(payment_name)
            )


def on_cancel_linked_online_order_invoice(doc, method=None):
    from pharma_erp.online_stock import managed_return
    if managed_return(doc):
        return
    order = _get_order(doc)
    if not order:
        return
    cancelled_invoice = doc.name

    order.flags.ignore_online_order_transition = True
    order.status = "Preparing"
    order.sales_invoice = None
    order.conversion_path = None
    order.converted_by = None
    order.converted_at = None
    for fieldname, value in (
        ("custom_conversion_execution_status", "Pending"),
        ("custom_conversion_execution_notes", ""),
        ("custom_conversion_executed_by", None),
        ("custom_conversion_executed_at", None),
        ("custom_post_conversion_integrity_status", "Pending"),
        ("custom_post_conversion_integrity_notes", ""),
        ("custom_post_conversion_checked_by", None),
        ("custom_post_conversion_checked_at", None),
        ("custom_submit_readiness_status", "Pending"),
        ("custom_submit_readiness_notes", ""),
        ("custom_submit_readiness_checked_by", None),
        ("custom_submit_readiness_checked_at", None),
        ("custom_submit_execution_status", "Pending"),
        ("custom_submit_execution_notes", ""),
        ("custom_submitted_by", None),
        ("custom_submitted_at", None),
        ("custom_delivery_sync_status", "Pending"),
        ("custom_delivery_sync_notes", ""),
        ("custom_delivery_synced_by", None),
        ("custom_delivery_synced_at", None),
        ("custom_delivery_completion_readiness_status", "Pending"),
        ("custom_delivery_completion_readiness_notes", ""),
        ("custom_delivery_completion_checked_by", None),
        ("custom_delivery_completion_checked_at", None),
    ):
        if order.meta.has_field(fieldname):
            order.set(fieldname, value)
    order.payment_entry = None
    order.verified_paid_amount = 0
    order.payment_verified_by = None
    order.payment_verified_at = None
    order.payment_status = (
        "No Collection Required"
        if order.payment_timing == "No Collection Required"
        else "Pending Collection"
    )
    if order.meta.has_field("delivery_status_snapshot"):
        order.delivery_status_snapshot = ""
    for fieldname in (
        "delivery_boy",
        "delivery_trip",
        "delivery_attempt",
        "delivery_departure_at",
        "delivery_delivered_at",
        "delivery_completed_by",
        "delivery_completed_at",
        "delivery_completion_notes",
    ):
        if order.meta.has_field(fieldname):
            order.set(fieldname, None)
    for row in order.items:
        row.sales_invoice_item = None
    order.save(ignore_permissions=True)
    order.add_comment(
        "Info",
        _(
            "Sales Invoice {0} was cancelled. Active conversion links were cleared and the order returned to Preparing."
        ).format(cancelled_invoice),
    )

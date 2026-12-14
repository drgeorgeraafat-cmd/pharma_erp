import json
import re
from collections import defaultdict

import frappe
from frappe import _
from frappe.model import get_permitted_fields
from frappe.model.naming import make_autoname
from frappe.utils import cint, flt, fmt_money, getdate, nowdate
from werkzeug.wrappers import Response

from pharma_erp.pharma_erp.delivery_attempt import mark_add_on_invoice_created
from pharma_erp.pharma_erp.branch_operational_integration import (
    branch_from_canonical_warehouse,
    resolve_pos_context,
    resolve_role_context,
)
from pharma_erp.pharma_erp.customer_reservation_contract import (
    locked_reservation_pricing,
    validate_locked_reservation_price,
    weighted_source_price,
)
from pharma_erp.retail_price_lots import (
    LOT_DOCTYPE,
    LOT_FIELD,
    allocate_retail_lots,
    find_source_matches,
    get_available_retail_lots,
)


# =====================================================
# Helpers
# =====================================================


from pharma_erp.pharma_erp import pos_shift_posting


def _get_settings():
    try:
        return frappe.get_cached_doc("Pharmacy POS Settings")
    except Exception:
        return frappe._dict(
            {
                "default_warehouse": "",
                "default_price_list": "",
                "default_customer": "",
                "search_limit": 20,
                "enable_fuzzy_search": 0,
                "auto_batch_selection": 1,
                "auto_focus_search": 1,
                "default_mode_of_payment": "Cash",
            }
        )


def _has_field(doctype, fieldname):
    return bool(frappe.get_meta(doctype).has_field(fieldname))


def _set_if_field(doc, fieldname, value):
    if value is not None and _has_field(doc.doctype, fieldname):
        doc.set(fieldname, value)


def _safe_limit(value, default=20, maximum=100):
    value = cint(value) or default
    return max(1, min(value, maximum))


def _company(value=None):
    return (
        value
        or frappe.defaults.get_user_default("Company")
        or frappe.db.get_single_value("Global Defaults", "default_company")
        or ""
    )


def _canonical_pos_context(company=None, branch=None, submitted_warehouse=None):
    company = _company(company)
    return frappe._dict(
        resolve_pos_context(
            company=company,
            requested_branch=branch,
            submitted_warehouse=submitted_warehouse,
        )
    )


def _canonical_customer_return_context(company=None, branch=None, submitted_warehouse=None):
    company = _company(company)
    return frappe._dict(
        resolve_role_context(
            company=company,
            role="Customer Return",
            requested_branch=branch,
            submitted_warehouse=submitted_warehouse,
        )
    )


def _company_cost_center(company):
    if not company:
        return ""

    return frappe.db.get_value(
        "Company",
        company,
        "cost_center",
    ) or ""



def _search_pattern(txt):
    """Build a tolerant LIKE pattern: spaces and * act as wildcards."""
    raw = (txt or "").strip()
    tokens = [token for token in re.split(r"[\s*%]+", raw) if token]
    like_pattern = "%" + "%".join(tokens) + "%" if tokens else "%"
    compact = re.sub(r"[\s*%_-]+", "", raw).lower()
    return raw, like_pattern, compact




_CODE128_PATTERNS = [
    "212222", "222122", "222221", "121223", "121322", "131222",
    "122213", "122312", "132212", "221213", "221312", "231212",
    "112232", "122132", "122231", "113222", "123122", "123221",
    "223211", "221132", "221231", "213212", "223112", "312131",
    "311222", "321122", "321221", "312212", "322112", "322211",
    "212123", "212321", "232121", "111323", "131123", "131321",
    "112313", "132113", "132311", "211313", "231113", "231311",
    "112133", "112331", "132131", "113123", "113321", "133121",
    "313121", "211331", "231131", "213113", "213311", "213131",
    "311123", "311321", "331121", "312113", "312311", "332111",
    "314111", "221411", "431111", "111224", "111422", "121124",
    "121421", "141122", "141221", "112214", "112412", "122114",
    "122411", "142112", "142211", "241211", "221114", "413111",
    "241112", "134111", "111242", "121142", "121241", "114212",
    "124112", "124211", "411212", "421112", "421211", "212141",
    "214121", "412121", "111143", "111341", "131141", "114113",
    "114311", "411113", "411311", "113141", "114131", "311141",
    "411131", "211412", "211214", "211232", "2331112",
]


def _code128_svg(value: str, height: int = 60, module: int = 2) -> str:
    value = str(value or "").strip()
    if not value:
        return ""
    if any(ord(char) < 32 or ord(char) > 126 for char in value):
        value = value.encode("ascii", "ignore").decode("ascii")
    if not value:
        return ""

    codes = [104] + [ord(char) - 32 for char in value]
    checksum = 104
    for index, code_value in enumerate(codes[1:], start=1):
        checksum += index * code_value
    codes.extend([checksum % 103, 106])

    quiet = 10 * module
    x = quiet
    bars = []
    for code_value in codes:
        pattern = _CODE128_PATTERNS[code_value]
        black = True
        for width_char in pattern:
            width = int(width_char) * module
            if black:
                bars.append(
                    f'<rect x="{x}" y="0" width="{width}" height="{height}" fill="#000"/>'
                )
            x += width
            black = not black
    total_width = x + quiet
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_width}" '
        f'height="{height}" viewBox="0 0 {total_width} {height}" role="img">'
        + "".join(bars)
        + "</svg>"
    )


def _qr_data_uri(value: str) -> str:
    value = str(value or "").strip()
    if not value:
        return ""
    try:
        import base64
        import io
        import qrcode

        image = qrcode.make(value)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
    except Exception:
        return ""


@frappe.whitelist()
def get_stock_source_label_data(source_type, source_name):
    source_type = str(source_type or "").strip().lower()
    source_name = str(source_name or "").strip()
    if not source_name:
        frappe.throw(_("Stock source is required."))

    if source_type == "batch":
        fields = ["name", "item", "expiry_date"]
        for fieldname in (
            "custom_printed_retail_price",
            "custom_pharmacy_barcode",
            "custom_pharmacy_qr_value",
        ):
            if _has_field("Batch", fieldname):
                fields.append(fieldname)
        source = frappe.db.get_value("Batch", source_name, fields, as_dict=True)
        if not source:
            frappe.throw(_("Batch {0} was not found.").format(source_name))
        item_code = source.item
        price = flt(
            source.get("custom_printed_retail_price")
            or _item_customer_price(item_code)
        )
        barcode_value = source.get("custom_pharmacy_barcode") or source.name
        qr_value = source.get("custom_pharmacy_qr_value") or f"BATCH:{source.name}"
        source_label = _("Batch")
        expiry_date = source.expiry_date
    elif source_type in {"retail_lot", "lot"}:
        if not frappe.db.exists("DocType", LOT_DOCTYPE):
            frappe.throw(_("Internal Retail Price Lot is not installed."))
        source = frappe.db.get_value(
            LOT_DOCTYPE,
            source_name,
            [
                "name",
                "item_code",
                "retail_price",
                "expiry_date",
                "barcode_value",
                "qr_value",
                "available_qty",
            ],
            as_dict=True,
        )
        if not source:
            frappe.throw(_("Retail Price Lot {0} was not found.").format(source_name))
        item_code = source.item_code
        price = flt(source.retail_price)
        barcode_value = source.barcode_value or source.name
        qr_value = source.qr_value or f"RPL:{source.name}"
        source_label = _("Price Lot")
        expiry_date = source.expiry_date
    else:
        frappe.throw(_("Invalid stock source type."))

    item_name = frappe.db.get_value("Item", item_code, "item_name") or item_code
    return {
        "source_type": source_type,
        "source_name": source_name,
        "source_label": source_label,
        "item_code": item_code,
        "item_name": item_name,
        "retail_price": price,
        "expiry_date": expiry_date,
        "barcode_value": barcode_value,
        "qr_value": qr_value,
        "barcode_svg": _code128_svg(barcode_value),
        "qr_data_uri": _qr_data_uri(qr_value),
    }


def _user_is_manager():
    roles = set(frappe.get_roles(frappe.session.user))
    return bool(roles.intersection({"System Manager", "Sales Manager", "Accounts Manager"}))


def _get_all_item_batches(item_code):
    if not item_code:
        return []
    rows = frappe.get_all(
        "Batch",
        filters={"item": item_code},
        fields=["name", "expiry_date", "disabled"],
        order_by="expiry_date asc, name asc",
        limit=500,
    )
    today = getdate(nowdate())
    result = []
    for row in rows:
        if cint(row.get("disabled")):
            continue
        if row.get("expiry_date") and getdate(row.expiry_date) < today:
            continue
        result.append(row)
    return result


def _reconcile_selected_allocations(invoice_name, allocations):
    """Reconcile selected Credit Notes against a submitted invoice.

    Payment Entry advances are attached to the Sales Invoice before submit.
    This helper is therefore primarily for credit notes.  It keeps the source
    document's full unreconciled balance while applying only the requested
    amount, which prevents ERPNext's "modified after you pulled it" check from
    comparing a partial requested amount with the source's full balance.
    """
    allocations = [
        frappe._dict(row)
        for row in (allocations or [])
        if flt(row.get("allocated_amount")) > 0
    ]
    if not allocations:
        return

    from erpnext.accounts.doctype.payment_reconciliation.payment_reconciliation import (
        PaymentReconciliation,
    )

    for requested in allocations:
        target = frappe.get_doc("Sales Invoice", invoice_name)
        if target.docstatus != 1:
            frappe.throw(
                _("Invoice {0} must be submitted before allocation.").format(invoice_name)
            )
        if flt(target.outstanding_amount) <= 0.009:
            break

        reconciliation = PaymentReconciliation(
            {
                "doctype": "Payment Reconciliation",
                "company": target.company,
                "party_type": "Customer",
                "party": target.customer,
                "receivable_payable_account": target.debit_to,
                "invoice_name": target.name,
                "payment_name": requested.reference_name,
                "invoice_limit": 50,
                "payment_limit": 50,
            }
        )
        reconciliation.get_unreconciled_entries()

        payment = next(
            (
                row
                for row in reconciliation.payments
                if row.reference_type == requested.reference_type
                and row.reference_name == requested.reference_name
            ),
            None,
        )
        invoice = next(
            (
                row
                for row in reconciliation.invoices
                if row.invoice_type == "Sales Invoice"
                and row.invoice_number == target.name
            ),
            None,
        )

        if not payment:
            frappe.throw(
                _("The selected customer balance {0} is no longer available.").format(
                    requested.reference_name
                )
            )
        if not invoice:
            frappe.throw(
                _("Invoice {0} has no outstanding amount to reconcile.").format(
                    target.name
                )
            )

        available = abs(
            flt(payment.get("unreconciled_amount") or payment.get("amount"))
        )
        outstanding = abs(flt(invoice.outstanding_amount))
        amount = min(flt(requested.allocated_amount), available, outstanding)
        if amount <= 0:
            continue

        payment_data = payment.as_dict() if hasattr(payment, "as_dict") else dict(payment)
        invoice_data = invoice.as_dict() if hasattr(invoice, "as_dict") else dict(invoice)
        payment_data["amount"] = available
        payment_data["unreconciled_amount"] = available
        invoice_data["outstanding_amount"] = outstanding

        reconciliation.allocate_entries(
            {"payments": [payment_data], "invoices": [invoice_data]}
        )
        if not reconciliation.allocation:
            frappe.throw(
                _("Unable to allocate customer balance {0}.").format(
                    requested.reference_name
                )
            )

        allocation = reconciliation.allocation[0]
        allocation.amount = available
        allocation.unreconciled_amount = available
        allocation.allocated_amount = amount
        allocation.difference_amount = 0
        allocation.exchange_rate = allocation.exchange_rate or 1
        allocation.gain_loss_posting_date = (
            payment.get("posting_date") or nowdate()
        )
        allocation.debit_or_credit_note_posting_date = (
            payment.get("posting_date") or nowdate()
        )

        reconciliation.reconcile_allocations()


def _item_ingredient_summary(item_code):
    if not item_code or not frappe.db.exists("DocType", "Item Active Ingredient"):
        return ""

    if not _has_field("Item", "custom_active_ingredients"):
        return ""

    ingredient_name_sql = (
        "COALESCE(NULLIF(ai.ingredient_name, ''), iai.active_ingredient)"
        if frappe.db.exists("DocType", "Active Ingredient")
        and _has_field("Active Ingredient", "ingredient_name")
        else "iai.active_ingredient"
    )
    strength_sql = "iai.strength" if _has_field("Item Active Ingredient", "strength") else "0"
    uom_sql = "iai.strength_uom" if _has_field("Item Active Ingredient", "strength_uom") else "''"
    active_link_sql = (
        "LEFT JOIN `tabActive Ingredient` ai ON ai.name = iai.active_ingredient"
        if frappe.db.exists("DocType", "Active Ingredient")
        else ""
    )

    return frappe.db.sql(
        f"""
        SELECT GROUP_CONCAT(
            DISTINCT CONCAT(
                {ingredient_name_sql},
                CASE WHEN IFNULL({strength_sql}, 0) > 0
                    THEN CONCAT(' ', CAST({strength_sql} AS CHAR),
                        CASE WHEN IFNULL({uom_sql}, '') != '' THEN CONCAT(' ', {uom_sql}) ELSE '' END)
                    ELSE ''
                END
            )
            ORDER BY iai.idx
            SEPARATOR ' + '
        )
        FROM `tabItem Active Ingredient` iai
        {active_link_sql}
        WHERE iai.parent = %(item_code)s
          AND iai.parenttype = 'Item'
          AND iai.parentfield = 'custom_active_ingredients'
        """,
        {"item_code": item_code},
    )[0][0] or ""



def _ingredient_signature(item_code):
    if not item_code or not frappe.db.exists("DocType", "Item Active Ingredient"):
        return tuple()
    rows = frappe.get_all(
        "Item Active Ingredient",
        filters={
            "parent": item_code,
            "parenttype": "Item",
            "parentfield": "custom_active_ingredients",
        },
        fields=["active_ingredient", "strength", "strength_uom"],
        order_by="idx asc",
        limit=100,
    )
    return tuple(
        sorted(
            (
                (row.get("active_ingredient") or "").strip().lower(),
                round(flt(row.get("strength")), 6),
                (row.get("strength_uom") or "").strip().lower(),
            )
            for row in rows
            if row.get("active_ingredient")
        )
    )


def _get_item_alternatives(item_code, warehouse="", limit=20):
    signature = _ingredient_signature(item_code)
    if not signature:
        return []

    active_names = sorted({row[0] for row in signature if row[0]})
    if not active_names:
        return []

    # Link values preserve the original case; get them again for the IN filter.
    link_values = frappe.get_all(
        "Item Active Ingredient",
        filters={
            "parent": item_code,
            "parenttype": "Item",
            "parentfield": "custom_active_ingredients",
        },
        pluck="active_ingredient",
        limit=100,
    )
    candidates = frappe.get_all(
        "Item Active Ingredient",
        filters={
            "active_ingredient": ("in", list(set(link_values))),
            "parent": ("!=", item_code),
            "parenttype": "Item",
            "parentfield": "custom_active_ingredients",
        },
        pluck="parent",
        distinct=True,
        limit=500,
    )

    dosage_field = next(
        (field for field in ["custom_dosage_form", "dosage_form"] if _has_field("Item", field)),
        None,
    )
    source_dosage = frappe.db.get_value("Item", item_code, dosage_field) if dosage_field else ""
    fee_item = _get_settings().get("delivery_fee_item") or ""
    result = []

    for candidate in candidates:
        if candidate == fee_item or _ingredient_signature(candidate) != signature:
            continue
        if dosage_field and source_dosage:
            candidate_dosage = frappe.db.get_value("Item", candidate, dosage_field)
            if candidate_dosage and candidate_dosage != source_dosage:
                continue
        item = frappe.db.get_value(
            "Item",
            candidate,
            ["disabled", "is_sales_item"],
            as_dict=True,
        )
        if not item or cint(item.disabled) or not cint(item.is_sales_item):
            continue
        context = _item_context(candidate, warehouse)
        result.append(
            {
                "item_code": context.item_code,
                "item_name": context.item_name,
                "item_name_ar": context.get("custom_item_name_ar") or "",
                "ingredient_summary": context.get("ingredient_summary") or "",
                "image": context.get("image") or "",
                "actual_qty": flt(context.get("actual_qty")),
                "customer_price": flt(context.get("custom_customer_price")),
                "dosage_form": context.get(dosage_field) if dosage_field else "",
            }
        )
        if len(result) >= _safe_limit(limit, 20, 50):
            break

    result.sort(key=lambda row: (-flt(row.get("actual_qty")), row.get("item_name") or row.get("item_code")))
    return result


def _delivery_zone_data(zone_name):
    if not zone_name or not frappe.db.exists("DocType", "Delivery Zone"):
        return None

    fields = ["name"]
    for fieldname in [
        "zone_name",
        "zone_name_ar",
        "is_active",
        "warehouse",
        "priority",
        "delivery_fee",
        "small_order_threshold",
        "small_order_delivery_fee",
        "minimum_order_amount",
        "free_delivery_above",
        "estimated_time_mins",
        "notes",
    ]:
        if _has_field("Delivery Zone", fieldname):
            fields.append(fieldname)

    data = frappe.db.get_value("Delivery Zone", zone_name, fields, as_dict=True)
    if not data:
        frappe.throw(_("Delivery Zone {0} was not found.").format(zone_name))
    return frappe._dict(data)


def _calculate_delivery_fee(zone, products_subtotal):
    zone = frappe._dict(zone or {})
    products_subtotal = flt(products_subtotal, 6)
    minimum_order = flt(zone.get("minimum_order_amount"))
    free_above = flt(zone.get("free_delivery_above"))
    small_threshold = flt(zone.get("small_order_threshold"))
    standard_fee = flt(zone.get("delivery_fee"))
    small_fee = flt(zone.get("small_order_delivery_fee"))

    if minimum_order > 0 and products_subtotal + 1e-9 < minimum_order:
        frappe.throw(
            _("Minimum order for delivery zone {0} is {1}. Current products total is {2}.").format(
                zone.get("zone_name_ar") or zone.get("zone_name") or zone.get("name"),
                minimum_order,
                products_subtotal,
            )
        )

    if free_above > 0 and products_subtotal + 1e-9 >= free_above:
        return frappe._dict({"fee": 0, "rule": "Free Delivery"})

    if small_threshold > 0 and products_subtotal + 1e-9 < small_threshold:
        return frappe._dict(
            {
                "fee": small_fee if small_fee > 0 else standard_fee,
                "rule": "Small Order",
            }
        )

    return frappe._dict({"fee": standard_fee, "rule": "Standard Delivery"})


def _validate_delivery_address(customer, address_name, warehouse):
    if not address_name:
        frappe.throw(_("Select a delivery address."))
    if not frappe.db.exists("Address", address_name):
        frappe.throw(_("Address {0} was not found.").format(address_name))

    linked = frappe.db.exists(
        "Dynamic Link",
        {
            "parent": address_name,
            "parenttype": "Address",
            "link_doctype": "Customer",
            "link_name": customer,
        },
    )
    if not linked:
        frappe.throw(_("The selected address does not belong to customer {0}.").format(customer))

    if not _has_field("Address", "custom_delivery_zone"):
        frappe.throw(_("Add custom_delivery_zone to Address before using Home Delivery."))

    zone_name = frappe.db.get_value("Address", address_name, "custom_delivery_zone")
    if not zone_name:
        frappe.throw(_("The selected address has no Delivery Zone."))

    zone = _delivery_zone_data(zone_name)
    if not cint(zone.get("is_active", 1)):
        frappe.throw(_("The selected Delivery Zone is inactive."))

    zone_warehouse = zone.get("warehouse") or ""
    if zone_warehouse and warehouse and zone_warehouse != warehouse:
        frappe.throw(
            _("Delivery Zone {0} belongs to warehouse {1}, not {2}.").format(
                zone.get("zone_name_ar") or zone.get("zone_name") or zone.name,
                zone_warehouse,
                warehouse,
            )
        )
    return zone


def _append_delivery_fee_item(doc, context, products_subtotal):
    if context.order_type != "Home Delivery":
        return frappe._dict({"fee": 0, "rule": "", "zone": None})

    zone = context.delivery_zone
    calculation = _calculate_delivery_fee(zone, products_subtotal)
    fee = flt(calculation.fee, 6)
    settings = context.settings
    fee_item = settings.get("delivery_fee_item") or ""

    if fee > 0:
        if not fee_item:
            frappe.throw(_("Set Delivery Fee Item in Pharmacy POS Settings."))
        item = frappe.db.get_value(
            "Item",
            fee_item,
            ["name", "disabled", "is_sales_item", "is_stock_item"],
            as_dict=True,
        )
        if not item or cint(item.disabled) or not cint(item.is_sales_item):
            frappe.throw(_("The configured Delivery Fee Item is invalid or disabled."))
        if cint(item.is_stock_item):
            frappe.throw(_("Delivery Fee Item must be a non-stock service item."))

        row = doc.append("items", {})
        row.item_code = fee_item
        row.qty = 1
        row.rate = fee
        row.price_list_rate = fee
        row.discount_percentage = 0
        row.warehouse = ""
        if context.cost_center and _has_field("Sales Invoice Item", "cost_center"):
            row.cost_center = context.cost_center

    _set_if_field(doc, "custom_delivery_zone", zone.name)
    _set_if_field(doc, "custom_delivery_fee", fee)
    _set_if_field(doc, "custom_estimated_delivery_time", cint(zone.get("estimated_time_mins")))
    _set_if_field(doc, "custom_delivery_fee_rule", calculation.rule)

    return frappe._dict({"fee": fee, "rule": calculation.rule, "zone": zone})



def _normalize_customer_code(value):
    value = (value or "").strip()
    if not value:
        return ""
    if value.isdigit():
        return value.zfill(6)
    return value


def _is_default_pos_customer(customer):
    settings = _get_settings()
    return bool(customer and customer == (settings.get("default_customer") or ""))


def _split_payment_rows_for_customer_credit(payments, amount_due):
    """Split tendered payments into invoice payments and unallocated customer credit."""
    invoice_rows = []
    advance_rows = []
    remaining_due = max(0, flt(amount_due, 6))

    for payment in payments or []:
        payment = frappe._dict(payment or {})
        amount = max(0, flt(payment.get("amount"), 6))
        if amount <= 0:
            continue

        applied = min(amount, remaining_due)
        if applied > 0:
            row = dict(payment)
            row["amount"] = flt(applied, 6)
            invoice_rows.append(row)
            remaining_due = flt(remaining_due - applied, 6)

        excess = flt(amount - applied, 6)
        if excess > 0:
            row = dict(payment)
            row["amount"] = excess
            advance_rows.append(row)

    return invoice_rows, advance_rows


def _create_customer_advance_payment(customer, company, payment, source_reference="", cost_center="", shift=None):
    payment = frappe._dict(payment or {})
    amount = flt(payment.get("amount"), 6)
    mode = payment.get("mode_of_payment")
    if amount <= 0:
        return None
    if not mode:
        frappe.throw(_("Mode of Payment is required for customer credit."))

    card_terminal = None
    if mode == "Credit Card":
        card_terminal = _resolve_card_terminal(payment.get("card_pos_terminal"), company)
        paid_to = card_terminal.clearing_account
    else:
        paid_to = _mode_of_payment_account(mode, company)
    if not paid_to:
        frappe.throw(
            _("No default account is configured for Mode of Payment {0} in company {1}.").format(
                mode, company
            )
        )

    from erpnext.accounts.party import get_party_account

    paid_from = get_party_account("Customer", customer, company)
    if not paid_from:
        frappe.throw(_("No receivable account was found for customer {0}.").format(customer))

    pe = frappe.new_doc("Payment Entry")
    pe.payment_type = "Receive"
    pe.company = company
    pe.posting_date = nowdate()
    pe.mode_of_payment = mode
    pe.party_type = "Customer"
    pe.party = customer
    pe.paid_from = paid_from
    pe.paid_to = paid_to
    pe.paid_amount = amount
    pe.received_amount = amount
    source_reference = (source_reference or "").strip()
    pe.reference_no = payment.get("reference_no") or source_reference or "Pharmacy POS Balance"
    pe.reference_date = nowdate()
    if source_reference:
        pe.remarks = _("Customer credit deposited from Pharmacy POS against {0}").format(
            source_reference
        )
    else:
        pe.remarks = payment.get("remarks") or _("Direct customer balance deposit from Pharmacy POS")
    if cost_center and _has_field("Payment Entry", "cost_center"):
        pe.cost_center = cost_center
    if card_terminal and _has_field("Payment Entry", "custom_card_pos_terminal"):
        pe.custom_card_pos_terminal = card_terminal.name

    if shift:
        pos_shift_posting.validate_tender(shift, mode, paid_to)
        _set_if_field(pe, "custom_pharmacy_shift", shift.name)
    pe.insert(ignore_permissions=True)
    pe.submit()
    return pe.name


def _generate_customer_code():
    if not _has_field("Customer", "custom_customer_code"):
        return ""

    for _ in range(100):
        generated = make_autoname("CUST-.######")
        code = generated.replace("CUST-", "", 1)
        if not frappe.db.exists("Customer", {"custom_customer_code": code}):
            return code

    frappe.throw(_("Unable to generate a unique Customer Code."))


def _ensure_customer_code(customer):
    if not customer or not _has_field("Customer", "custom_customer_code"):
        return ""

    code = frappe.db.get_value("Customer", customer, "custom_customer_code") or ""
    if code:
        return code

    code = _generate_customer_code()
    frappe.db.set_value("Customer", customer, "custom_customer_code", code, update_modified=False)
    return code


def _assert_pos_customer_create_permission():
    allowed_roles = {
        "System Manager", "Sales Manager", "Sales User",
        "Accounts Manager", "Accounts User", "POS User"
    }
    if not allowed_roles.intersection(set(frappe.get_roles(frappe.session.user))):
        frappe.throw(_("You are not allowed to create customers from Pharmacy POS."))


def _customer_result(customer):
    if not customer:
        return None
    fields = ["name", "customer_name", "mobile_no", "customer_type"]
    if _has_field("Customer", "custom_customer_code"):
        fields.append("custom_customer_code")
    data = frappe.db.get_value("Customer", customer, fields, as_dict=True)
    if data and _has_field("Customer", "custom_customer_code") and not data.get("custom_customer_code"):
        data.custom_customer_code = _ensure_customer_code(customer)
    return data


def _create_customer_address(customer, values):
    values = frappe._dict(values or {})
    address_line1 = (values.get("address_line1") or "").strip()
    city = (values.get("city") or "").strip()
    if not address_line1:
        return None
    if not city:
        frappe.throw(_("City is required when adding an address."))

    delivery_zone = (values.get("delivery_zone") or "").strip()
    if cint(values.get("require_delivery_zone")) and not delivery_zone:
        frappe.throw(_("Delivery Zone is required for Home Delivery."))
    if delivery_zone and not frappe.db.exists("Delivery Zone", delivery_zone):
        frappe.throw(_("Delivery Zone {0} was not found.").format(delivery_zone))

    customer_name = frappe.db.get_value("Customer", customer, "customer_name") or customer
    address = frappe.new_doc("Address")
    address.address_title = (values.get("address_title") or customer_name or customer).strip()
    address.address_type = values.get("address_type") or "Shipping"
    address.address_line1 = address_line1
    address.address_line2 = (values.get("address_line2") or "").strip()
    address.city = city
    address.state = (values.get("state") or "").strip()
    address.pincode = (values.get("pincode") or "").strip()
    address.phone = (values.get("phone") or "").strip()
    address.country = (
        values.get("country")
        or frappe.db.get_single_value("Global Defaults", "country")
        or "Egypt"
    )
    address.is_shipping_address = 1
    address.is_primary_address = 0 if frappe.db.exists("Dynamic Link", {
        "parenttype": "Address", "link_doctype": "Customer", "link_name": customer
    }) else 1
    if delivery_zone and _has_field("Address", "custom_delivery_zone"):
        address.custom_delivery_zone = delivery_zone
    address.append("links", {"link_doctype": "Customer", "link_name": customer})
    address.insert(ignore_permissions=True)
    return address.name

def _contract_discount_map(contract_doc):
    discounts = {}

    for _, value in contract_doc.as_dict().items():
        if not isinstance(value, list):
            continue

        for row in value:
            if not isinstance(row, dict):
                continue

            origin = (row.get("origin") or "").strip().lower()
            if not origin:
                continue

            discount = (
                row.get("discount")
                or row.get("discount_percentage")
                or row.get("discount_percent")
                or row.get("percentage")
                or 0
            )
            discounts[origin] = flt(discount)

    return discounts


def _item_customer_price(item_code):
    if not item_code or not _has_field("Item", "custom_customer_price"):
        return 0.0
    return flt(frappe.db.get_value("Item", item_code, "custom_customer_price") or 0)


def _batch_price_context(batch_no, item_code, fallback_price=0):
    if not batch_no:
        return frappe._dict(
            {
                "batch_no": "",
                "printed_retail_price": 0.0,
                "batch_price": 0.0,
                "customer_price": flt(fallback_price),
                "price_source": "Item Customer Price",
                "price_updated_from_invoice": 0,
                "price_integrity_error": 0,
            }
        )

    fields = ["name", "item", "expiry_date"]
    for fieldname in (
        "custom_printed_retail_price",
        "custom_price_updated_from_invoice",
    ):
        if _has_field("Batch", fieldname):
            fields.append(fieldname)

    batch = frappe.db.get_value("Batch", batch_no, fields, as_dict=True)
    if not batch:
        frappe.throw(_("Batch {0} was not found.").format(batch_no))
    if batch.item != item_code:
        frappe.throw(
            _("Batch {0} belongs to item {1}, not {2}.").format(
                batch_no, batch.item, item_code
            )
        )

    printed_price = flt(batch.get("custom_printed_retail_price") or 0)
    batch_price = printed_price
    updated_from_invoice = cint(
        batch.get("custom_price_updated_from_invoice") or 0
    )
    integrity_error = cint(bool(updated_from_invoice and batch_price <= 0))
    effective_price = 0.0 if integrity_error else flt(batch_price or fallback_price)

    if printed_price > 0:
        price_source = "Printed Batch Price"
    else:
        price_source = "Item Customer Price"

    return frappe._dict(
        {
            "batch_no": batch_no,
            "expiry_date": batch.get("expiry_date"),
            "printed_retail_price": printed_price,
            "batch_price": batch_price,
            "customer_price": effective_price,
            "price_source": price_source,
            "price_updated_from_invoice": updated_from_invoice,
            "price_integrity_error": integrity_error,
        }
    )


def _get_available_batches(item_code, warehouse):
    """Return non-expired batches with positive stock and effective retail price."""
    if not item_code or not warehouse:
        return []

    from erpnext.stock.doctype.batch.batch import get_batch_qty

    rows = get_batch_qty(item_code=item_code, warehouse=warehouse) or []
    today = getdate(nowdate())
    fallback_price = _item_customer_price(item_code)
    batches = []

    for row in rows:
        row = frappe._dict(row)
        batch_no = row.get("batch_no") or row.get("name")
        qty = flt(row.get("qty"))

        if not batch_no or qty <= 0:
            continue

        price_context = _batch_price_context(
            batch_no,
            item_code,
            fallback_price,
        )
        expiry_date = row.get("expiry_date") or price_context.get("expiry_date")

        if expiry_date and getdate(expiry_date) < today:
            continue

        batches.append(
            frappe._dict(
                {
                    "name": batch_no,
                    "batch_no": batch_no,
                    "expiry_date": expiry_date,
                    "qty": qty,
                    "printed_retail_price": price_context.printed_retail_price,
                    "batch_price": price_context.batch_price,
                    "customer_price": price_context.customer_price,
                    "price_source": price_context.price_source,
                    "price_updated_from_invoice": price_context.price_updated_from_invoice,
                    "price_integrity_error": price_context.price_integrity_error,
                }
            )
        )

    batches.sort(
        key=lambda batch: (
            getdate(batch.expiry_date)
            if batch.expiry_date
            else getdate("9999-12-31"),
            batch.name,
        )
    )
    return batches


def _allocate_batches(
    item_code,
    warehouse,
    required_qty,
    preferred_batch=None,
    strict_preferred=False,
):
    required_qty = flt(required_qty, 6)
    if required_qty <= 0:
        return []

    batches = _get_available_batches(item_code, warehouse)
    total_available = flt(sum(flt(batch.qty) for batch in batches), 6)

    if total_available + 1e-9 < required_qty:
        frappe.throw(
            _(
                "Insufficient batch stock for item {0} in warehouse {1}. "
                "Required: {2}, available: {3}."
            ).format(item_code, warehouse, required_qty, total_available)
        )

    ordered = []
    if preferred_batch:
        preferred = next(
            (batch for batch in batches if batch.name == preferred_batch), None
        )
        if not preferred:
            frappe.throw(
                _("Selected Batch {0} is not available for item {1}.").format(
                    preferred_batch, item_code
                )
            )
        ordered.append(preferred)

    if not strict_preferred:
        ordered.extend(batch for batch in batches if batch.name != preferred_batch)

    selected_available = flt(sum(flt(batch.qty) for batch in ordered), 6)
    if selected_available + 1e-9 < required_qty:
        if strict_preferred and preferred_batch:
            frappe.throw(
                _(
                    "Selected Batch {0} has insufficient stock. Required: {1}, available: {2}. "
                    "Choose Auto allocation or add another line."
                ).format(preferred_batch, required_qty, selected_available)
            )
        frappe.throw(
            _(
                "Insufficient batch stock for item {0} in warehouse {1}. "
                "Required: {2}, available: {3}."
            ).format(item_code, warehouse, required_qty, selected_available)
        )

    remaining = required_qty
    allocations = []

    for batch in ordered:
        if remaining <= 1e-9:
            break

        if cint(batch.get("price_integrity_error")):
            frappe.throw(
                _(
                    "Batch {0} is marked as priced from a Purchase Invoice, "
                    "but its retail price is missing."
                ).format(batch.name)
            )

        allocated_qty = min(flt(batch.qty), remaining)
        if allocated_qty <= 0:
            continue

        customer_price = flt(batch.get("customer_price") or 0)
        if customer_price <= 0:
            frappe.throw(
                _("Customer Price is missing for Batch {0}.").format(batch.name)
            )

        allocations.append(
            frappe._dict(
                {
                    "batch_no": batch.name,
                    "qty": flt(allocated_qty, 6),
                    "customer_price": customer_price,
                    "batch_price": flt(batch.get("batch_price") or 0),
                    "price_source": batch.get("price_source"),
                }
            )
        )
        remaining = flt(remaining - allocated_qty, 6)

    if remaining > 1e-9:
        frappe.throw(_("Unable to allocate batch stock for item {0}.").format(item_code))

    return allocations


def _allocate_pack_sources(
    sources,
    box_qty,
    unit_qty,
    pack_size,
    *,
    preferred_name=None,
    strict_preferred=False,
    name_field="name",
    qty_field="qty",
    source_label="stock source",
):
    """Allocate whole boxes without combining partial sources.

    Units may span multiple sources, but one whole box must come from a source
    that physically contains at least one complete box.
    """
    pack_size = flt(pack_size or 1) or 1
    box_qty = flt(box_qty, 6)
    unit_qty = flt(unit_qty, 6)
    rounded_units = round(unit_qty)
    if abs(unit_qty - rounded_units) > 0.000001:
        frappe.throw(_("Units must be entered as a whole number."))
    unit_qty = int(rounded_units)
    rounded_boxes = round(box_qty)
    if abs(box_qty - rounded_boxes) > 0.000001:
        frappe.throw(_("Boxes must be entered as a whole number."))
    box_qty = int(rounded_boxes)

    source_rows = [frappe._dict(row) for row in (sources or []) if flt(row.get(qty_field)) > 0]
    preferred = None
    if preferred_name:
        preferred = next(
            (row for row in source_rows if row.get(name_field) == preferred_name),
            None,
        )
        if not preferred:
            frappe.throw(
                _("Selected {0} {1} is not available.").format(
                    source_label, preferred_name
                )
            )

    ordered = [preferred] if preferred else []
    if not strict_preferred:
        ordered.extend(
            row
            for row in source_rows
            if not preferred or row.get(name_field) != preferred.get(name_field)
        )

    available = {
        row.get(name_field): flt(row.get(qty_field), 6)
        for row in ordered
    }
    allocations = {row.get(name_field): 0.0 for row in ordered}

    remaining_boxes = box_qty
    for row in ordered:
        if remaining_boxes <= 0:
            break
        name = row.get(name_field)
        full_boxes = int(max(0, available[name]))
        if full_boxes <= 0:
            continue
        allocated_boxes = min(full_boxes, remaining_boxes)
        allocations[name] = flt(allocations[name] + allocated_boxes, 6)
        available[name] = flt(available[name] - allocated_boxes, 6)
        remaining_boxes -= allocated_boxes

    if remaining_boxes > 0:
        selected = preferred_name or _("Auto allocation")
        frappe.throw(
            _(
                "{0} cannot supply {1} complete box(es). "
                "The remaining stock exists only as loose units. Set Boxes to 0 and enter Units."
            ).format(selected, remaining_boxes)
        )

    remaining_units_qty = flt(unit_qty / pack_size, 6)
    for row in ordered:
        if remaining_units_qty <= 0.000001:
            break
        name = row.get(name_field)
        allocated = min(available[name], remaining_units_qty)
        if allocated <= 0:
            continue
        allocations[name] = flt(allocations[name] + allocated, 6)
        available[name] = flt(available[name] - allocated, 6)
        remaining_units_qty = flt(remaining_units_qty - allocated, 6)

    if remaining_units_qty > 0.000001:
        total_units_available = flt(
            sum(max(0, qty) for qty in available.values()) * pack_size,
            6,
        )
        frappe.throw(
            _(
                "Insufficient loose-unit stock. Required Units: {0}, available Units: {1}."
            ).format(unit_qty, total_units_available)
        )

    result = []
    by_name = {row.get(name_field): row for row in ordered}
    for name, qty in allocations.items():
        if qty <= 0.000001:
            continue
        result.append(frappe._dict({"source": by_name[name], "qty": flt(qty, 6)}))
    return result


def _allocate_batches_by_pack(
    item_code,
    warehouse,
    box_qty,
    unit_qty,
    pack_size,
    preferred_batch=None,
    strict_preferred=False,
):
    batches = _get_available_batches(item_code, warehouse)
    raw_allocations = _allocate_pack_sources(
        batches,
        box_qty,
        unit_qty,
        pack_size,
        preferred_name=preferred_batch,
        strict_preferred=strict_preferred,
        name_field="name",
        qty_field="qty",
        source_label=_("Batch"),
    )
    allocations = []
    for raw in raw_allocations:
        batch = raw.source
        if cint(batch.get("price_integrity_error")):
            frappe.throw(
                _(
                    "Batch {0} is marked as priced from a Purchase Invoice, "
                    "but its retail price is missing."
                ).format(batch.name)
            )
        customer_price = flt(batch.get("customer_price"))
        if customer_price <= 0:
            frappe.throw(_("Customer Price is missing for Batch {0}.").format(batch.name))
        allocations.append(
            frappe._dict(
                {
                    "batch_no": batch.name,
                    "qty": raw.qty,
                    "customer_price": customer_price,
                    "batch_price": flt(batch.get("batch_price")),
                    "price_source": batch.get("price_source"),
                }
            )
        )
    return allocations


def _allocate_retail_lots_by_pack(
    item_code,
    warehouse,
    box_qty,
    unit_qty,
    pack_size,
    preferred_lot=None,
    strict_preferred=False,
):
    lots = get_available_retail_lots(item_code, warehouse)
    raw_allocations = _allocate_pack_sources(
        lots,
        box_qty,
        unit_qty,
        pack_size,
        preferred_name=preferred_lot,
        strict_preferred=strict_preferred,
        name_field="name",
        qty_field="available_qty",
        source_label=_("Retail Price Lot"),
    )
    allocations = []
    for raw in raw_allocations:
        lot = raw.source
        customer_price = flt(lot.get("retail_price"))
        if customer_price <= 0:
            frappe.throw(
                _("Customer Price is missing for Retail Price Lot {0}.").format(lot.name)
            )
        allocations.append(
            frappe._dict(
                {
                    "retail_price_lot": lot.name,
                    "qty": raw.qty,
                    "customer_price": customer_price,
                    "batch_price": 0,
                    "price_source": "Internal Retail Price Lot",
                }
            )
        )
    return allocations


def _item_context(item_code, warehouse=None):
    fields = ["name", "item_code", "item_name", "stock_uom", "has_batch_no", "is_stock_item", "image"]

    for fieldname in [
        "custom_customer_price",
        "custom_item_origin",
        "custom_pack_size",
        "custom_box_only",
        "custom_item_name_ar",
        "custom_search_keywords",
        "custom_dosage_form",
        "dosage_form",
    ]:
        if _has_field("Item", fieldname):
            fields.append(fieldname)

    item = frappe.db.get_value("Item", item_code, fields, as_dict=True)
    if not item:
        frappe.throw(_("Item {0} was not found.").format(item_code))

    item.batches = []
    item.retail_lots = []
    item.tracked_retail_lot_qty = 0

    if cint(item.has_batch_no) and warehouse:
        item.batches = _get_available_batches(item_code, warehouse)
        item.actual_qty = flt(sum(flt(batch.qty) for batch in item.batches), 6)
    elif warehouse:
        item.actual_qty = flt(
            frappe.db.get_value(
                "Bin",
                {"item_code": item_code, "warehouse": warehouse},
                "actual_qty",
            )
            or 0
        )
        item.retail_lots = get_available_retail_lots(item_code, warehouse)
        item.tracked_retail_lot_qty = flt(
            sum(flt(lot.available_qty) for lot in item.retail_lots),
            6,
        )
    else:
        item.actual_qty = flt(
            frappe.db.sql(
                """
                SELECT COALESCE(SUM(actual_qty), 0)
                FROM `tabBin`
                WHERE item_code = %s
                """,
                item_code,
            )[0][0]
        )

    item.ingredient_summary = _item_ingredient_summary(item_code)
    return item


def _canonical_pos_source_pricing(item_code, warehouse, requested_qty):
    """Price a reservation with the same stock sources used by Pharmacy POS."""

    item = _item_context(item_code, warehouse)
    qty = flt(requested_qty, 6)
    if qty <= 0:
        frappe.throw(_("Reservation quantity must be greater than zero."))

    pack_size = flt(item.get("custom_pack_size") or 1) or 1
    box_qty = int(qty)
    raw_units = flt((qty - box_qty) * pack_size, 6)
    unit_qty = int(round(raw_units))
    if abs(raw_units - unit_qty) > 0.000001:
        frappe.throw(
            _(
                "Reservation quantity {0} cannot be represented by pack size {1}."
            ).format(qty, pack_size)
        )

    if cint(item.get("has_batch_no")):
        allocations = _allocate_batches_by_pack(
            item_code,
            warehouse,
            box_qty,
            unit_qty,
            pack_size,
        )
    elif (
        cint(item.get("is_stock_item", 1))
        and warehouse
        and frappe.db.exists("DocType", LOT_DOCTYPE)
        and get_available_retail_lots(item_code, warehouse)
    ):
        allocations = _allocate_retail_lots_by_pack(
            item_code,
            warehouse,
            box_qty,
            unit_qty,
            pack_size,
        )
    else:
        fallback_price = flt(item.get("custom_customer_price"))
        allocations = [
            frappe._dict(
                {
                    "qty": qty,
                    "customer_price": fallback_price,
                    "price_source": "Item Customer Price",
                }
            )
        ]

    allocated_qty = flt(sum(flt(row.qty) for row in allocations), 6)
    if abs(allocated_qty - qty) > 0.000001:
        frappe.throw(
            _("Pharmacy POS source pricing did not cover the full reservation quantity.")
        )
    try:
        weighted_rate = weighted_source_price(allocations)
    except ValueError as exc:
        frappe.throw(_(str(exc)))
    if weighted_rate <= 0:
        frappe.throw(_("Customer Price is missing for item {0}.").format(item_code))

    return frappe._dict(
        {
            "price_list_rate": weighted_rate,
            "rate": weighted_rate,
            "discount_percentage": 0,
            "allocations": allocations,
        }
    )


def _mode_of_payment_account(mode_of_payment, company):
    if not mode_of_payment or not company:
        return None

    return frappe.db.get_value(
        "Mode of Payment Account",
        {"parent": mode_of_payment, "company": company},
        "default_account",
    )


def _resolve_card_terminal(terminal, company):
    filters = {"company": company, "enabled": 1}
    if terminal:
        filters["name"] = terminal
    rows = frappe.get_all("Card POS Terminal", filters=filters, fields=["name", "terminal_name", "bank_label", "clearing_account", "destination_bank_account"], order_by="terminal_name asc", limit_page_length=100)
    if terminal and not rows:
        frappe.throw(_("Invalid or disabled Card POS Terminal: {0}").format(terminal))
    if not terminal:
        if len(rows) == 1:
            return frappe._dict(rows[0])
        if not rows:
            frappe.throw(_("No enabled Card POS Terminal is configured."))
        frappe.throw(_("Select the Card POS Terminal for Credit Card payment."))
    return frappe._dict(rows[0])


def _get_loyalty_context(customer, company):
    result = frappe._dict(
        {
            "program": "",
            "available_points": 0,
            "conversion_factor": 0,
            "available_amount": 0,
            "expense_account": "",
            "cost_center": "",
        }
    )

    if not customer or not frappe.db.exists("DocType", "Loyalty Point Entry"):
        return result

    # The configured default POS customer represents anonymous walk-in sales.
    # Loyalty belongs to identified customers only.
    if _is_default_pos_customer(customer):
        return result

    loyalty_program = ""
    if _has_field("Customer", "loyalty_program"):
        loyalty_program = frappe.db.get_value("Customer", customer, "loyalty_program") or ""

    if not loyalty_program:
        return result

    points = flt(
        frappe.db.sql(
            """
            SELECT COALESCE(SUM(loyalty_points), 0)
            FROM `tabLoyalty Point Entry`
            WHERE customer = %(customer)s
              AND (%(company)s = '' OR company = %(company)s)
              AND (expiry_date IS NULL OR expiry_date >= CURDATE())
            """,
            {"customer": customer, "company": company or ""},
        )[0][0]
    )

    factor = 0
    try:
        from erpnext.accounts.doctype.loyalty_program.loyalty_program import (
            get_redeemption_factor,
        )

        factor = flt(
            get_redeemption_factor(
                loyalty_program=loyalty_program,
                customer=customer,
            )
        )
    except Exception:
        for fieldname in ["conversion_factor", "redemption_factor"]:
            if _has_field("Loyalty Program", fieldname):
                factor = flt(
                    frappe.db.get_value("Loyalty Program", loyalty_program, fieldname)
                    or 0
                )
                if factor:
                    break

    expense_account = ""
    cost_center = ""
    if _has_field("Loyalty Program", "expense_account"):
        expense_account = (
            frappe.db.get_value("Loyalty Program", loyalty_program, "expense_account")
            or ""
        )
    if _has_field("Loyalty Program", "cost_center"):
        cost_center = (
            frappe.db.get_value("Loyalty Program", loyalty_program, "cost_center")
            or ""
        )

    # Use the Company's Default Cost Center when the Loyalty Program
    # does not have a dedicated Redemption Cost Center.
    if not cost_center:
        cost_center = _company_cost_center(company)

    result.update(
        {
            "program": loyalty_program,
            "available_points": points,
            "conversion_factor": factor,
            "available_amount": flt(points * factor, 6),
            "expense_account": expense_account,
            "cost_center": cost_center,
        }
    )
    return result


def _get_customer_advances(customer, company, limit=50):
    if not customer:
        return []

    return frappe.db.sql(
        """
        SELECT
            pe.name,
            pe.posting_date,
            pe.unallocated_amount AS available_amount,
            pe.paid_amount,
            pe.mode_of_payment,
            pe.remarks
        FROM `tabPayment Entry` pe
        WHERE pe.docstatus = 1
          AND pe.party_type = 'Customer'
          AND pe.party = %(customer)s
          AND pe.payment_type = 'Receive'
          AND pe.company = %(company)s
          AND pe.unallocated_amount > 0
        ORDER BY pe.posting_date ASC, pe.creation ASC
        LIMIT %(limit)s
        """,
        {"customer": customer, "company": company, "limit": _safe_limit(limit, 50, 200)},
        as_dict=True,
    )


def _get_customer_credits(customer, company, limit=50):
    if not customer:
        return []

    return frappe.db.sql(
        """
        SELECT
            si.name,
            si.posting_date,
            ABS(si.outstanding_amount) AS available_amount,
            si.grand_total,
            si.remarks
        FROM `tabSales Invoice` si
        WHERE si.docstatus = 1
          AND si.is_return = 1
          AND si.customer = %(customer)s
          AND si.company = %(company)s
          AND si.outstanding_amount < 0
        ORDER BY si.posting_date ASC, si.creation ASC
        LIMIT %(limit)s
        """,
        {"customer": customer, "company": company, "limit": _safe_limit(limit, 50, 200)},
        as_dict=True,
    )


def _append_advance(doc, allocation):
    allocation = frappe._dict(allocation or {})
    reference_type = allocation.get("reference_type")
    reference_name = allocation.get("reference_name")
    allocated_amount = flt(allocation.get("allocated_amount"))

    if not reference_type or not reference_name or allocated_amount <= 0:
        return

    if reference_type == "Payment Entry":
        source = frappe.db.get_value(
            "Payment Entry",
            reference_name,
            ["unallocated_amount", "paid_amount", "remarks", "docstatus", "party"],
            as_dict=True,
        )
        if not source or source.docstatus != 1 or source.party != doc.customer:
            frappe.throw(_("Invalid Payment Entry advance {0}.").format(reference_name))
        available_amount = flt(source.unallocated_amount)
        remarks = source.remarks or ""

        # IMPORTANT:
        # ERPNext validates the value pulled into Sales Invoice Advance against
        # the Payment Entry's CURRENT unallocated_amount.  Using paid_amount
        # here fails as soon as the same Payment Entry was partially consumed
        # before (for example: paid 1000, remaining unallocated 800).
        # The advance row must therefore carry the current available balance.
        advance_amount = available_amount
    elif reference_type == "Sales Invoice":
        source = frappe.db.get_value(
            "Sales Invoice",
            reference_name,
            ["outstanding_amount", "grand_total", "remarks", "docstatus", "customer", "is_return"],
            as_dict=True,
        )
        if (
            not source
            or source.docstatus != 1
            or source.customer != doc.customer
            or not cint(source.is_return)
        ):
            frappe.throw(_("Invalid Customer Credit {0}.").format(reference_name))
        available_amount = abs(flt(source.outstanding_amount))
        remarks = source.remarks or ""
        advance_amount = abs(flt(source.grand_total or available_amount))
    else:
        frappe.throw(_("Unsupported advance reference type {0}.").format(reference_type))

    if allocated_amount - available_amount > 1e-9:
        frappe.throw(
            _("Allocated amount exceeds the available amount for {0}.").format(reference_name)
        )

    row = doc.append("advances", {})
    row.reference_type = reference_type
    row.reference_name = reference_name
    row.remarks = remarks
    row.advance_amount = advance_amount
    row.allocated_amount = allocated_amount
    row.ref_exchange_rate = 1


def _apply_native_payment_entry_advances(doc, allocations):
    """Attach selected Payment Entry advances using ERPNext's own fetch logic.

    This intentionally avoids constructing Sales Invoice Advance rows by hand.
    ERPNext fills reference_row, account, exchange rate and the exact fresh
    advance_amount that its submit-time validation expects.
    """
    allocations = [frappe._dict(row or {}) for row in (allocations or [])]
    allocations = [
        row for row in allocations
        if row.get("reference_type") == "Payment Entry"
        and row.get("reference_name")
        and flt(row.get("allocated_amount")) > 0
    ]

    if not allocations:
        doc.set("advances", [])
        return

    # Fetch the same rows ERPNext itself shows through "Get Advances Received".
    doc.set("advances", [])
    doc.set_advances()
    fetched_rows = list(doc.get("advances") or [])

    selected_rows = []
    used_row_names = set()

    for requested in allocations:
        reference_name = requested.get("reference_name")
        requested_amount = flt(requested.get("allocated_amount"), 6)
        requested_reference_row = requested.get("reference_row") or ""

        candidates = [
            row for row in fetched_rows
            if row.reference_type == "Payment Entry"
            and row.reference_name == reference_name
            and row.name not in used_row_names
        ]

        # Prefer an exact Payment Entry Reference row when the client supplied it.
        if requested_reference_row:
            exact = [row for row in candidates if (row.reference_row or "") == requested_reference_row]
            if exact:
                candidates = exact
        else:
            # Add Balance entries are normally unallocated Payment Entries, so
            # prefer the native row with an empty reference_row.
            unallocated = [row for row in candidates if not row.reference_row]
            if unallocated:
                candidates = unallocated

        if not candidates:
            frappe.throw(
                _("Advance {0} is no longer available for this customer. Reopen Payment and select it again.").format(
                    reference_name
                )
            )

        row = candidates[0]
        available_amount = flt(row.advance_amount, 6)
        if requested_amount - available_amount > 1e-9:
            frappe.throw(
                _("Advance {0} changed. Available now: {1}, requested: {2}. Reopen Payment and try again.").format(
                    reference_name,
                    available_amount,
                    requested_amount,
                )
            )

        row.allocated_amount = requested_amount
        selected_rows.append(row)
        used_row_names.add(row.name)

    doc.set("advances", selected_rows)
    doc.set_advance_gain_or_loss()


# =====================================================
# Settings / searches
# =====================================================


@frappe.whitelist()
def get_settings(branch=None, cash_drawer=None):
    pos_shift_posting.require_operator()
    settings = _get_settings()
    company = _company()
    canonical = _canonical_pos_context(company=company, branch=branch)
    shift_context = pos_shift_posting.get_context(company, canonical.branch, canonical.warehouse, cash_drawer)

    return {
        "branch": canonical.branch,
        "default_warehouse": canonical.warehouse,
        "default_price_list": settings.get("default_price_list") or "",
        "default_customer": settings.get("default_customer") or "",
        "search_limit": _safe_limit(settings.get("search_limit"), 20, 100),
        "enable_fuzzy_search": cint(settings.get("enable_fuzzy_search")),
        "auto_batch_selection": cint(settings.get("auto_batch_selection", 1)),
        "auto_focus_search": cint(settings.get("auto_focus_search", 1)),
        "default_mode_of_payment": settings.get("default_mode_of_payment") or "Cash",
        "company": company,
        **shift_context,
        "default_cost_center": _company_cost_center(company),
        "quick_cash_default": cint(settings.get("quick_cash_default", 1)) if settings.get("quick_cash_default") is not None else 1,
        "delivery_fee_item": settings.get("delivery_fee_item") or "",
        "can_direct_standalone_refund": _user_is_manager(),
        "default_print_format": settings.get("default_print_format") or "",
        "auto_print_after_submit": cint(settings.get("auto_print_after_submit")),
        "default_print_copies": max(1, cint(settings.get("default_print_copies")) or 1),
        "enable_reprint": cint(settings.get("enable_reprint", 1)) if settings.get("enable_reprint") is not None else 1,
        "receipt_paper_width": settings.get("receipt_paper_width") or "80 mm",
    }

def _source_search_result(match, warehouse):
    item = _item_context(match.item_code, warehouse)
    result = frappe._dict(
        {
            "name": item.name,
            "item_code": item.item_code,
            "item_name": item.item_name,
            "item_name_ar": item.get("custom_item_name_ar") or "",
            "search_keywords": item.get("custom_search_keywords") or "",
            "image": item.image,
            "stock_uom": item.stock_uom,
            "has_batch_no": cint(item.has_batch_no),
            "customer_price": flt(item.get("custom_customer_price")),
            "item_origin": item.get("custom_item_origin") or "",
            "pack_size": flt(item.get("custom_pack_size") or 1) or 1,
            "box_only": cint(item.get("custom_box_only")),
            "actual_qty": flt(item.actual_qty),
            "ingredient_summary": item.get("ingredient_summary") or "",
            "matched_source_type": match.source_type,
            "matched_source_name": match.source_name,
            "matched_source_mode": "manual",
            "exact_source_match": cint(match.exact),
        }
    )

    if match.source_type == "batch":
        source = next(
            (
                batch
                for batch in (item.batches or [])
                if batch.name == match.source_name
            ),
            None,
        )
        if not source or flt(source.qty) <= 0:
            return None
        result.matched_batch_no = source.name
        result.source_qty = flt(source.qty)
        result.source_expiry_date = source.expiry_date
        result.customer_price = flt(source.customer_price)
        result.source_label = _("Batch {0}").format(source.name)
    else:
        source = next(
            (
                lot
                for lot in (item.retail_lots or [])
                if lot.name == match.source_name
            ),
            None,
        )
        if not source or flt(source.available_qty) <= 0:
            return None
        result.matched_retail_price_lot = source.name
        result.source_qty = flt(source.available_qty)
        result.source_expiry_date = source.expiry_date
        result.customer_price = flt(source.retail_price)
        result.source_label = _("Price Lot {0}").format(source.name)

    return result


def search_items_for_warehouse(txt="", warehouse=None, *, limit=None, stock_only=False):
    """Shared Pharmacy item search engine.

    This is the canonical matching/ranking implementation used by Pharmacy POS
    and Inventory Count. Callers are responsible for validating the warehouse
    operational context before invoking this helper.
    """
    raw = (txt or "").strip()
    if not raw:
        return []

    settings = _get_settings()
    warehouse = (warehouse or "").strip()
    limit = _safe_limit(limit or settings.get("search_limit"), 20, 100)

    source_rows = []
    for match in find_source_matches(raw, warehouse, limit):
        try:
            source_row = _source_search_result(match, warehouse)
        except Exception:
            source_row = None
        if source_row:
            source_rows.append(source_row)

    item_rows = _search_item_master(raw, warehouse=warehouse, limit=limit, stock_only=stock_only)
    combined = []
    seen = set()
    for row in source_rows + item_rows:
        if stock_only and not cint(row.get("is_stock_item", 1)):
            continue
        key = (
            row.get("item_code") or row.get("name"),
            row.get("matched_source_type") or "item",
            row.get("matched_source_name") or "",
        )
        if key in seen:
            continue
        seen.add(key)
        combined.append(row)
        if len(combined) >= limit:
            break
    return combined


def search_readable_item_master(txt, *, names=None, limit=15):
    """Reuse POS matching over readable Item records, with no stock or pricing reads."""
    if names is not None and not names:
        return []
    filters = {"name": ["in", sorted(names)]} if names is not None else {}
    allowed = frappe.get_list("Item", filters=filters, pluck="name", limit_page_length=0)
    if not allowed:
        return []
    return [row for row in _search_item_master(txt, limit=limit, readable_items=tuple(allowed))
            if frappe.get_doc("Item", row.name).has_permission("read")]


def _search_item_master(txt, *, warehouse="", limit=20, stock_only=False, readable_items=None):
    raw, like_txt, compact_txt = _search_pattern(txt)
    catalog = readable_items is not None
    if not raw or (catalog and not compact_txt):
        return []
    # Subsequence matching is a fallback behind exact, prefix and substring hits.
    characters = [character for character in compact_txt if character.isalnum()]
    fuzzy = len(characters) >= 3 and any(character.isalpha() for character in characters)
    restricted_fields = catalog and frappe.session.user != "Administrator"
    permitted = set(get_permitted_fields("Item", permission_type="read")) if restricted_fields else None

    def item_field(fieldname):
        if (permitted is None or fieldname in permitted) and _has_field("Item", fieldname):
            return f"i.{fieldname}"
        return "''"

    code_sql = item_field("item_code")
    name_sql = item_field("item_name")
    arabic_sql = item_field("custom_item_name_ar")
    keywords_sql = item_field("custom_search_keywords")
    can_search_barcodes = True
    if restricted_fields:
        meta = frappe.get_meta("Item")
        barcode_table = meta.get_field("barcodes")
        can_search_barcodes = (
            barcode_table is not None
            and (not barcode_table.permlevel or barcode_table.permlevel in meta.get_permlevel_access("read"))
            and "barcode" in get_permitted_fields("Item Barcode", parenttype="Item", permission_type="read")
        )
    barcode_join = ("LEFT JOIN `tabItem Barcode` ib ON ib.parent = i.name "
                    "AND ib.parenttype = 'Item' AND ib.parentfield = 'barcodes'") if can_search_barcodes else ""
    barcode_sql = "ib.barcode" if can_search_barcodes else "''"
    customer_price_sql = "i.custom_customer_price" if _has_field("Item", "custom_customer_price") else "0"
    origin_sql = "i.custom_item_origin" if _has_field("Item", "custom_item_origin") else "''"
    pack_size_sql = "i.custom_pack_size" if _has_field("Item", "custom_pack_size") else "1"
    box_only_sql = "i.custom_box_only" if _has_field("Item", "custom_box_only") else "0"
    stock_filter_sql = "AND IFNULL(i.is_stock_item, 0) = 1" if stock_only else ""

    child_enabled = (
        not catalog and frappe.db.exists("DocType", "Item Active Ingredient")
        and _has_field("Item", "custom_active_ingredients")
        and _has_field("Item Active Ingredient", "active_ingredient")
    )
    if child_enabled:
        child_join = """
        LEFT JOIN `tabItem Active Ingredient` iai
            ON iai.parent = i.name
            AND iai.parenttype = 'Item'
            AND iai.parentfield = 'custom_active_ingredients'
        """
        if frappe.db.exists("DocType", "Active Ingredient"):
            master_join = "LEFT JOIN `tabActive Ingredient` ai ON ai.name = iai.active_ingredient"
            ingredient_name_sql = (
                "COALESCE(NULLIF(ai.ingredient_name, ''), iai.active_ingredient)"
                if _has_field("Active Ingredient", "ingredient_name")
                else "iai.active_ingredient"
            )
        else:
            master_join = ""
            ingredient_name_sql = "iai.active_ingredient"
        strength_sql = "iai.strength" if _has_field("Item Active Ingredient", "strength") else "0"
        uom_sql = "iai.strength_uom" if _has_field("Item Active Ingredient", "strength_uom") else "''"
        ingredient_search_sql = f"""
            OR IFNULL(iai.active_ingredient, '') LIKE %(like_txt)s
            OR IFNULL({ingredient_name_sql}, '') LIKE %(like_txt)s
            OR REPLACE(REPLACE(LOWER(IFNULL({ingredient_name_sql}, '')), ' ', ''), '-', '') LIKE %(compact_like)s
        """
        ingredient_summary_sql = f"""
            GROUP_CONCAT(
                DISTINCT CONCAT(
                    {ingredient_name_sql},
                    CASE WHEN IFNULL({strength_sql}, 0) > 0
                        THEN CONCAT(' ', CAST({strength_sql} AS CHAR),
                            CASE WHEN IFNULL({uom_sql}, '') != '' THEN CONCAT(' ', {uom_sql}) ELSE '' END)
                        ELSE ''
                    END
                )
                ORDER BY iai.idx SEPARATOR ' + '
            )
        """
    else:
        child_join = master_join = ingredient_search_sql = ""
        ingredient_summary_sql = "''"

    regular_match = f"""
        i.name LIKE %(like_txt)s OR {code_sql} LIKE %(like_txt)s
        OR IFNULL({name_sql}, '') LIKE %(like_txt)s
        OR IFNULL({arabic_sql}, '') LIKE %(like_txt)s
        OR IFNULL({keywords_sql}, '') LIKE %(like_txt)s
        OR IFNULL({barcode_sql}, '') LIKE %(like_txt)s
        OR REPLACE(REPLACE(LOWER(IFNULL({name_sql}, '')), ' ', ''), '-', '') LIKE %(compact_like)s
        OR REPLACE(REPLACE(LOWER(IFNULL({arabic_sql}, '')), ' ', ''), '-', '') LIKE %(compact_like)s
        {ingredient_search_sql}
    """
    where = "i.name IN %(readable_items)s" if catalog else "IFNULL(i.disabled, 0) = 0 AND IFNULL(i.is_sales_item, 1) = 1"
    pos_fields = "" if catalog else f"""
        , {keywords_sql} AS search_keywords, i.image, i.stock_uom, i.has_batch_no, i.is_stock_item,
        {customer_price_sql} AS customer_price, {origin_sql} AS item_origin,
        {pack_size_sql} AS pack_size, {box_only_sql} AS box_only,
        COALESCE((SELECT SUM(bin.actual_qty) FROM `tabBin` bin WHERE bin.item_code = i.name
            AND (%(warehouse)s = '' OR bin.warehouse = %(warehouse)s)), 0) AS actual_qty,
        MAX({barcode_sql}) AS barcode, {ingredient_summary_sql} AS ingredient_summary
    """
    return frappe.db.sql(
        f"""
        SELECT
            i.name,
            {code_sql} AS item_code,
            {name_sql} AS item_name,
            {arabic_sql} AS item_name_ar
            {pos_fields}
        FROM `tabItem` i
        {barcode_join}
        {child_join}
        {master_join}
        WHERE {where}
          {stock_filter_sql}
          AND (
              {regular_match}
              OR (%(fuzzy)s AND (i.name LIKE %(subsequence)s OR {code_sql} LIKE %(subsequence)s
                  OR {name_sql} LIKE %(subsequence)s OR {arabic_sql} LIKE %(subsequence)s))
          )
        GROUP BY i.name
        ORDER BY
            MIN(CASE WHEN {barcode_sql} = %(raw)s THEN 0 ELSE 1 END),
            CASE WHEN {code_sql} = %(raw)s THEN 0 ELSE 1 END,
            CASE WHEN LOWER({name_sql}) = LOWER(%(raw)s) THEN 0 ELSE 1 END,
            CASE WHEN LOWER(IFNULL({arabic_sql}, '')) = LOWER(%(raw)s) THEN 0 ELSE 1 END,
            CASE WHEN {code_sql} LIKE %(starts)s THEN 0 ELSE 1 END,
            CASE WHEN {name_sql} LIKE %(starts)s THEN 0 ELSE 1 END,
            MAX(CASE WHEN {regular_match} THEN 1 ELSE 0 END) DESC,
            {name_sql} ASC,
            i.name ASC
        {'LIMIT %(limit)s' if limit is not None else ''}
        """,
        {
            "raw": raw,
            "like_txt": like_txt,
            "compact_like": f"%{compact_txt}%",
            "starts": f"{raw}%",
            "warehouse": warehouse,
            "limit": limit,
            "readable_items": readable_items,
            "fuzzy": fuzzy,
            "subsequence": "%" + "%".join(characters) + "%",
        },
        as_dict=True,
    )

@frappe.whitelist()
def search_items(txt="", warehouse=None, branch=None):
    canonical = _canonical_pos_context(branch=branch, submitted_warehouse=warehouse)
    return search_items_for_warehouse(txt, canonical.warehouse)


@frappe.whitelist()
def get_item(item_code, warehouse=None, branch=None):
    if not item_code:
        return None

    settings = _get_settings()
    canonical = _canonical_pos_context(branch=branch, submitted_warehouse=warehouse)
    warehouse = canonical.warehouse
    return _item_context(item_code, warehouse)


@frappe.whitelist()
def search_customer(txt=""):
    """Normal customers only. Search by code, name, mobile, or ERPNext ID."""
    txt = (txt or "").strip()
    settings = _get_settings()
    limit = _safe_limit(settings.get("search_limit"), 20, 100)
    code_select = "c.custom_customer_code" if _has_field("Customer", "custom_customer_code") else "''"
    code_search = "OR IFNULL(c.custom_customer_code, '') LIKE %(like_txt)s" if _has_field("Customer", "custom_customer_code") else ""

    return frappe.db.sql(
        f"""
        SELECT
            c.name,
            c.customer_name,
            c.mobile_no,
            c.customer_type,
            {code_select} AS custom_customer_code
        FROM `tabCustomer` c
        WHERE IFNULL(c.disabled, 0) = 0
          AND (
              %(txt)s = ''
              OR c.name LIKE %(like_txt)s
              OR IFNULL(c.customer_name, '') LIKE %(like_txt)s
              OR IFNULL(c.mobile_no, '') LIKE %(like_txt)s
              {code_search}
          )
          AND NOT EXISTS (
              SELECT 1 FROM `tabPharmacy Contract` pc WHERE pc.customer = c.name
          )
          AND NOT EXISTS (
              SELECT 1 FROM `tabContract Beneficiary` cb WHERE cb.customer = c.name
          )
        ORDER BY
            CASE WHEN {code_select} = %(txt)s THEN 0 ELSE 1 END,
            CASE WHEN c.mobile_no = %(txt)s THEN 0 ELSE 1 END,
            CASE WHEN c.name = %(txt)s THEN 0 ELSE 1 END,
            CASE WHEN %(txt)s = '' THEN c.modified END DESC,
            c.customer_name ASC,
            c.name ASC
        LIMIT %(limit)s
        """,
        {"txt": txt, "like_txt": f"%{txt}%", "limit": limit},
        as_dict=True,
    )


@frappe.whitelist()
def get_customer_by_code(customer_code):
    raw_code = (customer_code or "").strip()
    normalized_code = _normalize_customer_code(raw_code)
    if not raw_code or not _has_field("Customer", "custom_customer_code"):
        return None

    customer = frappe.db.get_value(
        "Customer",
        {
            "custom_customer_code": ["in", list(dict.fromkeys([raw_code, normalized_code]))],
            "disabled": 0,
        },
        "name",
    )
    return _customer_result(customer)


@frappe.whitelist()
def ensure_customer_code(customer):
    if not customer:
        return None
    return {"customer": customer, "customer_code": _ensure_customer_code(customer)}


@frappe.whitelist()
def create_pos_customer(data):
    _assert_pos_customer_create_permission()
    if isinstance(data, str):
        data = json.loads(data)
    data = frappe._dict(data or {})

    customer_name = (data.get("customer_name") or "").strip()
    mobile_no = (data.get("mobile_no") or "").strip()
    if not customer_name:
        frappe.throw(_("Customer Name is required."))
    if not mobile_no:
        frappe.throw(_("Mobile Number is required to prevent duplicate customers."))

    existing = frappe.db.get_value("Customer", {"mobile_no": mobile_no, "disabled": 0}, "name")
    created = 0
    if existing:
        customer_name_id = existing
    else:
        customer = frappe.new_doc("Customer")
        customer.customer_name = customer_name
        customer.customer_type = "Individual"
        customer.mobile_no = mobile_no

        selling_settings = frappe.get_cached_doc("Selling Settings")
        if _has_field("Customer", "customer_group") and selling_settings.get("customer_group"):
            customer.customer_group = selling_settings.get("customer_group")
        if _has_field("Customer", "territory") and selling_settings.get("territory"):
            customer.territory = selling_settings.get("territory")

        customer.insert(ignore_permissions=True)
        customer_name_id = customer.name
        created = 1

    customer_code = _ensure_customer_code(customer_name_id)
    address_name = None
    if data.get("address_line1"):
        address_name = _create_customer_address(customer_name_id, data)

    return {
        "success": True,
        "created": created,
        "customer": _customer_result(customer_name_id),
        "customer_code": customer_code,
        "address": address_name,
        "addresses": get_customer_addresses(customer_name_id),
    }


@frappe.whitelist()
def add_pos_customer_address(data):
    _assert_pos_customer_create_permission()
    if isinstance(data, str):
        data = json.loads(data)
    data = frappe._dict(data or {})
    customer = data.get("customer")
    if not customer or not frappe.db.exists("Customer", customer):
        frappe.throw(_("Select a valid Customer."))
    address_name = _create_customer_address(customer, data)
    if not address_name:
        frappe.throw(_("Address Line 1 is required."))
    return {
        "success": True,
        "address": address_name,
        "addresses": get_customer_addresses(customer),
    }

@frappe.whitelist()
def search_delivery_employees(txt=""):
    txt = (txt or "").strip()
    limit = _safe_limit(_get_settings().get("search_limit"), 20, 100)

    return frappe.db.sql(
        """
        SELECT
            e.name,
            e.employee_name,
            e.cell_number,
            e.user_id
        FROM `tabEmployee` e
        WHERE e.status = 'Active'
          AND (
              %(txt)s = ''
              OR e.name LIKE %(like_txt)s
              OR IFNULL(e.employee_name, '') LIKE %(like_txt)s
              OR IFNULL(e.cell_number, '') LIKE %(like_txt)s
          )
        ORDER BY e.employee_name ASC, e.name ASC
        LIMIT %(limit)s
        """,
        {"txt": txt, "like_txt": f"%{txt}%", "limit": limit},
        as_dict=True,
    )


@frappe.whitelist()
def search_contracts(txt=""):
    txt = (txt or "").strip()
    limit = _safe_limit(_get_settings().get("search_limit"), 20, 100)
    contract_name_sql = (
        "pc.`contract_name`" if _has_field("Pharmacy Contract", "contract_name") else "''"
    )

    return frappe.db.sql(
        f"""
        SELECT
            pc.name,
            {contract_name_sql} AS contract_name,
            pc.customer,
            c.customer_name,
            pc.billing_type
        FROM `tabPharmacy Contract` pc
        LEFT JOIN `tabCustomer` c ON c.name = pc.customer
        WHERE IFNULL(pc.is_active, 0) = 1
          AND (
              %(txt)s = ''
              OR pc.name LIKE %(like_txt)s
              OR IFNULL({contract_name_sql}, '') LIKE %(like_txt)s
              OR IFNULL(pc.customer, '') LIKE %(like_txt)s
              OR IFNULL(c.customer_name, '') LIKE %(like_txt)s
          )
        ORDER BY COALESCE(NULLIF({contract_name_sql}, ''), c.customer_name, pc.name)
        LIMIT %(limit)s
        """,
        {"txt": txt, "like_txt": f"%{txt}%", "limit": limit},
        as_dict=True,
    )


@frappe.whitelist()
def search_beneficiaries(txt="", pharmacy_contract=None):
    txt = (txt or "").strip()
    pharmacy_contract = pharmacy_contract or ""
    limit = _safe_limit(_get_settings().get("search_limit"), 20, 100)
    card_sql = (
        "cb.`card_number`" if _has_field("Contract Beneficiary", "card_number") else "''"
    )
    external_sql = (
        "cb.`external_id`" if _has_field("Contract Beneficiary", "external_id") else "''"
    )

    return frappe.db.sql(
        f"""
        SELECT
            cb.name,
            cb.customer,
            c.customer_name,
            cb.employee_code,
            cb.pharmacy_contract,
            {card_sql} AS card_number,
            {external_sql} AS external_id,
            cb.expiry_date
        FROM `tabContract Beneficiary` cb
        LEFT JOIN `tabCustomer` c ON c.name = cb.customer
        WHERE IFNULL(cb.is_active, 0) = 1
          AND (%(pharmacy_contract)s = '' OR cb.pharmacy_contract = %(pharmacy_contract)s)
          AND (cb.expiry_date IS NULL OR cb.expiry_date >= CURDATE())
          AND (
              %(txt)s = ''
              OR cb.name LIKE %(like_txt)s
              OR IFNULL(c.customer_name, '') LIKE %(like_txt)s
              OR IFNULL(cb.customer, '') LIKE %(like_txt)s
              OR IFNULL(cb.employee_code, '') LIKE %(like_txt)s
              OR IFNULL({card_sql}, '') LIKE %(like_txt)s
              OR IFNULL({external_sql}, '') LIKE %(like_txt)s
          )
        ORDER BY c.customer_name ASC, cb.employee_code ASC, cb.name ASC
        LIMIT %(limit)s
        """,
        {
            "txt": txt,
            "like_txt": f"%{txt}%",
            "pharmacy_contract": pharmacy_contract,
            "limit": limit,
        },
        as_dict=True,
    )


@frappe.whitelist()
def get_contract_details(pharmacy_contract):
    if not pharmacy_contract:
        return None

    doc = frappe.get_doc("Pharmacy Contract", pharmacy_contract)
    customer_name = (
        frappe.db.get_value("Customer", doc.get("customer"), "customer_name")
        if doc.get("customer")
        else ""
    )
    return {
        "name": doc.name,
        "contract_name": doc.get("contract_name") or doc.name,
        "customer": doc.get("customer"),
        "customer_name": customer_name,
        "billing_type": doc.get("billing_type"),
        "need_prescription": cint(doc.get("need_prescription")),
        "require_employee_code": cint(doc.get("require_employee_code")),
        "is_active": cint(doc.get("is_active")),
        "discounts": _contract_discount_map(doc),
    }


@frappe.whitelist()
def get_beneficiary_details(beneficiary):
    if not beneficiary:
        return None

    fields = [
        "name",
        "customer",
        "pharmacy_contract",
        "employee_code",
        "is_active",
        "expiry_date",
    ]
    for fieldname in ["card_number", "external_id"]:
        if _has_field("Contract Beneficiary", fieldname):
            fields.append(fieldname)

    data = frappe.db.get_value("Contract Beneficiary", beneficiary, fields, as_dict=True)
    if not data:
        return None

    data.customer_name = (
        frappe.db.get_value("Customer", data.customer, "customer_name") if data.customer else ""
    )
    data.mobile_no = (
        frappe.db.get_value("Customer", data.customer, "mobile_no") if data.customer else ""
    )
    return data


@frappe.whitelist()
def get_customer_addresses(customer):
    if not customer:
        return []

    zone_field = _has_field("Address", "custom_delivery_zone")
    zone_exists = frappe.db.exists("DocType", "Delivery Zone")
    zone_select = "a.custom_delivery_zone AS delivery_zone" if zone_field else "'' AS delivery_zone"
    zone_join = "LEFT JOIN `tabDelivery Zone` dz ON dz.name = a.custom_delivery_zone" if zone_field and zone_exists else ""

    def zone_col(fieldname, alias, default="NULL"):
        if zone_field and zone_exists and _has_field("Delivery Zone", fieldname):
            return f"dz.{fieldname} AS {alias}"
        return f"{default} AS {alias}"

    return frappe.db.sql(
        f"""
        SELECT
            a.name,
            a.address_title,
            a.address_type,
            a.address_line1,
            a.address_line2,
            a.city,
            a.state,
            a.pincode,
            a.phone,
            a.is_primary_address,
            a.is_shipping_address,
            {zone_select},
            {zone_col('zone_name', 'zone_name', "''")},
            {zone_col('zone_name_ar', 'zone_name_ar', "''")},
            {zone_col('is_active', 'zone_is_active', '1')},
            {zone_col('warehouse', 'zone_warehouse', "''")},
            {zone_col('delivery_fee', 'delivery_fee', '0')},
            {zone_col('small_order_threshold', 'small_order_threshold', '0')},
            {zone_col('small_order_delivery_fee', 'small_order_delivery_fee', '0')},
            {zone_col('minimum_order_amount', 'minimum_order_amount', '0')},
            {zone_col('free_delivery_above', 'free_delivery_above', '0')},
            {zone_col('estimated_time_mins', 'estimated_time_mins', '0')}
        FROM `tabAddress` a
        INNER JOIN `tabDynamic Link` dl
            ON dl.parent = a.name
            AND dl.parenttype = 'Address'
            AND dl.link_doctype = 'Customer'
            AND dl.link_name = %(customer)s
        {zone_join}
        WHERE IFNULL(a.disabled, 0) = 0
        ORDER BY a.is_shipping_address DESC, a.is_primary_address DESC, a.address_title ASC
        """,
        {"customer": customer},
        as_dict=True,
    )


@frappe.whitelist()
def get_delivery_zone_details(delivery_zone):
    return _delivery_zone_data(delivery_zone)

# Submitted invoices must resolve to the same company, branch and canonical POS
# warehouse. Legacy invoices may have no branch or header warehouse.
_POS_HISTORY_SCOPE = """
    si.company = %(company)s
    AND COALESCE(NULLIF(si.custom_pharmacy_branch, ''), %(branch)s) = %(branch)s
    AND (
        si.set_warehouse = %(warehouse)s
        OR (COALESCE(si.set_warehouse, '') = '' AND EXISTS (
            SELECT 1 FROM `tabSales Invoice Item` i
            WHERE i.parent = si.name AND i.warehouse = %(warehouse)s
        ))
    )
    AND NOT EXISTS (
        SELECT 1 FROM `tabSales Invoice Item` i
        WHERE i.parent = si.name AND COALESCE(i.warehouse, '') NOT IN ('', %(warehouse)s)
    )
"""


def _history_scope(company, branch):
    pos_shift_posting.require_operator()
    scope = _canonical_pos_context(company, branch)
    pos_shift_posting._check_scope(scope.company, scope.branch, scope.warehouse)
    return scope


def _history_invoice(invoice, company, branch, customer=None):
    scope = _history_scope(company, branch)
    if customer:
        pos_shift_posting.validate_customer(customer)
    rows = frappe.db.sql(
        f"""
        SELECT si.customer FROM `tabSales Invoice` si
        WHERE si.name = %(invoice)s AND si.docstatus = 1
          AND (%(customer)s IS NULL OR si.customer = %(customer)s)
          AND {_POS_HISTORY_SCOPE}
        """,
        {**scope, "invoice": invoice, "customer": customer},
        as_dict=True,
    )
    if not rows:
        frappe.throw(_("This submitted invoice is outside your Pharmacy POS scope."), frappe.PermissionError)
    pos_shift_posting.validate_customer(rows[0].customer, require_enabled=False)
    return frappe.get_doc("Sales Invoice", invoice)


@frappe.whitelist(methods=["GET", "POST"])
def get_customer_history(customer, limit=10, company=None, branch=None):
    if not customer:
        return []
    scope = _history_scope(company, branch)
    pos_shift_posting.validate_customer(customer)
    return frappe.db.sql(
        f"""
        SELECT si.name, si.posting_date, si.posting_time, si.grand_total,
               si.outstanding_amount, si.status, si.is_return, si.custom_order_type
        FROM `tabSales Invoice` si
        WHERE si.customer = %(customer)s AND si.docstatus = 1 AND {_POS_HISTORY_SCOPE}
        ORDER BY si.posting_date DESC, si.posting_time DESC, si.creation DESC, si.name DESC
        LIMIT %(limit)s
        """,
        {**scope, "customer": customer, "limit": _safe_limit(limit, 20, 100)},
        as_dict=True,
    )


@frappe.whitelist(methods=["GET", "POST"])
def get_invoice_history_details(invoice, customer, company=None, branch=None):
    if not customer:
        frappe.throw(_("Select a customer first."))
    doc = _history_invoice(invoice, company, branch, customer)

    rows = []
    delivery_fee_item = _get_settings().get("delivery_fee_item") or ""
    for item in doc.items:
        if delivery_fee_item and item.item_code == delivery_fee_item:
            continue
        pack_size = flt(item.get("custom_pack_size") or 0)
        if not pack_size:
            pack_size = flt(
                frappe.db.get_value("Item", item.item_code, "custom_pack_size")
                if _has_field("Item", "custom_pack_size")
                else 1
            ) or 1
        box_qty = flt(item.get("custom_box_qty") or 0)
        unit_qty = flt(item.get("custom_unit_qty") or 0)
        if not box_qty and not unit_qty:
            absolute_qty = abs(flt(item.qty))
            box_qty = int(absolute_qty)
            unit_qty = flt((absolute_qty - box_qty) * pack_size, 6)

        returned_qty = abs(
            flt(
                frappe.db.sql(
                    """
                    SELECT COALESCE(SUM(ABS(rii.qty)), 0)
                    FROM `tabSales Invoice Item` rii
                    INNER JOIN `tabSales Invoice` ri ON ri.name = rii.parent
                    WHERE ri.docstatus = 1
                      AND ri.is_return = 1
                      AND ri.return_against = %(invoice)s
                      AND rii.sales_invoice_item = %(source_item)s
                    """,
                    {"invoice": doc.name, "source_item": item.name},
                )[0][0]
            )
        )
        rows.append(
            {
                "source_item": item.name,
                "item_code": item.item_code,
                "item_name": item.item_name,
                "batch_no": item.batch_no or "",
                "qty": flt(item.qty),
                "box_qty": box_qty,
                "unit_qty": unit_qty,
                "pack_size": pack_size,
                "rate": flt(item.rate),
                "discount_percentage": flt(item.discount_percentage),
                "amount": flt(item.amount),
                "returned_qty": returned_qty,
            }
        )

    return {
        "name": doc.name,
        "posting_date": doc.posting_date,
        "customer": doc.customer,
        "customer_name": doc.customer_name,
        "grand_total": doc.grand_total,
        "outstanding_amount": doc.outstanding_amount,
        "status": doc.status,
        "is_return": cint(doc.is_return),
        "delivery_zone": doc.get("custom_delivery_zone") or "",
        "delivery_fee": flt(doc.get("custom_delivery_fee") or 0),
        "delivery_fee_rule": doc.get("custom_delivery_fee_rule") or "",
        "items": rows,
    }


@frappe.whitelist(methods=["GET"])
def get_pos_receipt(invoice, company=None, branch=None, trigger_print=0):
    doc = _history_invoice(invoice, company, branch)
    settings = _get_settings()
    html = frappe.render_template(
        "pharma_erp/templates/includes/pharmacy_pos_receipt.html",
        {
            "receipt": {
                "name": doc.name, "company": doc.company, "customer": doc.customer_name,
                "date": doc.posting_date, "currency": doc.currency, "is_return": cint(doc.is_return),
                "against": doc.return_against, "total": fmt_money(doc.grand_total, currency=doc.currency), "subtotal": fmt_money(doc.net_total, currency=doc.currency),
                "taxes": fmt_money(doc.total_taxes_and_charges, currency=doc.currency),
                "items": [
                    {"name": row.item_name, "qty": row.qty, "uom": row.uom,
                     "amount": fmt_money(row.amount, currency=doc.currency)}
                    for row in doc.items
                ],
                "payments": [
                    {"mode": row.mode_of_payment, "amount": fmt_money(row.amount, currency=doc.currency)} for row in doc.payments
                ],
            },
            "narrow": str(settings.get("receipt_paper_width") or "").startswith("58"),
            "trigger_print": cint(trigger_print) == 1,
        },
    )
    return Response(html, mimetype="text/html", headers={"Cache-Control": "private, no-store"})


@frappe.whitelist(methods=["GET"])
def get_pos_submission_result(operation_id):
    return pos_shift_posting.get_committed_sale(operation_id)


@frappe.whitelist()
def get_customer_purchased_items(customer, days=0, limit=200, company=None, branch=None):
    if not customer:
        return []
    scope = _history_scope(company, branch)
    pos_shift_posting.validate_customer(customer)
    days = cint(days)
    date_condition = ""
    values = {
        **scope,
        "customer": customer,
        "limit": _safe_limit(limit, 100, 500),
        "delivery_fee_item": _get_settings().get("delivery_fee_item") or "",
    }
    if days > 0:
        date_condition = "AND si.posting_date >= DATE_SUB(CURDATE(), INTERVAL %(days)s DAY)"
        values["days"] = days

    pack_sql = (
        "COALESCE(NULLIF(sii.custom_pack_size, 0), NULLIF(i.custom_pack_size, 0), 1)"
        if _has_field("Sales Invoice Item", "custom_pack_size") and _has_field("Item", "custom_pack_size")
        else ("COALESCE(NULLIF(i.custom_pack_size, 0), 1)" if _has_field("Item", "custom_pack_size") else "1")
    )

    rows = frappe.db.sql(
        f"""
        SELECT
            sii.item_code,
            MAX(sii.item_name) AS item_name,
            SUM(sii.qty) AS net_qty,
            MAX({pack_sql}) AS pack_size,
            COUNT(DISTINCT CASE WHEN si.is_return = 0 THEN si.name END) AS purchase_count,
            MAX(CASE WHEN si.is_return = 0 THEN si.posting_date END) AS last_purchase_date,
            CAST(SUBSTRING_INDEX(
                GROUP_CONCAT(
                    CASE WHEN si.is_return = 0 THEN sii.rate END
                    ORDER BY si.posting_date DESC, si.posting_time DESC, si.creation DESC
                    SEPARATOR ','
                ),
                ',',
                1
            ) AS DECIMAL(18, 6)) AS last_rate
        FROM `tabSales Invoice Item` sii
        INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
        LEFT JOIN `tabItem` i ON i.name = sii.item_code
        WHERE si.docstatus = 1
          AND si.customer = %(customer)s
          AND {_POS_HISTORY_SCOPE}
          AND (%(delivery_fee_item)s = '' OR sii.item_code != %(delivery_fee_item)s)
          {date_condition}
        GROUP BY sii.item_code
        HAVING SUM(sii.qty) > 0.000001
        ORDER BY last_purchase_date DESC, item_name ASC
        LIMIT %(limit)s
        """,
        values,
        as_dict=True,
    )
    return rows


@frappe.whitelist()
def get_item_movement(item_code, warehouse="", limit=20, offset=0, pos_branch=None):
    if not item_code:
        return None
    scope = _history_scope(None, pos_branch)
    if warehouse and warehouse != scope.warehouse:
        frappe.throw(_("Select the authorized POS warehouse."), frappe.PermissionError)
    warehouse = scope.warehouse
    can_read_cost = (
        frappe.has_permission("Purchase Receipt", "read")
        and frappe.has_permission("Stock Ledger Entry", "read")
    )
    valuation_fields = ", valuation_rate, stock_value_difference" if can_read_cost else ""
    limit = _safe_limit(limit, 20, 100)
    offset = max(0, cint(offset))
    availability = None
    if not offset and all(frappe.has_permission(doctype, "read") for doctype in ("Item", "Warehouse")):
        from pharma_erp.pharma_erp.unified_stock_availability import get_unified_stock_availability

        availability = get_unified_stock_availability(
            item_code=item_code, branch=scope.branch, operational_role="POS",
            warehouse=scope.warehouse, include_open_orders=True,
        )["quantities"]
    item = _item_context(item_code, warehouse or None)

    warehouses = frappe.get_all(
        "Bin",
        filters={"item_code": item_code, "warehouse": warehouse, "actual_qty": ("!=", 0)},
        fields=["warehouse", "actual_qty", "reserved_qty", "projected_qty"],
        order_by="actual_qty desc",
        limit=200,
    )
    batches = _get_available_batches(item_code, warehouse) if warehouse else []

    movements = frappe.db.sql(
        f"""
        SELECT
            name, posting_date, posting_time, voucher_type, voucher_no,
            warehouse, batch_no, actual_qty, qty_after_transaction{valuation_fields}
        FROM `tabStock Ledger Entry`
        WHERE item_code = %(item_code)s
          AND is_cancelled = 0
          AND (%(warehouse)s = '' OR warehouse = %(warehouse)s)
        ORDER BY posting_date DESC, posting_time DESC, creation DESC
        LIMIT %(offset)s, %(limit)s
        """,
        {"item_code": item_code, "warehouse": warehouse or "", "offset": offset, "limit": limit},
        as_dict=True,
    )

    customer_scope = pos_shift_posting.allowed_customers()
    for row in movements:
        row.party_type = ""
        row.party = ""
        row.party_name = ""
        row.description = row.voucher_type
        if row.voucher_type in ("Sales Invoice", "Delivery Note"):
            party = frappe.db.get_value(row.voucher_type, row.voucher_no, ["customer", "customer_name"], as_dict=True)
            if party and (not customer_scope or party.get("customer") in customer_scope):
                row.party_type = "Customer"
                row.party = party.get("customer")
                row.party_name = party.get("customer_name") or party.get("customer")
        elif can_read_cost and row.voucher_type in ("Purchase Receipt", "Purchase Invoice"):
            party = frappe.db.get_value(row.voucher_type, row.voucher_no, ["supplier", "supplier_name"], as_dict=True)
            if party:
                row.party_type = "Supplier"
                row.party = party.get("supplier")
                row.party_name = party.get("supplier_name") or party.get("supplier")
        elif row.voucher_type == "Stock Entry":
            purpose = frappe.db.get_value("Stock Entry", row.voucher_no, "stock_entry_type")
            row.description = purpose or "Stock Entry"

    last_purchase_rate = frappe.db.sql(
        """
        SELECT pri.rate
        FROM `tabPurchase Receipt Item` pri
        INNER JOIN `tabPurchase Receipt` pr ON pr.name = pri.parent
        WHERE pr.docstatus = 1 AND pri.item_code = %s
        ORDER BY pr.posting_date DESC, pr.posting_time DESC, pr.creation DESC
        LIMIT 1
        """,
        item_code,
    ) if can_read_cost else []
    last_sales_rate = frappe.db.sql(
        """
        SELECT sii.rate
        FROM `tabSales Invoice Item` sii
        INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
        WHERE si.docstatus = 1 AND si.is_return = 0 AND sii.item_code = %s
        ORDER BY si.posting_date DESC, si.posting_time DESC, si.creation DESC
        LIMIT 1
        """,
        item_code,
    )

    return {
        "item": item,
        "warehouses": warehouses,
        "availability": availability,
        "batches": batches,
        "movements": movements,
        "offset": offset,
        "has_more": 1 if len(movements) == limit else 0,
        "last_purchase_rate": flt(last_purchase_rate[0][0]) if last_purchase_rate else None,
        "last_sales_rate": flt(last_sales_rate[0][0]) if last_sales_rate else 0,
        "alternatives": _get_item_alternatives(item_code, warehouse, 20),
    }

@frappe.whitelist()
def get_payment_modes(company=None):
    company = _company(company)
    rows = frappe.get_all(
        "Mode of Payment",
        fields=["name", "type"],
        order_by="name asc",
        limit=200,
    )

    result = []
    for row in rows:
        account = _mode_of_payment_account(row.name, company)
        terminals = []
        if row.name == "Credit Card" and frappe.db.exists("DocType", "Card POS Terminal"):
            terminals = frappe.get_all("Card POS Terminal", filters={"company": company, "enabled": 1}, fields=["name", "terminal_name", "bank_label", "clearing_account"], order_by="bank_label asc, terminal_name asc", limit_page_length=100)
        result.append(
            {
                "name": row.name,
                "type": row.type,
                "account": account or "",
                "configured": 1 if account else 0,
                "terminals": terminals,
            }
        )
    return result


@frappe.whitelist(methods=["POST"])
def create_customer_balance(data):
    pos_shift_posting.require_operator()
    data = frappe._dict(frappe.parse_json(data))
    scope = _canonical_pos_context(_company(data.get("company")), data.get("branch"), data.get("warehouse"))
    return pos_shift_posting.run_posting(
        "balance", data, scope, lambda shift: _create_customer_balance(data, shift),
        reference_doctype="Payment Entry",
    )


def _create_customer_balance(data, shift):
    """Create an unallocated customer advance without creating an invoice."""
    if isinstance(data, str):
        data = json.loads(data)

    data = frappe._dict(data or {})
    customer = data.get("customer") or ""
    company = _company(data.get("company"))
    amount = flt(data.get("amount"), 6)
    mode = data.get("mode_of_payment") or ""

    pos_shift_posting.validate_customer(customer)
    if _is_default_pos_customer(customer):
        frappe.throw(
            _("Balance cannot be stored against the anonymous Cash Customer.")
        )
    if amount <= 0:
        frappe.throw(_("Balance amount must be greater than zero."))
    if not mode:
        frappe.throw(_("Mode of Payment is required."))

    allowed_roles = {
        "System Manager",
        "Sales Manager",
        "Accounts Manager",
        "Accounts User",
        "POS User",
        "Sales User",
    }
    if not allowed_roles.intersection(set(frappe.get_roles(frappe.session.user))):
        frappe.throw(_("You are not allowed to add customer balance from Pharmacy POS."))

    payment = frappe._dict(
        {
            "mode_of_payment": mode,
            "amount": amount,
            "reference_no": data.get("reference_no") or "",
            "card_pos_terminal": data.get("card_pos_terminal") or "",
            "remarks": data.get("remarks") or "",
        }
    )
    payment_entry = _create_customer_advance_payment(
        customer,
        company,
        payment,
        source_reference="",
        cost_center=_company_cost_center(company),
        shift=shift,
    )

    return {
        "success": True,
        "payment_entry": payment_entry,
        "customer": customer,
        "amount": amount,
    }


@frappe.whitelist()
def get_customer_payment_context(customer, company=None):
    company = _company(company)
    loyalty = _get_loyalty_context(customer, company)
    advances = _get_customer_advances(customer, company)
    credits = _get_customer_credits(customer, company)

    return {
        "loyalty": loyalty,
        "advances": advances,
        "credits": credits,
        "advance_total": flt(sum(flt(row.available_amount) for row in advances), 6),
        "credit_total": flt(sum(flt(row.available_amount) for row in credits), 6),
    }


@frappe.whitelist()
def search_held_invoices(limit=50):
    fields = ["name", "modified", "customer", "customer_name", "grand_total", "remarks"]
    if _has_field("Sales Invoice", "custom_order_type"):
        fields.append("custom_order_type")
    return frappe.get_all(
        "Sales Invoice",
        filters={
            "docstatus": 0,
            "owner": frappe.session.user,
            "remarks": ("like", "[PHARMACY_POS_HOLD]%"),
        },
        fields=fields,
        order_by="modified desc",
        limit=_safe_limit(limit, 50, 200),
    )


@frappe.whitelist()
def get_held_invoice(invoice):
    doc = frappe.get_doc("Sales Invoice", invoice)
    if doc.docstatus != 0 or doc.owner != frappe.session.user:
        frappe.throw(_("You cannot recall this invoice."))

    customer = frappe.db.get_value("Customer", doc.customer, ["name", "customer_name", "mobile_no"], as_dict=True)
    items_by_key = {}
    delivery_fee_item = _get_settings().get("delivery_fee_item") or ""
    for row in doc.items:
        if delivery_fee_item and row.item_code == delivery_fee_item:
            continue
        pack_size = flt(row.get("custom_pack_size") or 1) or 1
        box_qty = flt(row.get("custom_box_qty") or 0)
        unit_qty = flt(row.get("custom_unit_qty") or 0)
        if not box_qty and not unit_qty:
            box_qty = int(flt(row.qty))
            unit_qty = flt((flt(row.qty) - box_qty) * pack_size, 6)
        context = _item_context(row.item_code, row.warehouse or doc.set_warehouse)
        source_mode = str(row.get("custom_stock_source_mode") or "Auto").strip().lower()
        row_key = row.get("custom_pos_row_key") or row.name
        if row_key not in items_by_key:
            items_by_key[row_key] = {
                "row_key": row_key,
                "item_code": row.item_code,
                "item_name": row.item_name,
                "item_name_ar": context.get("custom_item_name_ar") or "",
                "ingredient_summary": context.get("ingredient_summary") or "",
                "image": context.get("image") or "",
                "stock_uom": row.stock_uom,
                "actual_qty": context.actual_qty,
                "has_batch_no": context.has_batch_no,
                "batches": context.batches,
                "retail_lots": context.get("retail_lots") or [],
                "stock_source_mode": source_mode,
                "batch_no": row.batch_no if source_mode == "manual" else "",
                "retail_price_lot": row.get(LOT_FIELD) if source_mode == "manual" else "",
                "pack_size": pack_size,
                "box_only": cint(context.get("custom_box_only")),
                "item_origin": context.get("custom_item_origin") or "",
                "general_customer_price": flt(context.get("custom_customer_price") or row.price_list_rate or row.rate),
                "customer_price": 0,
                "price_list_rate": 0,
                "discount_percentage": flt(row.discount_percentage),
                "rate": 0,
                "box_qty": 0,
                "unit_qty": 0,
                "qty": 0,
                "total": 0,
                "_gross": 0,
                "_net": 0,
            }
        item_row = items_by_key[row_key]
        item_row["box_qty"] = flt(item_row["box_qty"] + box_qty, 6)
        item_row["unit_qty"] = flt(item_row["unit_qty"] + unit_qty, 6)
        item_row["qty"] = flt(item_row["qty"] + flt(row.qty), 6)
        item_row["total"] = flt(item_row["total"] + flt(row.amount), 6)
        item_row["_gross"] = flt(item_row["_gross"] + flt(row.qty) * flt(row.price_list_rate or row.rate), 6)
        item_row["_net"] = flt(item_row["_net"] + flt(row.qty) * flt(row.rate), 6)

    items = []
    for item_row in items_by_key.values():
        qty = flt(item_row.pop("qty") or 0, 6)
        gross = flt(item_row.pop("_gross") or 0, 6)
        net = flt(item_row.pop("_net") or 0, 6)
        item_row["qty"] = qty
        item_row["customer_price"] = flt(gross / qty, 6) if qty else 0
        item_row["price_list_rate"] = item_row["customer_price"]
        item_row["rate"] = flt(net / qty, 6) if qty else 0
        items.append(item_row)


    return {
        "name": doc.name,
        "order_type": doc.get("custom_order_type") or "Walk In",
        "customer": customer,
        "customer_address": doc.customer_address or "",
        "delivery_zone": doc.get("custom_delivery_zone") or "",
        "pharmacy_contract": doc.get("custom_pharmacy_contract") or "",
        "contract_beneficiary": doc.get("custom_contract_beneficiary") or "",
        "delivery_boy": doc.get("custom_delivery_boy") or doc.get("delivery_boy") or "",
        "payments": [
            {"mode_of_payment": row.mode_of_payment, "amount": flt(row.amount)} for row in doc.payments
        ],
        "loyalty_redemption": {
            "points": flt(doc.loyalty_points),
            "amount": flt(doc.loyalty_amount),
        },
        "items": items,
    }

# =====================================================
# Add-on Delivery Orders
# =====================================================


ADD_ON_CHECK_FIELD = "custom_add_on_delivery_invoice"
ADD_ON_PARENT_FIELD = "custom_parent_delivery_invoice"


def _require_add_on_fields():
    missing = [
        fieldname
        for fieldname in (ADD_ON_CHECK_FIELD, ADD_ON_PARENT_FIELD)
        if not _has_field("Sales Invoice", fieldname)
    ]
    if missing:
        frappe.throw(
            _("Create the following Sales Invoice custom fields before using Add-on mode: {0}").format(
                ", ".join(missing)
            )
        )


def _get_root_delivery_invoice(invoice_name):
    if not invoice_name:
        frappe.throw(_("Parent Delivery Invoice is required."))

    _require_add_on_fields()
    doc = frappe.get_doc("Sales Invoice", invoice_name)

    if cint(doc.get(ADD_ON_CHECK_FIELD)) and doc.get(ADD_ON_PARENT_FIELD):
        doc = frappe.get_doc("Sales Invoice", doc.get(ADD_ON_PARENT_FIELD))

    if doc.docstatus != 1:
        frappe.throw(
            _("Parent Delivery Invoice {0} must be submitted.").format(doc.name)
        )
    if cint(doc.get("is_return")):
        frappe.throw(_("A return invoice cannot be used as a Delivery Add-on parent."))
    if (doc.get("custom_order_type") or "") != "Home Delivery":
        frappe.throw(_("Parent invoice must be a Home Delivery invoice."))
    delivery_status = doc.get("custom_delivery_status") or ""
    add_on_status = doc.get("custom_add_on_order_status") or ""
    if delivery_status == "Delivered":
        frappe.throw(_("You cannot add items after the delivery has been completed."))
    if delivery_status == "Out for Delivery" or add_on_status == "Driver Returning":
        frappe.throw(
            _("The delivery boy must return to the pharmacy before creating the Add-on invoice.")
        )

    return doc


def _get_delivery_group_rows(parent_invoice, include_drafts=True):
    rows = [
        frappe._dict(
            {
                "name": parent_invoice.name,
                "docstatus": parent_invoice.docstatus,
                "grand_total": flt(parent_invoice.grand_total),
                "outstanding_amount": flt(parent_invoice.outstanding_amount),
            }
        )
    ]

    if not _has_field("Sales Invoice", ADD_ON_PARENT_FIELD):
        return rows

    filters = {
        ADD_ON_PARENT_FIELD: parent_invoice.name,
        "is_return": 0,
    }
    filters["docstatus"] = ["in", [0, 1]] if include_drafts else 1

    rows.extend(
        frappe.get_all(
            "Sales Invoice",
            filters=filters,
            fields=["name", "docstatus", "grand_total", "outstanding_amount"],
            order_by="creation asc",
            limit_page_length=200,
        )
    )
    return rows


def _get_submitted_delivery_group_docs(source):
    """Return the operational parent followed by submitted Add-on invoices.

    Unlike ``_get_root_delivery_invoice`` this helper is intentionally safe for
    delivered / returning orders and does not apply Add-on creation rules.  It
    is used by Sales Return so the whole customer order is treated as one
    operational group while ERPNext still receives one Credit Note per source
    Sales Invoice.
    """
    if isinstance(source, str):
        source = frappe.get_doc("Sales Invoice", source)

    parent = source
    if (
        _has_field("Sales Invoice", ADD_ON_PARENT_FIELD)
        and str(source.get(ADD_ON_PARENT_FIELD) or "").strip()
    ):
        parent_name = str(source.get(ADD_ON_PARENT_FIELD) or "").strip()
        if frappe.db.exists("Sales Invoice", parent_name):
            parent = frappe.get_doc("Sales Invoice", parent_name)

    docs = [parent]
    if not _has_field("Sales Invoice", ADD_ON_PARENT_FIELD):
        return parent, docs

    names = frappe.get_all(
        "Sales Invoice",
        filters={
            "docstatus": 1,
            "is_return": 0,
            ADD_ON_PARENT_FIELD: parent.name,
        },
        pluck="name",
        order_by="creation asc",
        limit_page_length=500,
    )
    for name in names:
        doc = frappe.get_doc("Sales Invoice", name)
        if doc.company != parent.company or doc.customer != parent.customer:
            frappe.throw(
                _("Add-on invoice {0} does not belong to the same company and customer.").format(name)
            )
        docs.append(doc)
    return parent, docs


@frappe.whitelist()
def get_add_on_context(parent_invoice):
    parent = _get_root_delivery_invoice(parent_invoice)

    customer_fields = ["name", "customer_name", "mobile_no"]
    if _has_field("Customer", "custom_customer_code"):
        customer_fields.append("custom_customer_code")
    customer = frappe.db.get_value(
        "Customer",
        parent.customer,
        customer_fields,
        as_dict=True,
    )

    delivery_boy_name = parent.get("custom_delivery_boy") or parent.get("delivery_boy") or ""
    delivery_boy = None
    if delivery_boy_name and frappe.db.exists("Employee", delivery_boy_name):
        delivery_boy = frappe.db.get_value(
            "Employee",
            delivery_boy_name,
            ["name", "employee_name", "cell_number", "user_id"],
            as_dict=True,
        )

    group_rows = _get_delivery_group_rows(parent, include_drafts=False)
    add_on_rows = [row for row in group_rows if row.name != parent.name]

    return {
        "parent_invoice": parent.name,
        "parent_status": parent.get("custom_delivery_status") or "",
        "parent_grand_total": flt(parent.grand_total),
        "parent_outstanding_amount": flt(parent.outstanding_amount),
        "group_grand_total": flt(sum(flt(row.grand_total) for row in group_rows), 6),
        "group_outstanding_amount": flt(
            sum(flt(row.outstanding_amount) for row in group_rows), 6
        ),
        "existing_add_on_count": len(add_on_rows),
        "existing_add_on_invoices": [row.name for row in add_on_rows],
        "company": parent.company,
        "warehouse": parent.set_warehouse or "",
        "price_list": parent.selling_price_list or "",
        "customer": customer,
        "customer_address": parent.customer_address or parent.shipping_address_name or "",
        "delivery_zone": parent.get("custom_delivery_zone") or "",
        "delivery_boy": delivery_boy,
    }


# =====================================================
# Invoice creation
# =====================================================


def _prepare_invoice_context(data):
    settings = _get_settings()
    is_add_on = cint(data.get("is_add_on_delivery_invoice"))
    parent_invoice = None
    inherited_delivery_boy = ""

    if is_add_on:
        parent_invoice = _get_root_delivery_invoice(
            data.get("parent_delivery_invoice")
        )
        company = parent_invoice.company
        order_type = "Home Delivery"
        parent_warehouse = parent_invoice.set_warehouse or ""
        parent_branch = (
            parent_invoice.get("custom_pharmacy_branch")
            if _has_field("Sales Invoice", "custom_pharmacy_branch")
            else ""
        )
        if not parent_branch and parent_warehouse:
            parent_branch = branch_from_canonical_warehouse(
                warehouse=parent_warehouse,
                company=parent_invoice.company,
            )
        canonical = _canonical_pos_context(
            company=parent_invoice.company,
            branch=parent_branch,
            submitted_warehouse=data.get("warehouse") or parent_warehouse,
        )
        branch = canonical.branch
        warehouse = canonical.warehouse
        price_list = (
            parent_invoice.selling_price_list
            or data.get("price_list")
            or settings.get("default_price_list")
            or ""
        )
        customer = parent_invoice.customer
        customer_address = (
            parent_invoice.customer_address
            or parent_invoice.shipping_address_name
            or ""
        )
        inherited_delivery_boy = (
            parent_invoice.get("custom_delivery_boy")
            or parent_invoice.get("delivery_boy")
            or ""
        )

        submitted_customer = data.get("customer") or ""
        submitted_address = data.get("customer_address") or ""
        if submitted_customer and submitted_customer != customer:
            frappe.throw(_("Add-on customer must match the parent invoice."))
        if submitted_address and submitted_address != customer_address:
            frappe.throw(_("Add-on address must match the parent invoice."))
    else:
        company = _company(data.get("company"))
        order_type = data.get("order_type") or "Walk In"
        canonical = _canonical_pos_context(
            company=company,
            branch=data.get("branch"),
            submitted_warehouse=data.get("warehouse"),
        )
        branch = canonical.branch
        warehouse = canonical.warehouse
        price_list = settings.get("default_price_list") or ""
        if data.get("price_list") and data.price_list != price_list:
            frappe.throw(_("The POS price list does not match Pharmacy POS Settings."))
        customer = data.get("customer") or settings.get("default_customer") or ""
        customer_address = data.get("customer_address") or ""

    if not company:
        frappe.throw(_("Default Company is not configured."))

    if order_type not in ("Walk In", "Home Delivery", "Corporate"):
        frappe.throw(_("Invalid order type."))

    contract = None
    beneficiary = None
    delivery_zone = None
    claim_status = "Not Applicable"
    billing_type = ""

    if order_type == "Corporate":
        contract_name = data.get("pharmacy_contract")
        beneficiary_name = data.get("contract_beneficiary")
        if not contract_name:
            frappe.throw(_("Select Pharmacy Contract."))
        if not beneficiary_name:
            frappe.throw(_("Select Contract Beneficiary."))

        contract = frappe.get_doc("Pharmacy Contract", contract_name)
        beneficiary = frappe.get_doc("Contract Beneficiary", beneficiary_name)
        if not cint(contract.get("is_active")):
            frappe.throw(_("The selected contract is inactive."))
        if not cint(beneficiary.get("is_active")):
            frappe.throw(_("The selected beneficiary is inactive."))
        if beneficiary.get("pharmacy_contract") != contract.name:
            frappe.throw(_("The beneficiary does not belong to the selected contract."))
        if beneficiary.get("expiry_date") and getdate(beneficiary.expiry_date) < getdate(nowdate()):
            frappe.throw(_("The beneficiary card is expired."))

        billing_type = contract.get("billing_type") or ""
        if billing_type == "Cash Discount":
            customer = beneficiary.get("customer")
        elif billing_type == "Monthly Claim":
            customer = contract.get("customer")
            claim_status = "Pending"
        else:
            frappe.throw(_("Invalid Billing Type in Pharmacy Contract."))
        if cint(contract.get("require_employee_code")) and not beneficiary.get("employee_code"):
            frappe.throw(_("Employee Code is required for this contract."))

    if not customer:
        frappe.throw(_("Select Customer."))

    if order_type == "Home Delivery":
        delivery_zone = _validate_delivery_address(customer, customer_address, warehouse)

    return frappe._dict(
        {
            "settings": settings,
            "company": company,
            "branch": branch,
            "cost_center": _company_cost_center(company),
            "order_type": order_type,
            "warehouse": warehouse,
            "price_list": price_list,
            "customer": customer,
            "customer_address": customer_address,
            "contract": contract,
            "beneficiary": beneficiary,
            "billing_type": billing_type,
            "claim_status": claim_status,
            "delivery_zone": delivery_zone,
            "is_add_on": is_add_on,
            "parent_invoice": parent_invoice,
            "skip_delivery_fee": 1 if is_add_on else cint(data.get("skip_delivery_fee")),
            "delivery_boy": inherited_delivery_boy or data.get("delivery_boy") or "",
        }
    )


def _locked_reservation_item_pricing(
    sales_order: str,
    so_detail: str,
    item_code: str,
) -> frappe._dict:
    row = frappe.db.get_value(
        "Sales Order Item",
        {
            "name": so_detail,
            "parent": sales_order,
            "item_code": item_code,
        },
        ["price_list_rate", "rate", "discount_percentage"],
        as_dict=True,
    )
    if not row:
        frappe.throw(
            _(
                "Reserved item {0} does not belong to Sales Order {1}."
            ).format(item_code, sales_order)
        )
    try:
        return frappe._dict(
            locked_reservation_pricing(
                price_list_rate=row.price_list_rate,
                rate=row.rate,
                discount_percentage=row.discount_percentage,
            )
        )
    except ValueError as exc:
        frappe.throw(_(str(exc)))


def _append_invoice_items(doc, data, context):
    items = data.get("items") or []
    if not items:
        frappe.throw(_("Add at least one item."))

    discount_map = _contract_discount_map(context.contract) if context.contract else {}

    for item_data in items:
        item_data = frappe._dict(item_data)
        item_code = item_data.get("item_code")
        if not item_code:
            continue

        item = _item_context(item_code, context.warehouse)
        pack_size = flt(
            item.get("custom_pack_size")
            or item_data.get("pack_size")
            or 1
        ) or 1
        box_qty = max(0, flt(item_data.get("box_qty")))
        unit_qty = max(0, flt(item_data.get("unit_qty")))

        if cint(item.get("custom_box_only")):
            unit_qty = 0

        qty = flt(box_qty + (unit_qty / pack_size), 6)
        if qty <= 0 and flt(item_data.get("qty")) > 0:
            qty = flt(item_data.get("qty"), 6)
            box_qty = int(qty)
            unit_qty = flt((qty - box_qty) * pack_size, 6)
        if qty <= 0:
            frappe.throw(
                _("Quantity must be greater than zero for item {0}.").format(
                    item_code
                )
            )

        reservation_sales_order = str(
            item_data.get("reservation_sales_order") or ""
        ).strip()
        reservation_so_detail = str(
            item_data.get("reservation_so_detail") or ""
        ).strip()
        if bool(reservation_sales_order) != bool(reservation_so_detail):
            frappe.throw(
                _("Reserved item {0} requires both Sales Order and Sales Order Item ownership.").format(
                    item_code
                )
            )

        locked_pricing = None
        if reservation_sales_order and reservation_so_detail:
            locked_pricing = _locked_reservation_item_pricing(
                reservation_sales_order,
                reservation_so_detail,
                item_code,
            )

        item_customer_price = flt(
            (locked_pricing or {}).get("price_list_rate")
            or item.get("custom_customer_price")
        )

        submitted_discount = item_data.get("discount_percentage")
        if submitted_discount is None and context.contract:
            origin = (item.get("custom_item_origin") or "").strip().lower()
            discount_percentage = flt(discount_map.get(origin, 0))
        else:
            discount_percentage = flt(submitted_discount or 0)

        if locked_pricing:
            discount_percentage = flt(
                locked_pricing.discount_percentage
            )

        if discount_percentage < 0 or discount_percentage > 100:
            frappe.throw(
                _("Discount must be between 0 and 100 for item {0}.").format(
                    item_code
                )
            )

        stock_source_mode = str(
            item_data.get("stock_source_mode") or "auto"
        ).strip().lower()
        strict_source = stock_source_mode == "manual"

        if cint(item.get("has_batch_no")):
            if not context.warehouse:
                frappe.throw(
                    _("Warehouse is required for batch item {0}.").format(
                        item_code
                    )
                )
            allocations = _allocate_batches_by_pack(
                item_code,
                context.warehouse,
                box_qty,
                unit_qty,
                pack_size,
                item_data.get("batch_no") if strict_source else None,
                strict_source,
            )
        elif cint(item.get("is_stock_item", 1)) and context.warehouse and frappe.db.exists("DocType", LOT_DOCTYPE):
            available_lots = get_available_retail_lots(item_code, context.warehouse)
            preferred_lot = item_data.get("retail_price_lot") if strict_source else None
            if available_lots or preferred_lot:
                allocations = _allocate_retail_lots_by_pack(
                    item_code,
                    context.warehouse,
                    box_qty,
                    unit_qty,
                    pack_size,
                    preferred_lot,
                    strict_source,
                )
            else:
                allocations = [
                    frappe._dict(
                        {
                            "batch_no": "",
                            "retail_price_lot": "",
                            "qty": qty,
                            "customer_price": item_customer_price,
                            "batch_price": 0,
                            "price_source": "Item Customer Price",
                        }
                    )
                ]
        else:
            allocations = [
                frappe._dict(
                    {
                        "batch_no": "",
                        "retail_price_lot": "",
                        "qty": qty,
                        "customer_price": item_customer_price,
                        "batch_price": 0,
                        "price_source": "Item Customer Price",
                    }
                )
            ]

        if locked_pricing:
            allocated_qty = flt(sum(flt(row.qty) for row in allocations), 6)
            if allocated_qty <= 0:
                frappe.throw(_("Reserved stock source allocation is empty."))
            try:
                weighted_list_rate = weighted_source_price(allocations)
            except ValueError as exc:
                frappe.throw(_(str(exc)))
            weighted_rate = flt(
                weighted_list_rate * (1 - discount_percentage / 100),
                6,
            )
            try:
                validate_locked_reservation_price(
                    locked_price_list_rate=locked_pricing.price_list_rate,
                    locked_rate=locked_pricing.rate,
                    locked_discount_percentage=locked_pricing.discount_percentage,
                    invoice_price_list_rate=weighted_list_rate,
                    invoice_rate=weighted_rate,
                    invoice_discount_percentage=discount_percentage,
                )
            except ValueError:
                frappe.throw(
                    _(
                        "Reserved source pricing changed after the reservation was created. "
                        "Review the reservation before completing the sale."
                    )
                )

        for allocation in allocations:
            allocation_qty = flt(allocation.qty, 6)
            customer_price = flt(
                allocation.get("customer_price")
                or item_customer_price
            )
            if customer_price <= 0:
                frappe.throw(_("Configure a positive retail price for {0}.").format(item_code))
            rate = flt(
                customer_price * (1 - discount_percentage / 100),
                6,
            )

            row = doc.append("items", {})
            row.item_code = item_code
            row.qty = allocation_qty
            row.rate = rate
            row.discount_percentage = discount_percentage
            row.price_list_rate = customer_price or rate
            if reservation_sales_order and reservation_so_detail:
                row.sales_order = reservation_sales_order
                row.so_detail = reservation_so_detail

            if context.warehouse:
                row.warehouse = context.warehouse
            if context.cost_center and _has_field(
                "Sales Invoice Item",
                "cost_center",
            ):
                row.cost_center = context.cost_center
            if allocation.get("batch_no"):
                row.batch_no = allocation.batch_no
            if allocation.get("retail_price_lot") and _has_field(
                "Sales Invoice Item", LOT_FIELD
            ):
                row.set(LOT_FIELD, allocation.retail_price_lot)
            if _has_field("Sales Invoice Item", "custom_stock_source_mode"):
                row.custom_stock_source_mode = stock_source_mode.title()
            if _has_field("Sales Invoice Item", "custom_pos_row_key"):
                row.custom_pos_row_key = item_data.get("row_key") or ""

            if len(allocations) == 1:
                allocated_boxes = box_qty
                allocated_units = unit_qty
            else:
                allocated_boxes = int(allocation_qty)
                allocated_units = flt(
                    (allocation_qty - allocated_boxes) * pack_size,
                    6,
                )

            if _has_field("Sales Invoice Item", "custom_box_qty"):
                row.custom_box_qty = allocated_boxes
            if _has_field("Sales Invoice Item", "custom_unit_qty"):
                row.custom_unit_qty = allocated_units
            if _has_field("Sales Invoice Item", "custom_pack_size"):
                row.custom_pack_size = pack_size

    if not doc.items:
        frappe.throw(_("No valid items were added."))



def _apply_loyalty(doc, loyalty_data, company):
    loyalty_data = frappe._dict(loyalty_data or {})
    points = flt(loyalty_data.get("points"))
    if points <= 0:
        return 0

    context = _get_loyalty_context(doc.customer, company)
    if not context.program or context.available_points <= 0:
        frappe.throw(_("The customer has no available loyalty points."))
    if points - context.available_points > 1e-9:
        frappe.throw(_("Requested loyalty points exceed the available balance."))
    if context.conversion_factor <= 0:
        frappe.throw(_("Loyalty conversion factor is not configured."))

    amount = flt(points * context.conversion_factor, 6)
    doc.redeem_loyalty_points = 1
    doc.loyalty_points = points
    doc.loyalty_amount = amount
    doc.loyalty_program = context.program

    if _has_field("Sales Invoice", "loyalty_redemption_account"):
        doc.loyalty_redemption_account = context.expense_account

    loyalty_cost_center = context.cost_center or _company_cost_center(company)
    if not loyalty_cost_center:
        frappe.throw(
            _(
                "Set Redemption Cost Center in Loyalty Program "
                "or Default Cost Center in Company {0}."
            ).format(company)
        )

    if _has_field("Sales Invoice", "loyalty_redemption_cost_center"):
        doc.loyalty_redemption_cost_center = loyalty_cost_center

    if _has_field("Sales Invoice", "cost_center"):
        doc.cost_center = loyalty_cost_center

    return amount


def _append_payments(doc, payments, company):
    total = 0
    cash_account = None

    for payment in payments or []:
        payment = frappe._dict(payment or {})
        amount = flt(payment.get("amount"))
        mode = payment.get("mode_of_payment")
        if amount <= 0:
            continue
        if not mode:
            frappe.throw(_("Mode of Payment is required."))

        card_terminal = None
        if mode == "Credit Card":
            card_terminal = _resolve_card_terminal(payment.get("card_pos_terminal"), company)
            account = card_terminal.clearing_account
        else:
            account = _mode_of_payment_account(mode, company)
        if not account:
            frappe.throw(
                _("No default account is configured for Mode of Payment {0} in company {1}.").format(
                    mode, company
                )
            )

        row = doc.append("payments", {})
        row.mode_of_payment = mode
        row.amount = amount
        row.account = account
        if card_terminal and _has_field("Sales Invoice Payment", "custom_card_pos_terminal"):
            row.custom_card_pos_terminal = card_terminal.name
        if payment.get("reference_no"):
            if _has_field("Sales Invoice Payment", "reference_no"):
                row.reference_no = payment.get("reference_no")
            elif _has_field("Sales Invoice Payment", "reference"):
                row.reference = payment.get("reference_no")
        total += amount

        mode_type = frappe.db.get_value("Mode of Payment", mode, "type")
        if mode_type == "Cash" and not cash_account:
            cash_account = account

    return flt(total, 6), cash_account


# Step2B: original save path internalized; wrapper below is whitelisted.
def _save_invoice_without_location_control(data, context, active_shift):
    if not cint(data.get("update_stock", 1)):
        frappe.throw(_("Pharmacy POS sales require stock posting."))
    submitted_payments = data.get("payments") or []
    selected_allocations = [frappe._dict(row) for row in (data.get("advance_allocations") or [])]
    payment_entry_allocations = [
        row for row in selected_allocations if row.get("reference_type") == "Payment Entry"
    ]
    credit_note_allocations = [
        row for row in selected_allocations if row.get("reference_type") == "Sales Invoice"
    ]
    draft_name = data.get("draft_name") or ""
    hold = cint(data.get("hold"))
    keep_excess_as_credit = cint(data.get("keep_excess_as_credit"))

    if keep_excess_as_credit and _is_default_pos_customer(context.customer):
        frappe.throw(_("Customer credit cannot be stored against the anonymous Cash Customer. Select or create the actual customer first."))

    is_monthly_claim = context.billing_type == "Monthly Claim"

    if draft_name:
        doc = frappe.get_doc("Sales Invoice", draft_name, for_update=True)
        if doc.docstatus != 0 or doc.is_return:
            frappe.throw(_("Only a POS sales draft can be updated."))
        if (doc.owner != frappe.session.user or doc.company != context.company
                or doc.get("custom_pharmacy_branch") != context.branch
                or doc.get("custom_pharmacy_shift") != active_shift.name
                or doc.set_warehouse != context.warehouse
                or not (doc.remarks or "").startswith(("Pharmacy POS", "[PHARMACY_POS_HOLD]"))):
            frappe.throw(_("You cannot update this POS draft."), frappe.PermissionError)
        if context.is_add_on:
            existing_parent = doc.get(ADD_ON_PARENT_FIELD) or ""
            if existing_parent and existing_parent != context.parent_invoice.name:
                frappe.throw(_("This draft belongs to a different Add-on parent invoice."))
        doc.set("items", [])
        doc.set("payments", [])
        doc.set("advances", [])
    else:
        doc = frappe.new_doc("Sales Invoice")

    doc.company = context.company
    doc.customer = context.customer
    _set_if_field(doc, "custom_pharmacy_branch", context.branch)

    shift_field = "custom_pharmacy_shift"
    if _has_field("Sales Invoice", shift_field):
        existing_shift = doc.get(shift_field)

        if (
            existing_shift
            and existing_shift != active_shift.name
        ):
            frappe.throw(
                _(
                    "This draft belongs to shift {0}. Reopen that shift for review or create a new invoice in the active shift {1}."
                ).format(
                    existing_shift,
                    active_shift.name,
                )
            )

        doc.set(shift_field, active_shift.name)

    doc.update_stock = cint(data.get("update_stock", 1))
    doc.ignore_pricing_rule = 1
    if context.is_add_on:
        add_on_note = "Add-on for {0}".format(context.parent_invoice.name)
        doc.remarks = (
            "[PHARMACY_POS_HOLD] " + add_on_note
            if hold
            else "Pharmacy POS - " + add_on_note
        )
    else:
        doc.remarks = "[PHARMACY_POS_HOLD] Held from Pharmacy POS" if hold else "Pharmacy POS"

    if context.cost_center and _has_field("Sales Invoice", "cost_center"):
        doc.cost_center = context.cost_center
    if context.warehouse:
        doc.set_warehouse = context.warehouse
    if context.price_list:
        doc.selling_price_list = context.price_list
    if context.customer_address:
        doc.customer_address = context.customer_address
        doc.shipping_address_name = context.customer_address

    _set_if_field(doc, "custom_order_type", context.order_type)
    _set_if_field(doc, "delivery_boy", context.delivery_boy)
    _set_if_field(doc, "custom_delivery_boy", context.delivery_boy)

    if context.order_type == "Home Delivery":
        delivery_shift = active_shift.name
        if context.is_add_on and context.parent_invoice:
            delivery_shift = (
                context.parent_invoice.get("custom_delivery_shift")
                or context.parent_invoice.get("custom_pharmacy_shift")
                or active_shift.name
            )
        _set_if_field(doc, "custom_delivery_shift", delivery_shift)
        if not doc.get("custom_original_delivery_shift"):
            _set_if_field(doc, "custom_original_delivery_shift", delivery_shift)

    if context.is_add_on:
        _set_if_field(doc, ADD_ON_CHECK_FIELD, 1)
        _set_if_field(doc, ADD_ON_PARENT_FIELD, context.parent_invoice.name)
        _set_if_field(doc, "custom_delivery_fee", 0)
        _set_if_field(doc, "custom_delivery_fee_rule", "Add-on – No Additional Delivery Fee")
        _set_if_field(
            doc,
            "custom_delivery_status",
            "Ready for Delivery" if context.delivery_boy else "Draft",
        )

    if context.order_type == "Corporate":
        _set_if_field(doc, "custom_pharmacy_contract", context.contract.name)
        _set_if_field(doc, "custom_contract_beneficiary", context.beneficiary.name)
        _set_if_field(doc, "custom_beneficiary_customer", context.beneficiary.get("customer"))
        _set_if_field(doc, "custom_employee_code", context.beneficiary.get("employee_code") or context.beneficiary.name)
        _set_if_field(doc, "custom_contract_billing_type", context.billing_type)
        _set_if_field(doc, "custom_claim_status", context.claim_status)

    _append_invoice_items(doc, data, context)
    products_subtotal = flt(sum(flt(row.qty) * flt(row.rate) for row in doc.items), 6)

    if context.is_add_on or context.skip_delivery_fee:
        _set_if_field(doc, "custom_delivery_zone", context.delivery_zone.name if context.delivery_zone else "")
        _set_if_field(doc, "custom_delivery_fee", 0)
        _set_if_field(doc, "custom_estimated_delivery_time", cint(context.delivery_zone.get("estimated_time_mins")) if context.delivery_zone else 0)
        _set_if_field(doc, "custom_delivery_fee_rule", "Add-on – No Additional Delivery Fee")
        delivery_result = frappe._dict(
            {
                "fee": 0,
                "rule": "Add-on – No Additional Delivery Fee",
                "zone": context.delivery_zone,
            }
        )
    else:
        delivery_result = _append_delivery_fee_item(doc, context, products_subtotal)

    loyalty_payload = data.get("loyalty_redemption") or {}
    if _is_default_pos_customer(context.customer):
        loyalty_payload = {}
    loyalty_amount = _apply_loyalty(doc, loyalty_payload, context.company)

    allocation_total = flt(sum(flt(row.get("allocated_amount")) for row in selected_allocations), 6)
    expected_total = flt(sum(flt(row.qty) * flt(row.rate) for row in doc.items), 6)
    amount_due = max(0, flt(expected_total - loyalty_amount - allocation_total, 6))

    invoice_payments = submitted_payments
    advance_payment_rows = []
    if keep_excess_as_credit:
        invoice_payments, advance_payment_rows = _split_payment_rows_for_customer_credit(
            submitted_payments, amount_due
        )

    has_direct_payment = any(flt(row.get("amount")) > 0 for row in invoice_payments)
    is_pos = not is_monthly_claim and has_direct_payment
    doc.is_pos = cint(is_pos)

    payment_total = 0
    cash_account = None
    if cint(is_pos):
        payment_total, cash_account = _append_payments(doc, invoice_payments, context.company)

    requires_full_payment = context.order_type == "Walk In" or (
        context.order_type == "Corporate" and context.billing_type == "Cash Discount"
    )

    if cint(data.get("submit")) and requires_full_payment and payment_total + 1e-9 < amount_due:
        frappe.throw(_("Payment is incomplete. Required: {0}, entered: {1}.").format(amount_due, payment_total))

    if not keep_excess_as_credit and payment_total > amount_due + 1e-9:
        doc.change_amount = flt(payment_total - amount_due, 6)
        if cash_account and _has_field("Sales Invoice", "account_for_change_amount"):
            doc.account_for_change_amount = cash_account

    created_advance_entries = []
    customer_credit_added = flt(sum(flt(row.get("amount")) for row in advance_payment_rows), 6)

    pos_shift_posting.bind_invoice(doc, active_shift)
    doc.flags.ignore_permissions = True
    try:
        if doc.is_new():
            doc.insert()
        else:
            doc.save()

        # Fetch and attach Payment Entry advances only after the invoice draft
        # has all native accounting fields (debit_to, currency, exchange rate).
        # This is the same path ERPNext uses from the standard Sales Invoice form.
        if payment_entry_allocations:
            _apply_native_payment_entry_advances(doc, payment_entry_allocations)
            doc.save()

        if cint(data.get("submit")):
            with pos_shift_posting.submit_invoice_children(doc):
                doc.submit()
            if credit_note_allocations:
                _reconcile_selected_allocations(doc.name, credit_note_allocations)

            for advance_payment in advance_payment_rows:
                payment_entry = _create_customer_advance_payment(
                    context.customer,
                    context.company,
                    advance_payment,
                    doc.name,
                    context.cost_center,
                    shift=active_shift,
                )
                if payment_entry:
                    created_advance_entries.append(payment_entry)

            doc.reload()

            if context.is_add_on:
                mark_add_on_invoice_created(
                    context.parent_invoice.name,
                    doc.name,
                )

            if requires_full_payment and flt(doc.outstanding_amount) > 0.009:
                frappe.throw(
                    _("Customer balance allocation was not completed. Outstanding amount: {0}.").format(doc.outstanding_amount)
                )
    except Exception:
        frappe.db.rollback()
        raise
    finally:
        doc.flags.ignore_permissions = False

    return {
        "success": True,
        "name": doc.name,
        "docstatus": doc.docstatus,
        "status": doc.status,
        "grand_total": doc.grand_total,
        "paid_amount": doc.paid_amount,
        "outstanding_amount": doc.outstanding_amount,
        "customer": doc.customer,
        "held": hold,
        "delivery_zone": delivery_result.zone.name if delivery_result.zone else "",
        "delivery_fee": delivery_result.fee,
        "delivery_fee_rule": delivery_result.rule,
        "customer_credit_added": customer_credit_added,
        "customer_credit_entries": created_advance_entries,
        "is_add_on": 1 if context.is_add_on else 0,
        "parent_delivery_invoice": context.parent_invoice.name if context.parent_invoice else "",
    }

# =====================================================
# Returns
# =====================================================


@frappe.whitelist()
def search_sales_invoices(txt="", customer="", limit=20, company=None, branch=None):
    scope = _history_scope(company, branch)
    if customer:
        pos_shift_posting.validate_customer(customer)
    allowed_customers = pos_shift_posting.allowed_customers()
    customer_scope = "AND si.customer IN %(allowed_customers)s" if allowed_customers else ""
    raw, like_txt, compact_txt = _search_pattern(txt)
    customer = customer or ""
    return frappe.db.sql(
        f"""
        SELECT
            si.name,
            si.posting_date,
            si.customer,
            si.customer_name,
            si.grand_total,
            si.outstanding_amount
        FROM `tabSales Invoice` si
        LEFT JOIN `tabCustomer` c ON c.name = si.customer
        WHERE si.docstatus = 1
          AND IFNULL(si.is_return, 0) = 0
          AND {_POS_HISTORY_SCOPE}
          {customer_scope}
          AND (%(customer)s = '' OR si.customer = %(customer)s)
          AND (
              %(raw)s = ''
              OR si.name LIKE %(like_txt)s
              OR IFNULL(si.customer_name, '') LIKE %(like_txt)s
              OR IFNULL(c.mobile_no, '') LIKE %(like_txt)s
              OR CAST(si.grand_total AS CHAR) LIKE %(like_txt)s
              OR CAST(si.posting_date AS CHAR) LIKE %(like_txt)s
              OR REPLACE(REPLACE(LOWER(si.name), '-', ''), ' ', '') LIKE %(compact_like)s
          )
        ORDER BY
            CASE WHEN si.name = %(raw)s THEN 0 ELSE 1 END,
            CASE WHEN si.name LIKE %(starts)s THEN 0 ELSE 1 END,
            si.posting_date DESC,
            si.creation DESC
        LIMIT %(limit)s
        """,
        {
            **scope,
            "allowed_customers": tuple(allowed_customers),
            "raw": raw,
            "like_txt": like_txt,
            "compact_like": f"%{compact_txt}%",
            "starts": f"{raw}%",
            "customer": customer,
            "limit": _safe_limit(limit, 20, 100),
        },
        as_dict=True,
    )

@frappe.whitelist()
def get_returnable_invoice(invoice, return_request=None):
    if not invoice:
        return None

    source = frappe.get_doc("Sales Invoice", invoice)
    if source.docstatus != 1 or cint(source.is_return):
        frappe.throw(_("Select a submitted sales invoice."))

    rows = []
    delivery_fee_item = _get_settings().get("delivery_fee_item") or ""
    delivery_return_context = _is_pending_delivery_return(source)
    partial_request = None
    request_items = {}
    source_docs = [source]

    if return_request:
        from pharma_erp.pharma_erp.delivery_partial_return import (
            REQUEST_DOCTYPE,
            RETURN_TYPE_PARTIAL,
            _request_item_source_invoice,
            _resolve_pack_size,
        )
        if not frappe.db.exists(REQUEST_DOCTYPE, return_request):
            frappe.throw(_("طلب المرتجع غير موجود."))
        partial_request = frappe.get_doc(REQUEST_DOCTYPE, return_request)
        if partial_request.sales_invoice != source.name or partial_request.return_type != RETURN_TYPE_PARTIAL:
            frappe.throw(_("طلب المرتجع الجزئي لا يخص الفاتورة المحددة."))

        source_names = []
        for request_row in partial_request.items:
            source_invoice = _request_item_source_invoice(partial_request, request_row)
            if source_invoice and source_invoice not in source_names:
                source_names.append(source_invoice)
            request_items[request_row.source_item] = frappe._dict({
                "qty": flt(request_row.return_qty, 6),
                "source_invoice": source_invoice,
                "box_qty": flt(request_row.get("return_box_qty"), 6),
                "unit_qty": flt(request_row.get("return_unit_qty"), 6),
            })
        source_docs = [frappe.get_doc("Sales Invoice", name) for name in source_names]
        delivery_return_context = False
    else:
        _resolve_pack_size = None
        # A full delivery cancellation belongs to the whole operational order,
        # not only to the first Sales Invoice.  Include every submitted Add-on
        # invoice so the manager can return its items from the same dialog.
        group_parent, group_docs = _get_submitted_delivery_group_docs(source)
        if _is_pending_delivery_return(group_parent):
            source = group_parent
            source_docs = group_docs
            delivery_return_context = True

    for source_doc in source_docs:
        for item in source_doc.items:
            requested = request_items.get(item.name) if partial_request else None
            if partial_request and not requested:
                continue
            if delivery_fee_item and item.item_code == delivery_fee_item and not delivery_return_context:
                continue

            returned_qty = abs(
                flt(
                    frappe.db.sql(
                        """
                        SELECT COALESCE(SUM(ABS(rii.qty)), 0)
                        FROM `tabSales Invoice Item` rii
                        INNER JOIN `tabSales Invoice` ri ON ri.name = rii.parent
                        WHERE ri.docstatus = 1
                          AND ri.is_return = 1
                          AND ri.return_against = %(invoice)s
                          AND rii.sales_invoice_item = %(source_item)s
                        """,
                        {"invoice": source_doc.name, "source_item": item.name},
                    )[0][0]
                )
            )
            returnable_qty = max(0, abs(flt(item.qty)) - returned_qty)
            if partial_request:
                returnable_qty = min(returnable_qty, flt(requested.qty, 6))
            if returnable_qty <= 0:
                continue

            if partial_request:
                pack_size = flt(_resolve_pack_size(item) or 1)
            else:
                pack_size = flt(item.get("custom_pack_size") or 0)
                if not pack_size and _has_field("Item", "custom_pack_size"):
                    pack_size = flt(frappe.db.get_value("Item", item.item_code, "custom_pack_size") or 1)
                pack_size = pack_size or 1

            rows.append(
                {
                    "source_invoice": source_doc.name,
                    "source_invoice_type": "Original" if source_doc.name == source.name else "Add-on",
                    "source_item": item.name,
                    "item_code": item.item_code,
                    "item_name": item.item_name,
                    "batch_no": item.batch_no or "",
                    "sold_qty": abs(flt(item.qty)),
                    "returned_qty": returned_qty,
                    "returnable_qty": returnable_qty,
                    "requested_box_qty": flt(requested.box_qty, 6) if requested else 0,
                    "requested_unit_qty": flt(requested.unit_qty, 6) if requested else 0,
                    "pack_size": pack_size,
                    "returnable_boxes": int(returnable_qty),
                    "returnable_units": flt((returnable_qty - int(returnable_qty)) * pack_size, 6),
                    "rate": abs(flt(item.rate)),
                    "amount": abs(flt(item.amount)),
                    "warehouse": item.warehouse,
                    "is_delivery_fee": bool(delivery_fee_item and item.item_code == delivery_fee_item),
                }
            )

    returnable_sources = {row["source_invoice"] for row in rows}
    apply_to_original = bool(rows) and _is_cod_receivables_return(source, partial_request) and all(
        _is_unpaid_cod_source(doc, source) for doc in source_docs if doc.name in returnable_sources
    )
    review_required = bool(partial_request or delivery_return_context) and not (
        apply_to_original
        or (not partial_request and len(source_docs) == 1 and _supports_linked_paid_refund(source))
    )
    return {
        "name": source.name,
        "customer": source.customer,
        "customer_name": source.customer_name,
        "posting_date": source.posting_date,
        "grand_total": flt(sum(flt(doc.grand_total) for doc in source_docs), 2),
        "group_invoices": [doc.name for doc in source_docs],
        "delivery_return_request": partial_request.name if partial_request else "",
        "return_type": partial_request.return_type if partial_request else "",
        "apply_to_original_invoice": apply_to_original,
        "delivery_return_review_required": review_required,
        "include_delivery_fee": bool(apply_to_original and delivery_return_context),
        "items": rows,
    }

@frappe.whitelist()
def get_return_item(item_code, warehouse=None, branch=None):
    canonical = _canonical_customer_return_context(branch=branch, submitted_warehouse=warehouse)
    warehouse = canonical.warehouse
    item = _item_context(item_code, warehouse)
    item.return_batches = _get_all_item_batches(item_code) if cint(item.has_batch_no) else []
    return item

def _is_pending_delivery_return(source):
    """Return True while the invoice belongs to the delivery-cancellation flow.

    Older patch versions could mark the order as Cancelled / Return Completed
    after only part of the invoice had been reversed.  In that recovery state
    the strict operational status is no longer ``Returned to Pharmacy``, but
    the delivery-return fields still prove that this is not a normal customer
    return.  Keep the context active until every source invoice row (including
    the delivery-fee service row) has a submitted reversal.
    """
    if not (
        source
        and source.docstatus == 1
        and not cint(source.get("is_return"))
        and source.get("custom_order_type") == "Home Delivery"
    ):
        return False

    delivery_status = str(source.get("custom_delivery_status") or "").strip()
    return_status = str(source.get("custom_delivery_return_status") or "").strip()
    return_type = str(source.get("custom_delivery_return_type") or "").strip()
    if return_type == "Partial Item Return":
        return False
    return_reason = str(source.get("custom_delivery_return_reason") or "").strip()
    linked_credit_note = str(source.get("custom_delivery_return_credit_note") or "").strip()

    strict_pending = (
        delivery_status == "Returned to Pharmacy"
        and return_status in {"Awaiting Manager Review", "Credit Note Draft"}
    )

    # Recovery / continuation mode: a delivery return was already initiated,
    # even if a previous version moved the order to a terminal status too soon.
    workflow_marked = bool(
        (return_status and return_status != "Not Required")
        or return_reason
        or linked_credit_note
        or delivery_status in {"Returning to Pharmacy", "Returned to Pharmacy", "Cancelled"}
    )

    return bool(strict_pending or workflow_marked)


def _is_cod_without_prepayment(invoice):
    # Pharmacy POS Home Delivery and its add-ons can leave the timing blank.
    return (
        invoice.get("custom_delivery_payment_timing") in (None, "", "Collect on Delivery")
        and flt(invoice.get("custom_prepaid_amount")) <= 0
        and not invoice.get("custom_prepaid_payment_entry")
    )


def _is_cod_receivables_return(parent, request=None):
    from pharma_erp.pharma_erp.delivery_partial_return import (
        INVOICE_ACTIVE_REQUEST,
        RETURN_TYPE_PARTIAL,
        STATUS_AWAITING_REVIEW,
    )
    from pharma_erp.pharma_erp.delivery_return_workflow import (
        DELIVERY_RETURNED,
        DRIVER_RETURNED,
        DRIVER_RETURN_STATUS_FIELD,
        RETURN_AWAITING_REVIEW,
        RETURN_CREDIT_NOTE_DRAFT,
        RETURN_STATUS_FIELD,
    )

    if (
        parent.docstatus != 1
        or cint(parent.get("is_return"))
        or parent.get("custom_order_type") != "Home Delivery"
        or not _is_cod_without_prepayment(parent)
        or parent.get(DRIVER_RETURN_STATUS_FIELD) != DRIVER_RETURNED
    ):
        return False
    if request:
        return (
            request.sales_invoice == parent.name
            and request.return_type == RETURN_TYPE_PARTIAL
            and request.status == STATUS_AWAITING_REVIEW
            and parent.get(INVOICE_ACTIVE_REQUEST) in (None, "", request.name)
        )
    return (
        _is_pending_delivery_return(parent)
        and parent.get("custom_delivery_status") == DELIVERY_RETURNED
        and parent.get(RETURN_STATUS_FIELD) in {RETURN_AWAITING_REVIEW, RETURN_CREDIT_NOTE_DRAFT}
    )


def _is_unpaid_cod_source(source, parent):
    add_on = source.name != parent.name and source.get(ADD_ON_PARENT_FIELD) == parent.name
    return (
        source.docstatus == 1
        and not cint(source.get("is_return"))
        and source.get("custom_order_type") == "Home Delivery"
        and (source.name == parent.name or add_on)
        and source.company == parent.company
        and source.customer == parent.customer
        and _is_cod_without_prepayment(source)
        and flt(source.outstanding_amount, source.precision("outstanding_amount")) > 0
    )


def _supports_linked_paid_refund(source):
    # The existing single-invoice path honors paid refund inputs.
    # Grouped delivery handlers always post no-payment Credit Notes.
    return flt(source.outstanding_amount, source.precision("outstanding_amount")) == 0


def _require_delivery_application(data):
    if not cint(data.get("apply_to_original_invoice")):
        frappe.throw(_(
            "This linked delivery return requires a verified receivable application. "
            "Reload the return or ask Finance to review the source invoice balances."
        ))


def _require_cod_receivables_return(parent, request=None):
    if not _is_cod_receivables_return(parent, request):
        frappe.throw(_("The unpaid COD return is no longer ready to apply. Reload the return."))


def _validate_cod_receivables_amount(source, parent, credit_note, *, calculate=False):
    from erpnext.accounts.doctype.sales_invoice.sales_invoice import get_total_in_party_account_currency

    if not _is_unpaid_cod_source(source, parent) or credit_note.return_against != source.name:
        frappe.throw(_("The original invoice is no longer eligible for this application. Reload the return."))
    if calculate:
        _validate_cod_return_quantities(source, credit_note)
        credit_note.party_account_currency = source.party_account_currency
        credit_note.calculate_taxes_and_totals()
    precision = source.precision("outstanding_amount")
    amount = -flt(get_total_in_party_account_currency(credit_note), precision)
    if not 0 < amount <= flt(source.outstanding_amount, precision):
        frappe.throw(_("The calculated return exceeds the eligible receivable or has no value. Reload the return."))


def _validate_cod_return_quantities(source, credit_note):
    sold = {item.name: flt(item.qty, 6) for item in source.items}
    quantities = {item.sales_invoice_item: -flt(item.qty, 6) for item in credit_note.items}
    if (
        not quantities or len(quantities) != len(credit_note.items)
        or any(item not in sold or quantity <= 0 for item, quantity in quantities.items())
    ):
        frappe.throw(_("The selected return items do not match the original invoice."))
    # Read current submitted rows after locking the source. A pre-lock
    # consistent snapshot could miss a return that just committed.
    returned = defaultdict(float)
    for row in frappe.db.sql(
        """
        SELECT item.sales_invoice_item, item.qty
        FROM `tabSales Invoice` note
        JOIN `tabSales Invoice Item` item ON item.parent = note.name
        WHERE note.return_against = %(source)s AND note.docstatus = 1
          AND note.is_return = 1 AND item.sales_invoice_item IN %(items)s
        FOR UPDATE
        """,
        {"source": source.name, "items": tuple(quantities)},
        as_dict=True,
    ):
        returned[row.sales_invoice_item] += abs(flt(row.qty, 6))
    if any(flt(quantity + returned[item], 6) > sold[item] for item, quantity in quantities.items()):
        frappe.throw(_("The selected quantity was already returned. Reload the return."))


def _save_pos_credit_note(credit_note, *, application_source, parent, shift):
    pos_shift_posting.bind_invoice(credit_note, shift)
    credit_note.flags.ignore_permissions = True
    try:
        credit_note.insert()
        _validate_cod_receivables_amount(application_source, parent, credit_note)
        with pos_shift_posting.submit_invoice_children(credit_note):
            credit_note.submit()
    finally:
        credit_note.flags.ignore_permissions = False


def _cod_return_ledger_application(source, credit_note):
    # ERPNext either posts the Credit Note directly against the invoice or
    # transfers its credit via a system-generated two-line reconciliation JE.
    # Only one side of a matched transfer reduces the original receivable.
    rows = frappe.db.sql(
        """
        SELECT ple.voucher_type, ple.voucher_no, ple.against_voucher_no,
               ple.amount_in_account_currency AS amount, journal.name AS reconciliation
        FROM `tabPayment Ledger Entry` ple
        LEFT JOIN `tabJournal Entry` journal
          ON ple.voucher_type = 'Journal Entry'
         AND journal.name = ple.voucher_no AND journal.docstatus = 1
         AND journal.company = ple.company
         AND journal.voucher_type = 'Credit Note' AND journal.is_system_generated = 1
         AND (SELECT COUNT(*) FROM `tabJournal Entry Account` a
               WHERE a.parent = journal.name AND a.parenttype = 'Journal Entry'
                 AND a.parentfield = 'accounts') = 2
        WHERE ple.company = %(company)s AND ple.party_type = 'Customer'
          AND ple.party = %(customer)s AND ple.account_type = 'Receivable'
          AND ple.account = %(account)s AND ple.account_currency = %(currency)s
          AND ple.against_voucher_type = 'Sales Invoice'
          AND ple.against_voucher_no IN (%(source)s, %(credit_note)s)
          AND ple.delinked = 0
        """,
        {
            "company": source.company,
            "customer": source.customer,
            "account": source.debit_to,
            "currency": source.party_account_currency,
            "source": source.name,
            "credit_note": credit_note.name,
        },
        as_dict=True,
    )
    precision = source.precision("outstanding_amount")
    balances = defaultdict(float)
    transfers = defaultdict(lambda: defaultdict(float))
    issued = direct = original = 0
    for row in rows:
        amount = flt(row.amount)
        balances[row.against_voucher_no] += amount
        if row.voucher_type == "Sales Invoice" and row.voucher_no == credit_note.name:
            issued -= amount
            if row.against_voucher_no == source.name:
                direct -= amount
        elif row.voucher_type == "Sales Invoice" and row.voucher_no == row.against_voucher_no == source.name:
            original += amount
        elif row.reconciliation:
            transfers[row.reconciliation][row.against_voucher_no] += amount

    applied = direct
    for transfer in transfers.values():
        reduction = -flt(transfer[source.name], precision)
        if reduction > 0 and reduction == flt(transfer[credit_note.name], precision):
            applied += reduction

    applied = flt(applied, precision)
    issued = flt(issued, precision)
    credit_balance = flt(balances[credit_note.name], precision)
    # With unexpected links or incomplete ledger rows, report an unverified
    # amount rather than an inferred allocation from invoice totals.
    verified = original > 0 and issued > 0 and 0 <= applied <= issued
    return {
        "original_invoice": source.name,
        "credit_note": credit_note.name,
        "currency": source.party_account_currency,
        "amount_applied": applied if verified else None,
        "original_outstanding": flt(balances[source.name], precision) if original > 0 else None,
        "credit_note_outstanding": credit_balance if issued > 0 else None,
        "confirmed": verified and applied == issued and credit_balance == 0,
    }


def _has_delivery_credit_note_link(source, note):
    from pharma_erp.pharma_erp.delivery_partial_return import (
        ITEM_DOCTYPE,
        REQUEST_DOCTYPE,
        RETURN_TYPE_FULL,
        RETURN_TYPE_PARTIAL,
        STATUS_AWAITING_REVIEW,
        STATUS_PARTIAL_COMPLETED,
        _request_item_credit_note,
        _request_item_source_invoice,
    )
    from pharma_erp.pharma_erp.delivery_return_workflow import (
        RETURN_COMPLETED,
        RETURN_CREDIT_NOTE_DRAFT,
    )

    sold = {row.name: flt(row.qty, 6) for row in source.items}
    returned = defaultdict(float)
    for row in note.items:
        if not row.sales_invoice_item or flt(row.qty, 6) >= 0:
            return False
        returned[row.sales_invoice_item] -= flt(row.qty, 6)
    actual = {item: flt(qty, 6) for item, qty in returned.items()}
    if not actual or any(qty > sold.get(item, 0) for item, qty in actual.items()):
        return False
    if (
        source.get("custom_delivery_return_type") == RETURN_TYPE_FULL
        and source.get("custom_delivery_return_status") in {RETURN_CREDIT_NOTE_DRAFT, RETURN_COMPLETED}
        and source.get("custom_delivery_return_credit_note") == note.name
    ):
        return True

    parent_name = source.get(ADD_ON_PARENT_FIELD) or source.name
    request_names = frappe.get_all(
        ITEM_DOCTYPE,
        filters={"parenttype": REQUEST_DOCTYPE, "parentfield": "items", "credit_note": note.name},
        pluck="parent",
        distinct=True,
    )
    if len(request_names) != 1:
        return False
    request = frappe.get_doc(REQUEST_DOCTYPE, request_names[0])
    if (
        request.return_type != RETURN_TYPE_PARTIAL
        or request.status not in {STATUS_AWAITING_REVIEW, STATUS_PARTIAL_COMPLETED}
        or request.sales_invoice != parent_name
        or request.company != source.company
        or request.customer != source.customer
    ):
        return False
    expected = {}
    for row in request.items:
        row_source = _request_item_source_invoice(request, row)
        row_note = _request_item_credit_note(row)
        if row_source == source.name:
            if row_note != note.name or row.source_item in expected:
                return False
            expected[row.source_item] = flt(row.return_qty, 6)
        elif row_note == note.name:
            return False
    return expected == actual


@frappe.whitelist(methods=["GET"])
def get_delivery_return_application(credit_note):
    """Read the application after the return transaction has committed."""
    note = frappe.get_doc("Sales Invoice", credit_note)
    note.check_permission("read")
    if note.docstatus != 1 or not cint(note.is_return) or not note.return_against or cint(note.is_pos) or note.payments:
        frappe.throw(_("Select a submitted linked delivery Credit Note."))

    source = frappe.get_doc("Sales Invoice", note.return_against)
    source.check_permission("read")
    if (
        source.docstatus != 1 or cint(source.is_return)
        or source.get("custom_order_type") != "Home Delivery"
        or note.company != source.company or note.customer != source.customer
        or note.debit_to != source.debit_to
        or note.party_account_currency != source.party_account_currency
        or not _has_delivery_credit_note_link(source, note)
    ):
        frappe.throw(_("Select a submitted linked delivery Credit Note."))
    return _cod_return_ledger_application(source, note)


def _sync_delivery_return_workflow(source, return_doc, request_name=None):
    # Submitting the Credit Note updates the source invoice and its modified
    # timestamp. Reload it before writing delivery-return workflow fields.
    source_name = source.name if source else ""
    if not source_name:
        return frappe._dict({"linked": False, "complete": False})
    source = frappe.get_doc("Sales Invoice", source_name)
    if request_name or str(source.get("custom_delivery_return_type") or "") == "Partial Item Return":
        from pharma_erp.pharma_erp.delivery_partial_return import sync_partial_return_credit_note
        return sync_partial_return_credit_note(source, return_doc, request_name=request_name)
    if not _is_pending_delivery_return(source):
        return frappe._dict({"linked": False, "complete": False})

    from pharma_erp.pharma_erp.delivery_return_workflow import (
        RETURN_CREDIT_NOTE_DRAFT,
        RETURN_CREDIT_NOTE_FIELD,
        RETURN_REVIEWED_AT_FIELD,
        RETURN_REVIEWED_BY_FIELD,
        RETURN_STATUS_FIELD,
        _delivery_return_group_reversal_summary,
        complete_return_review,
    )

    _set_if_field(source, RETURN_CREDIT_NOTE_FIELD, return_doc.name)
    _set_if_field(source, RETURN_STATUS_FIELD, RETURN_CREDIT_NOTE_DRAFT)
    _set_if_field(source, RETURN_REVIEWED_BY_FIELD, frappe.session.user)
    _set_if_field(source, RETURN_REVIEWED_AT_FIELD, frappe.utils.now_datetime())
    source.flags.ignore_validate_update_after_submit = True
    source.save(ignore_permissions=True)

    reversal = _delivery_return_group_reversal_summary(source.name)
    completed = False
    if return_doc.docstatus == 1 and reversal.complete:
        complete_return_review(source.name)
        completed = True

    return frappe._dict(
        {
            "linked": True,
            "complete": completed,
            "pending_amount": reversal.pending_amount,
            "pending_items": [row.item_code for row in reversal.pending],
        }
    )


def _create_partial_delivery_group_returns(data, selections, request_name, shift):
    """Create one Credit Note per source invoice for a grouped delivery return."""
    from pharma_erp.pharma_erp.delivery_partial_return import (
        REQUEST_DOCTYPE,
        RETURN_TYPE_PARTIAL,
        _request_item_credit_note,
        _request_item_source_invoice,
    )

    _require_delivery_application(data)
    if not frappe.db.exists(REQUEST_DOCTYPE, request_name):
        frappe.throw(_("طلب المرتجع غير موجود."))
    request = frappe.get_doc(REQUEST_DOCTYPE, request_name)
    if request.return_type != RETURN_TYPE_PARTIAL:
        frappe.throw(_("طلب المرتجع المحدد ليس مرتجعًا جزئيًا."))

    parent_name = str(data.get("invoice") or "").strip()
    if not parent_name or request.sales_invoice != parent_name:
        frappe.throw(_("طلب المرتجع الجزئي لا يخص الفاتورة المحددة."))
    parent = frappe.get_doc("Sales Invoice", parent_name, for_update=True)
    request = frappe.get_doc(REQUEST_DOCTYPE, request_name, for_update=True)
    _require_cod_receivables_return(parent, request)

    existing_notes = {
        _request_item_credit_note(row)
        for row in request.items
        if _request_item_credit_note(row)
    }
    if existing_notes:
        frappe.throw(
            _("تم ربط طلب المرتجع بالفعل بمرتجع مبيعات: {0}.").format(", ".join(sorted(existing_notes)))
        )

    request_map = {}
    for row in request.items:
        request_map[row.source_item] = frappe._dict({
            "source_invoice": _request_item_source_invoice(request, row),
            "qty": flt(row.return_qty, 6),
            "box_qty": flt(row.get("return_box_qty"), 6),
            "unit_qty": flt(row.get("return_unit_qty"), 6),
        })

    selected_map = {}
    for raw in selections:
        raw = frappe._dict(raw or {})
        source_item = str(raw.get("source_item") or "").strip()
        if source_item not in request_map:
            frappe.throw(_("تم اختيار صنف غير موجود في طلب المرتجع الجزئي."))
        if source_item in selected_map:
            frappe.throw(_("Each original item can appear only once in the return selection."))
        expected = request_map[source_item]
        source_invoice = str(raw.get("source_invoice") or expected.source_invoice or "").strip()
        if source_invoice != expected.source_invoice:
            frappe.throw(_("فاتورة مصدر الصنف لا تطابق طلب المرتجع."))
        qty = flt(raw.get("qty"), 6)
        if abs(qty - flt(expected.qty, 6)) > 1e-6:
            frappe.throw(_("يجب تنفيذ كمية المرتجع المعتمدة بالكامل لكل صنف."))
        selected_map[source_item] = frappe._dict({
            "source_invoice": source_invoice,
            "qty": qty,
            "box_qty": expected.box_qty,
            "unit_qty": expected.unit_qty,
        })

    missing = [row.item_code for row in request.items if row.source_item not in selected_map]
    if missing:
        frappe.throw(_("نفّذ كل أصناف طلب المرتجع قبل الحفظ: {0}").format(", ".join(missing)))

    grouped = {}
    for source_item, selected in selected_map.items():
        grouped.setdefault(selected.source_invoice, {})[source_item] = selected

    created_docs = []
    applications = []
    workflow_result = frappe._dict({"linked": False, "complete": False})
    delivery_fee_item = _get_settings().get("delivery_fee_item") or ""
    try:
        for source_invoice_name, group_selection in grouped.items():
            source_doc = frappe.get_doc("Sales Invoice", source_invoice_name, for_update=True)
            if source_doc.docstatus != 1 or cint(source_doc.get("is_return")):
                frappe.throw(_("فاتورة المصدر {0} غير صالحة للمرتجع.").format(source_invoice_name))
            if source_doc.company != parent.company or source_doc.customer != parent.customer:
                frappe.throw(_("فاتورة الإضافة لا تتبع نفس الشركة والعميل للأوردر الأصلي."))

            return_doc = pos_shift_posting.map_linked_return(source_invoice_name, shift)
            kept_rows = []
            for row in return_doc.items:
                selected = group_selection.get(row.sales_invoice_item)
                if not selected:
                    continue
                if delivery_fee_item and row.item_code == delivery_fee_item:
                    frappe.throw(_("The delivery fee is retained on a partial customer return."))
                maximum_qty = abs(flt(row.qty))
                if selected.qty - maximum_qty > 1e-9:
                    frappe.throw(_("Return quantity exceeds the available quantity for {0}.").format(row.item_code))
                row.qty = -selected.qty
                if _has_field("Sales Invoice Item", "custom_box_qty"):
                    row.custom_box_qty = -abs(selected.box_qty)
                if _has_field("Sales Invoice Item", "custom_unit_qty"):
                    row.custom_unit_qty = -abs(selected.unit_qty)
                kept_rows.append(row)
            return_doc.set("items", kept_rows)
            if not return_doc.items:
                frappe.throw(_("No valid return items were selected for {0}.").format(source_invoice_name))
            if set(group_selection) != {row.sales_invoice_item for row in kept_rows}:
                frappe.throw(_("The selected return items do not match the original invoice."))
            return_doc.update_stock = 1
            return_doc.is_pos = 0
            return_doc.set("payments", [])
            if _has_field("Sales Invoice", "update_outstanding_for_self"):
                return_doc.update_outstanding_for_self = 0
            return_doc.remarks = _("Delivery partial return request {0} for order {1}").format(request.name, parent.name)
            _validate_cod_receivables_amount(source_doc, parent, return_doc, calculate=True)
            applications.append((source_doc, return_doc))
        for source_doc, return_doc in applications:
            _save_pos_credit_note(return_doc, application_source=source_doc, parent=parent, shift=shift)
            created_docs.append(return_doc)
            workflow_result = _sync_delivery_return_workflow(source_doc, return_doc, request_name=request.name)
    except Exception:
        frappe.db.rollback()
        raise

    return {
        "success": True,
        "name": created_docs[0].name if created_docs else "",
        "names": [doc.name for doc in created_docs],
        "credit_notes": [doc.name for doc in created_docs],
        "docstatus": 1,
        "grand_total": flt(sum(flt(doc.grand_total) for doc in created_docs), 2),
        "outstanding_amount": flt(sum(flt(doc.outstanding_amount) for doc in created_docs), 2),
        "customer": parent.customer,
        "keep_as_credit": 0,
        "credit_amount": 0,
        "delivery_return_linked": bool(workflow_result.get("linked")),
        "delivery_return_complete": bool(workflow_result.get("complete")),
        "delivery_return_pending_amount": flt(workflow_result.get("pending_amount")),
        "delivery_return_pending_items": workflow_result.get("pending_items") or [],
    }


def _create_full_delivery_group_returns(data, selections, shift):
    """Create submitted Credit Notes for a full delivery order group.

    ERPNext requires every Credit Note to point to exactly one ``return_against``
    Sales Invoice.  A customer delivery order can, however, consist of the
    original invoice plus one or more Add-on invoices.  This function validates
    one combined selection and splits it into one Credit Note per source invoice.
    """

    _require_delivery_application(data)
    source_name = str(data.get("invoice") or "").strip()
    if not source_name:
        frappe.throw(_("Select the original invoice."))

    selected_doc = frappe.get_doc("Sales Invoice", source_name)
    parent, group_docs = _get_submitted_delivery_group_docs(selected_doc)
    parent = frappe.get_doc("Sales Invoice", parent.name, for_update=True)
    _require_cod_receivables_return(parent)
    group_docs = [
        parent if doc.name == parent.name else frappe.get_doc("Sales Invoice", doc.name, for_update=True)
        for doc in group_docs
    ]

    docs_by_name = {doc.name: doc for doc in group_docs}
    item_source = {
        item.name: doc.name
        for doc in group_docs
        for item in (doc.items or [])
    }

    grouped = {}
    for raw in selections:
        raw = frappe._dict(raw or {})
        source_item = str(raw.get("source_item") or "").strip()
        qty = flt(raw.get("qty"), 6)
        if not source_item or qty <= 0:
            frappe.throw(_("The selected return items do not match the original invoice."))

        expected_invoice = item_source.get(source_item)
        if not expected_invoice:
            frappe.throw(_("A selected item does not belong to this delivery order."))
        source_invoice = str(raw.get("source_invoice") or expected_invoice).strip()
        if source_invoice != expected_invoice or source_invoice not in docs_by_name:
            frappe.throw(_("The item source invoice does not match the delivery order."))

        group_selection = grouped.setdefault(source_invoice, {})
        if source_item in group_selection:
            frappe.throw(_("Each original item can appear only once in the return selection."))
        group_selection[source_item] = frappe._dict(
            {
                "source_invoice": source_invoice,
                "source_item": source_item,
                "qty": qty,
                "box_qty": flt(raw.get("box_qty"), 6),
                "unit_qty": flt(raw.get("unit_qty"), 6),
            }
        )

    if not grouped:
        frappe.throw(_("Select at least one item to return."))

    delivery_fee_item = _get_settings().get("delivery_fee_item") or ""
    created_docs = []
    applications = []
    workflow_result = frappe._dict({"linked": False, "complete": False})

    try:
        for source_doc in group_docs:
            group_selection = grouped.get(source_doc.name, {})
            return_doc = pos_shift_posting.map_linked_return(source_doc.name, shift)
            has_returnable_items = any(abs(flt(row.qty, 6)) > 0 for row in return_doc.items)
            if has_returnable_items and not _is_unpaid_cod_source(source_doc, parent):
                frappe.throw(_("A source invoice in this delivery return is paid or has an unresolved receivable. Ask Finance to review the group."))

            # Full delivery cancellation also reverses the service fee.  It is
            # added automatically on the source invoice that contains it, even
            # when the manager did not type a quantity for that row.
            if delivery_fee_item:
                for fee_row in return_doc.items:
                    if (
                        fee_row.item_code == delivery_fee_item
                        and abs(flt(fee_row.qty, 6)) > 0
                        and fee_row.sales_invoice_item not in group_selection
                    ):
                        group_selection[fee_row.sales_invoice_item] = frappe._dict(
                            {
                                "source_invoice": source_doc.name,
                                "source_item": fee_row.sales_invoice_item,
                                "qty": abs(flt(fee_row.qty)),
                                "box_qty": abs(flt(fee_row.qty)),
                                "unit_qty": 0,
                            }
                        )

            if not group_selection:
                continue

            kept_rows = []
            for row in return_doc.items:
                selected = group_selection.get(row.sales_invoice_item)
                if not selected:
                    continue
                requested_qty = flt(selected.get("qty"), 6)
                maximum_qty = abs(flt(row.qty))
                if requested_qty - maximum_qty > 1e-9:
                    frappe.throw(
                        _("Return quantity exceeds the available quantity for {0}.").format(
                            row.item_code
                        )
                    )
                row.qty = -requested_qty
                if _has_field("Sales Invoice Item", "custom_box_qty"):
                    row.custom_box_qty = -abs(flt(selected.get("box_qty")))
                if _has_field("Sales Invoice Item", "custom_unit_qty"):
                    row.custom_unit_qty = -abs(flt(selected.get("unit_qty")))
                kept_rows.append(row)

            return_doc.set("items", kept_rows)
            if set(group_selection) != {row.sales_invoice_item for row in kept_rows}:
                frappe.throw(_("The selected return items do not match the original invoice."))

            return_doc.update_stock = 1
            return_doc.is_pos = 0
            return_doc.set("payments", [])
            if _has_field("Sales Invoice", "update_outstanding_for_self"):
                return_doc.update_outstanding_for_self = 0
            return_doc.remarks = _(
                "Full delivery return for order {0}; source invoice {1}"
            ).format(parent.name, source_doc.name)
            _validate_cod_receivables_amount(source_doc, parent, return_doc, calculate=True)
            applications.append((source_doc, return_doc))

        for source_doc, return_doc in applications:
            _save_pos_credit_note(return_doc, application_source=source_doc, parent=parent, shift=shift)
            created_docs.append(return_doc)

        if not created_docs:
            frappe.throw(_("No valid return items were selected."))

        # Link and finish the operational workflow only after all source Credit
        # Notes exist.  The workflow layer verifies the complete group before it
        # closes the order and reconciles each source invoice separately.
        workflow_result = _sync_delivery_return_workflow(parent, created_docs[-1])
    except Exception:
        frappe.db.rollback()
        raise

    return {
        "success": True,
        "name": created_docs[0].name,
        "names": [doc.name for doc in created_docs],
        "credit_notes": [doc.name for doc in created_docs],
        "docstatus": 1,
        "grand_total": flt(sum(flt(doc.grand_total) for doc in created_docs), 2),
        "outstanding_amount": flt(sum(flt(doc.outstanding_amount) for doc in created_docs), 2),
        "customer": parent.customer,
        "keep_as_credit": 0,
        "credit_amount": 0,
        "delivery_return_linked": bool(workflow_result.get("linked")),
        "delivery_return_complete": bool(workflow_result.get("complete")),
        "delivery_return_pending_amount": flt(workflow_result.get("pending_amount")),
        "delivery_return_pending_items": workflow_result.get("pending_items") or [],
    }


@frappe.whitelist(methods=["POST"])
def create_sales_return(data):
    pos_shift_posting.require_operator()
    data = frappe._dict(frappe.parse_json(data))
    if data.get("mode") == "without_invoice":
        scope = _canonical_customer_return_context(_company(data.get("company")), data.get("branch"), data.get("warehouse"))
    else:
        if not data.get("invoice"):
            frappe.throw(_("Select the original invoice."))
        original = frappe.get_doc("Sales Invoice", data.invoice)
        warehouse = original.set_warehouse or next((row.warehouse for row in original.items if row.warehouse), "")
        branch = original.get("custom_pharmacy_branch") or branch_from_canonical_warehouse(
            warehouse=warehouse, company=original.company,
        )
        scope = _canonical_pos_context(original.company, branch, warehouse)
    return pos_shift_posting.run_posting(
        "return", data, scope, lambda shift: _create_sales_return(data, shift),
    )


def _create_sales_return(data, shift):
    mode = data.get("mode") or "against_invoice"
    apply_to_original = bool(cint(data.get("apply_to_original_invoice")))
    if apply_to_original and (
        mode != "against_invoice"
        or data.get("payments")
        or cint(data.get("keep_as_credit"))
        or data.get("customer_credit_note")
    ):
        frappe.throw(_("An application to the original invoice cannot include a cash refund or customer credit."))
    selections = data.get("items") or []
    if not selections:
        frappe.throw(_("Select at least one item to return."))

    delivery_return_request = str(data.get("delivery_return_request") or "").strip()
    if mode == "against_invoice" and delivery_return_request:
        return _create_partial_delivery_group_returns(data, selections, delivery_return_request, shift)

    if mode == "against_invoice" and not delivery_return_request:
        selected_name = str(data.get("invoice") or "").strip()
        if selected_name:
            selected_doc = frappe.get_doc("Sales Invoice", selected_name)
            group_parent, group_docs = _get_submitted_delivery_group_docs(selected_doc)
            if len(group_docs) > 1 and _is_pending_delivery_return(group_parent):
                data.invoice = group_parent.name
                return _create_full_delivery_group_returns(data, selections, shift)

    source_doc = None
    delivery_return_context = False
    partial_return_context = False
    if mode == "against_invoice":
        source_name = data.get("invoice")
        if not source_name:
            frappe.throw(_("Select the original invoice."))
        source_doc = frappe.get_doc("Sales Invoice", source_name, for_update=apply_to_original)
        if apply_to_original:
            _require_cod_receivables_return(source_doc)
        delivery_return_context = _is_pending_delivery_return(source_doc)
        if delivery_return_context and not _supports_linked_paid_refund(source_doc):
            _require_delivery_application(data)
        if delivery_return_request:
            from pharma_erp.pharma_erp.delivery_partial_return import REQUEST_DOCTYPE, RETURN_TYPE_PARTIAL
            if not frappe.db.exists(REQUEST_DOCTYPE, delivery_return_request):
                frappe.throw(_("طلب المرتجع غير موجود."))
            request_doc = frappe.get_doc(REQUEST_DOCTYPE, delivery_return_request)
            if request_doc.sales_invoice != source_doc.name or request_doc.return_type != RETURN_TYPE_PARTIAL:
                frappe.throw(_("طلب المرتجع الجزئي لا يخص الفاتورة المحددة."))
            partial_return_context = True
            delivery_return_context = False

        return_doc = pos_shift_posting.map_linked_return(source_name, shift)
        source_branch = (
            source_doc.get("custom_pharmacy_branch")
            if _has_field("Sales Invoice", "custom_pharmacy_branch")
            else ""
        )
        if not source_branch:
            source_warehouse = source_doc.set_warehouse or next(
                (row.warehouse for row in source_doc.items if row.warehouse),
                "",
            )
            if source_warehouse:
                source_branch = branch_from_canonical_warehouse(
                    warehouse=source_warehouse,
                    company=source_doc.company,
                )
        if source_branch:
            _set_if_field(return_doc, "custom_pharmacy_branch", source_branch)
        selected_map = {
            row.get("source_item"): frappe._dict(row)
            for row in selections
            if row.get("source_item") and flt(row.get("qty")) > 0
        }
        if apply_to_original and (
            len(selected_map) != len(selections)
            or any(row.get("source_invoice") not in (None, "", source_doc.name) for row in selections)
        ):
            frappe.throw(_("The selected return items do not match the original invoice."))

        # Delivery cancellation/return is a full operational reversal. Include
        # the configured delivery-fee line automatically so the original
        # invoice cannot be left Partly Paid by an unreturned service charge.
        if delivery_return_context:
            delivery_fee_item = _get_settings().get("delivery_fee_item") or ""
            if delivery_fee_item:
                for fee_row in return_doc.items:
                    if fee_row.item_code == delivery_fee_item and fee_row.sales_invoice_item not in selected_map:
                        selected_map[fee_row.sales_invoice_item] = frappe._dict({
                            "source_item": fee_row.sales_invoice_item,
                            "qty": abs(flt(fee_row.qty)),
                            "box_qty": abs(flt(fee_row.qty)),
                            "unit_qty": 0,
                        })

        kept_rows = []
        for row in return_doc.items:
            selected = selected_map.get(row.sales_invoice_item)
            if not selected:
                continue
            requested_qty = flt(selected.get("qty"))
            maximum_qty = abs(flt(row.qty))
            if requested_qty - maximum_qty > 1e-9:
                frappe.throw(_("Return quantity exceeds the available quantity for {0}.").format(row.item_code))
            row.qty = -requested_qty
            if _has_field("Sales Invoice Item", "custom_box_qty"):
                row.custom_box_qty = -abs(flt(selected.get("box_qty")))
            if _has_field("Sales Invoice Item", "custom_unit_qty"):
                row.custom_unit_qty = -abs(flt(selected.get("unit_qty")))
            kept_rows.append(row)
        return_doc.set("items", kept_rows)
        if not return_doc.items:
            frappe.throw(_("No valid return items were selected."))
        if apply_to_original and set(selected_map) != {row.sales_invoice_item for row in kept_rows}:
            frappe.throw(_("The selected return items do not match the original invoice."))
        return_doc.update_stock = 1
    elif mode == "without_invoice":
        reason = (data.get("reason") or "").strip()
        if not reason:
            frappe.throw(_("Return reason is required."))
        settings = _get_settings()
        company = _company(data.get("company"))
        pos_context = _canonical_customer_return_context(
            company=company,
            branch=data.get("branch"),
            submitted_warehouse=data.get("warehouse"),
        )
        warehouse = pos_context.warehouse
        customer = data.get("customer") or settings.get("default_customer") or ""
        if not customer:
            frappe.throw(_("Select Customer."))

        return_doc = frappe.new_doc("Sales Invoice")
        return_doc.company = company
        return_doc.customer = customer
        _set_if_field(return_doc, "custom_pharmacy_branch", pos_context.branch)
        return_doc.is_return = 1
        return_doc.update_stock = 1
        return_doc.is_pos = 0
        return_doc.remarks = f"Return Without Original Invoice: {reason}"
        if warehouse:
            return_doc.set_warehouse = warehouse
        cost_center = _company_cost_center(company)
        if cost_center and _has_field("Sales Invoice", "cost_center"):
            return_doc.cost_center = cost_center
        _set_if_field(return_doc, "custom_order_type", "Walk In")

        product_return_amount = 0.0
        return_fee_amount = 0.0
        return_fee_count = 0

        for selected in selections:
            selected = frappe._dict(selected)
            item_code = selected.get("item_code")
            if not item_code:
                continue
            item = _item_context(item_code, warehouse)
            pack_size = flt(selected.get("pack_size") or item.get("custom_pack_size") or 1) or 1
            box_qty = max(0, flt(selected.get("box_qty")))
            unit_qty = max(0, flt(selected.get("unit_qty")))
            if cint(item.get("custom_box_only")):
                unit_qty = 0
            qty = flt(box_qty + unit_qty / pack_size, 6)
            if qty <= 0:
                continue
            default_rate = flt(item.get("custom_customer_price") or 0)
            rate = flt(selected.get("rate") or default_rate)
            if abs(rate - default_rate) > 0.009 and not _user_is_manager():
                frappe.throw(_("Manager permission is required to change the rate for a return without invoice."))
            if rate < 0:
                frappe.throw(_("Enter a non-negative return rate."))

            is_return_fee = item_code == "Return-Fee"
            fee_income_account = ""

            if is_return_fee:
                return_fee_count += 1
                if return_fee_count > 1:
                    frappe.throw(_("Return-Fee may only appear once."))
                if cint(frappe.db.get_value("Item", item_code, "is_stock_item")):
                    frappe.throw(_("Return-Fee must be a non-stock item."))
                if abs(box_qty - 1) > 0.000001 or unit_qty:
                    frappe.throw(_("Return-Fee must have a quantity of one box."))
                if rate <= 0:
                    frappe.throw(_("Return-Fee amount must be positive."))

                fee_income_account = frappe.db.get_value(
                    "Item Default",
                    {"parent": item_code, "company": company},
                    "income_account",
                ) or ""
                if not fee_income_account:
                    frappe.throw(_("Return-Fee income account is not configured."))

                return_fee_amount = flt(return_fee_amount + rate, 2)
                signed_rate = -rate
            else:
                product_return_amount = flt(
                    product_return_amount + qty * rate, 2
                )
                signed_rate = rate

            batch_no = selected.get("batch_no") or ""
            if cint(item.has_batch_no):
                if not batch_no or not frappe.db.exists("Batch", {"name": batch_no, "item": item_code}):
                    frappe.throw(_("Select a valid Batch for item {0}.").format(item_code))

            row = return_doc.append("items", {})
            row.item_code = item_code
            row.qty = -qty
            row.rate = signed_rate
            row.price_list_rate = (
                signed_rate if is_return_fee else (default_rate or rate)
            )
            if is_return_fee:
                row.income_account = fee_income_account
            row.warehouse = warehouse
            row.batch_no = batch_no
            if cost_center and _has_field("Sales Invoice Item", "cost_center"):
                row.cost_center = cost_center
            if _has_field("Sales Invoice Item", "custom_box_qty"):
                row.custom_box_qty = -box_qty
            if _has_field("Sales Invoice Item", "custom_unit_qty"):
                row.custom_unit_qty = -unit_qty
            if _has_field("Sales Invoice Item", "custom_pack_size"):
                row.custom_pack_size = pack_size
        if not return_doc.items:
            frappe.throw(_("No valid return items were selected."))
        if product_return_amount <= 0:
            frappe.throw(_("A product with a positive return value is required."))
        if return_fee_amount >= product_return_amount - 0.005:
            frappe.throw(_("Return-Fee must be less than the returned products value."))
    else:
        frappe.throw(_("Invalid return mode."))

    refund_payments = data.get("payments") or []
    keep_as_credit = cint(data.get("keep_as_credit", 0))
    customer_credit_note = " ".join(str(data.get("customer_credit_note") or "").split()).strip()
    if delivery_return_context and not apply_to_original and (
        bool(refund_payments) == bool(keep_as_credit)
    ):
        frappe.throw(_("Choose either a refund payment or Customer Credit for this paid invoice."))
    if len(customer_credit_note) > 500:
        frappe.throw(_("Customer credit note cannot exceed 500 characters."))

    if keep_as_credit and _is_default_pos_customer(return_doc.customer):
        if not customer_credit_note:
            frappe.throw(
                _(
                    "A detailed note is required before keeping a Cash Customer refund as customer credit. "
                    "Use a registered customer whenever the shopper must be identified."
                )
            )
        audit_note = _(
            "Cash Customer refund retained as customer credit. Note: {0}. Approved by: {1}."
        ).format(customer_credit_note, frappe.session.user)
        existing_remarks = str(return_doc.get("remarks") or "").strip()
        return_doc.remarks = f"{existing_remarks}\n{audit_note}".strip()

    # A delivery order returned before collecting from the customer is a
    # reversal of an unpaid invoice, not a new customer credit.  Preserve the
    # normal POS refund choices only when the original invoice was already paid.
    if (delivery_return_context or partial_return_context) and flt(source_doc.outstanding_amount) > 0.01:
        keep_as_credit = 0
        refund_payments = []

    # When the refund is kept as customer credit, the Credit Note must
    # maintain its own negative outstanding balance. Otherwise ERPNext
    # updates the original invoice and no reusable Customer Credit appears.
    if _has_field("Sales Invoice", "update_outstanding_for_self"):
        return_doc.update_outstanding_for_self = 1 if keep_as_credit else 0

    if mode == "without_invoice":
        if keep_as_credit and refund_payments:
            frappe.throw(_("Customer Credit cannot be combined with refund payments."))
        if not keep_as_credit:
            if not refund_payments:
                frappe.throw(_("A refund payment method is required."))
            if any(flt(p.get("amount")) <= 0 for p in refund_payments):
                frappe.throw(_("Refund payment amounts must be positive."))

    return_doc.set("payments", [])
    if refund_payments and not keep_as_credit:
        if mode == "without_invoice" and not _user_is_manager():
            frappe.throw(_("Manager permission is required for a direct refund without the original invoice."))
        return_doc.is_pos = 1
        for payment in refund_payments:
            payment = frappe._dict(payment or {})
            amount = abs(flt(payment.get("amount")))
            payment_mode = payment.get("mode_of_payment")
            if amount <= 0:
                continue
            account = _mode_of_payment_account(payment_mode, return_doc.company)
            if not account:
                frappe.throw(_("No default account is configured for {0}.").format(payment_mode))
            row = return_doc.append("payments", {})
            row.mode_of_payment = payment_mode
            row.amount = -amount
            row.account = account
    else:
        return_doc.is_pos = 0

    pos_shift_posting.bind_invoice(return_doc, shift)
    return_doc.flags.ignore_permissions = True
    try:
        if apply_to_original:
            _validate_cod_receivables_amount(source_doc, source_doc, return_doc, calculate=True)
        return_doc.insert()
        if apply_to_original:
            _validate_cod_receivables_amount(source_doc, source_doc, return_doc)

        if mode == "without_invoice":
            # ERPNext's calculated total is authoritative, including taxes
            # and rounding. Check payment before submitting the Credit Note.
            expected_refund = -flt(return_doc.grand_total, 2)
            if expected_refund <= 0:
                frappe.throw(_("Return refund total must be positive."))

            if not keep_as_credit:
                entered_refund = flt(
                    sum(flt(p.get("amount")) for p in refund_payments), 2
                )
                if abs(entered_refund - expected_refund) > 0.01:
                    frappe.throw(
                        _("Refund payments must equal the calculated return amount.")
                    )

        if cint(data.get("submit", 1)):
            with pos_shift_posting.submit_invoice_children(return_doc):
                return_doc.submit()

        workflow_result = frappe._dict({"linked": False, "complete": False})
        if source_doc:
            # Do not validate the source outstanding before commit. ERPNext can
            # still expose the pre-return outstanding inside this transaction,
            # which would roll back a valid final Credit Note. The workflow is
            # finalized from submitted item quantities instead.
            workflow_result = _sync_delivery_return_workflow(source_doc, return_doc, request_name=delivery_return_request)
    except Exception:
        frappe.db.rollback()
        raise
    finally:
        return_doc.flags.ignore_permissions = False

    return {
        "success": True,
        "name": return_doc.name,
        "docstatus": return_doc.docstatus,
        "grand_total": return_doc.grand_total,
        "outstanding_amount": return_doc.outstanding_amount,
        "customer": return_doc.customer,
        "keep_as_credit": keep_as_credit,
        "credit_amount": abs(flt(return_doc.outstanding_amount)) if keep_as_credit else 0,
        "customer_credit_note": customer_credit_note if keep_as_credit else "",
        "delivery_return_linked": bool(workflow_result.get("linked")) if source_doc else False,
        "delivery_return_complete": bool(workflow_result.get("complete")) if source_doc else False,
        "delivery_return_pending_amount": flt(workflow_result.get("pending_amount")) if source_doc else 0,
        "delivery_return_pending_items": workflow_result.get("pending_items") if source_doc else [],
    }

# BEGIN STEP2B POS LOCATION CONTROL R1
@frappe.whitelist(methods=["POST"])
def save_invoice(data):
    pos_shift_posting.require_operator()
    data = frappe._dict(frappe.parse_json(data))
    context = _prepare_invoice_context(data)
    return pos_shift_posting.run_posting(
        "sale", data, context, lambda shift: _save_invoice_with_location_control(data, context, shift),
    )


def _save_invoice_with_location_control(data, context, shift):
    from pharma_erp.pharma_erp.pos_location_control import (
        _payload as _location_payload,
        apply_submitted_pos_invoice,
        assert_payload_ready_for_submit,
        location_control_enabled,
    )

    location_payload = _location_payload(data)
    enabled = location_control_enabled()

    if enabled and cint(location_payload.get("submit")):
        assert_payload_ready_for_submit(location_payload)

    result = _save_invoice_without_location_control(data, context, shift)

    result_name = (result or {}).get("name") if hasattr(result, "get") else None
    if enabled and result_name:
        result_docstatus = cint(frappe.db.get_value("Sales Invoice", result_name, "docstatus") or 0)
        if result_docstatus == 1:
            location_result = apply_submitted_pos_invoice(result_name)
            if hasattr(result, "__setitem__"):
                result["location_control"] = location_result

    return result
# END STEP2B POS LOCATION CONTROL R1

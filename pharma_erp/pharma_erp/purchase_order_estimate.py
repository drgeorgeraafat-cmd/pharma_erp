"""Estimated PO rates from actual submitted invoices, in company currency."""

import frappe
from frappe import _
from frappe.utils import flt


RATE_FIELDS = (
    "rate", "price_list_rate", "last_purchase_rate", "discount_percentage", "discount_amount",
    "margin_type", "margin_rate_or_amount", "rate_with_margin", "pricing_rules",
)


def latest_actual_rates(company, item_codes):
    codes = sorted({code for code in item_codes if code})
    if not company or not codes:
        return {}
    bonus_filter = (
        "AND COALESCE(i.custom_is_bonus_item, 0) = 0"
        if frappe.get_meta("Purchase Invoice Item").has_field("custom_is_bonus_item") else ""
    )
    rows = frappe.db.sql(
        f"""SELECT item_code, stock_uom, base_stock_rate
            FROM (
                SELECT i.item_code, i.stock_uom, i.base_net_rate / i.conversion_factor AS base_stock_rate,
                       ROW_NUMBER() OVER (PARTITION BY i.item_code ORDER BY p.posting_date DESC,
                           p.posting_time DESC, p.creation DESC, p.name DESC, i.idx) AS purchase_rank
                FROM `tabPurchase Invoice` p
                JOIN `tabPurchase Invoice Item` i ON i.parent = p.name
                JOIN `tabItem` item ON item.name = i.item_code AND item.stock_uom = i.stock_uom
                WHERE p.company = %(company)s AND p.docstatus = 1
                  AND COALESCE(p.is_return, 0) = 0 AND COALESCE(p.is_internal_supplier, 0) = 0
                  AND i.item_code IN %(codes)s AND i.qty > 0 AND i.conversion_factor > 0
                  AND i.base_net_rate > 0 AND COALESCE(i.is_free_item, 0) = 0 {bonus_filter}
            ) ranked WHERE purchase_rank = 1""",
        {"company": company, "codes": tuple(codes)}, as_dict=True,
    )
    return {row.item_code: row for row in rows}


def uses_estimate(doc, row):
    # Preserve native workflows with a contractual price source.
    return not (doc.get("is_internal_supplier") or doc.get("is_subcontracted") or
                row.get("supplier_quotation_item") or row.get("blanket_order") or row.get("is_free_item"))


def estimate_in_uom(actual, stock_uom, factor, exchange=1):
    if actual and stock_uom == actual.stock_uom and flt(factor) > 0 and flt(exchange) > 0:
        return flt(actual.base_stock_rate) * flt(factor) / flt(exchange)
    return None


def apply_estimates(doc, rows, rates=None):
    rows = [row for row in rows if uses_estimate(doc, row)]
    if rates is None:
        rates = latest_actual_rates(doc.company, (row.item_code for row in rows))
    changed = False
    for row in rows:
        actual = rates.get(row.item_code)
        if not actual:
            row.last_purchase_rate = None
            continue
        rate = estimate_in_uom(actual, row.stock_uom, row.conversion_factor, doc.conversion_rate)
        if rate is None:
            frappe.throw(_("Cannot convert the last actual purchase rate for {0}. Check the purchase UOM and exchange rate.").format(row.item_code))
        rate = flt(rate, row.precision("rate"))
        row.update(dict(rate=rate, price_list_rate=rate, last_purchase_rate=rate, discount_percentage=0,
                        discount_amount=0, margin_type=None, margin_rate_or_amount=0, rate_with_margin=0,
                        pricing_rules=None))
        changed = True
    return changed


def is_quantity_change(current, prior):
    return flt(current.get("qty")) != flt(prior.qty) and all(
        current.get(field) == prior.get(field)
        for field in ("item_code", "stock_uom", "uom", "material_request", "material_request_item")
    ) and flt(current.get("conversion_factor")) == flt(prior.conversion_factor)


def preserve_saved_rates(doc, before):
    if not before or any(doc.get(f) != before.get(f) for f in ("company", "supplier", "currency", "conversion_rate")):
        return False
    previous = {row.name: row for row in before.items}
    changed = False
    for row in doc.items:
        prior = previous.get(row.name)
        if prior and uses_estimate(doc, row) and uses_estimate(before, prior) and is_quantity_change(row, prior):
            row.update({field: prior.get(field) for field in RATE_FIELDS})
            changed = True
    return changed

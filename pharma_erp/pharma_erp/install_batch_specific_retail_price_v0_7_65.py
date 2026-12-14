"""Batch price readiness check retained at the v0.7.65 service path."""

import frappe
from frappe import _
from frappe.utils import cint, flt


STEP = "v0.7.65 Step 6A — Batch-Specific Retail Price Integrity"
CANONICAL_FIELD = "custom_printed_retail_price"
INVOICE_FLAG_FIELD = "custom_price_updated_from_invoice"


@frappe.whitelist()
def preview(batch_no: str = "asdasdasd") -> dict:
    meta = frappe.get_meta("Batch")
    if not meta.has_field(CANONICAL_FIELD):
        frappe.throw(_("Required Batch price field is missing: {0}").format(CANONICAL_FIELD))

    fields = ["name", "item", "expiry_date", CANONICAL_FIELD]
    missing_marked_invoice_price = 0
    if meta.has_field(INVOICE_FLAG_FIELD):
        fields.append(INVOICE_FLAG_FIELD)
        missing_marked_invoice_price = frappe.db.sql(
            """
            SELECT COUNT(*)
            FROM `tabBatch`
            WHERE custom_price_updated_from_invoice = 1
              AND COALESCE(custom_printed_retail_price, 0) <= 0
            """
        )[0][0]

    sample = frappe.db.get_value("Batch", batch_no, fields, as_dict=True) if batch_no else None
    if sample:
        sample["canonical_price"] = flt(sample.pop(CANONICAL_FIELD))
        sample["updated_from_invoice"] = cint(sample.pop(INVOICE_FLAG_FIELD, 0))
    return {
        "status": "ok",
        "step": STEP,
        "canonical_field": CANONICAL_FIELD,
        "counts": {"missing_marked_invoice_price": missing_marked_invoice_price},
        "sample_batch": sample,
        "policy": {
            "canonical_price_priority": [CANONICAL_FIELD, "Item.custom_customer_price"],
            "destructive_cleanup": False,
            "stock_ledger_impact": False,
            "gl_impact": False,
            "historical_invoice_update": False,
        },
    }


@frappe.whitelist()
def install() -> dict:
    """Validate canonical price readiness without rewriting Batch records."""
    frappe.only_for("System Manager")
    report = preview()
    if report["counts"]["missing_marked_invoice_price"]:
        frappe.throw(_("Some invoice-priced Batches have no canonical retail price."))
    return report

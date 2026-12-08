"""Apply only the additive Shortage & Procurement Core schema and Desk routes."""
import frappe

SCHEMA = (
    "pharmacy_shortage",
    "pharmacy_manual_reorder_point",
    "pharmacy_movement_snapshot",
    "pharmacy_shortage_procurement",
)


def add_indexes():
    scope = ["company", "branch", "warehouse", "item_code"]
    for doctype, fields, name in (
        ("Pharmacy Shortage", scope + ["status"], "shortage_scope_status"),
        ("Pharmacy Manual Reorder Point", scope, "manual_point_scope"),
        ("Pharmacy Movement Snapshot", scope + ["window_days", "provenance"], "movement_scope_window"),
        ("Pharmacy Shortage Procurement", ["shortage", "request_token"], "shortage_procurement_action"),
    ):
        frappe.db.add_index(doctype, fields, index_name=name)


def run():
    for name in SCHEMA:
        frappe.reload_doc("pharma_erp", "doctype", name)
    add_indexes()
    frappe.reload_doc("pharma_erp", "page", "shortage_management")
    frappe.reload_doc("pharma_erp", "report", "average_item_movement")

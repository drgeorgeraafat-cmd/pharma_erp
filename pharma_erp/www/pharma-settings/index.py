import frappe
import frappe.sessions

from pharma_erp.appearance import can_manage, configure

no_cache = 1

PLANNED = (
    ("Company and branches", "الشركة والفروع"), ("Warehouses", "المخازن"),
    ("Sales and POS", "المبيعات ونقاط البيع"), ("Procurement", "المشتريات"),
    ("Delivery", "التوصيل"), ("Payments", "المدفوعات"), ("Printing", "الطباعة"),
    ("Employees and permissions", "الموظفون والصلاحيات"), ("Notifications", "الإشعارات"),
    ("Backup and recovery", "النسخ الاحتياطي والاستعادة"), ("Audit and system health", "التدقيق وصحة النظام"),
)


def get_context(context):
    context.no_cache = 1
    if not can_manage():
        raise frappe.PermissionError
    configure(context, editing=True)
    context.planned = [entry[context.locale == "ar"] for entry in PLANNED]
    context.form_token = frappe.sessions.get_csrf_token()

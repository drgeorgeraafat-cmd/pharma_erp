"""Preserve Pharmacy POS posting receipts through routine log pruning."""

import frappe
from frappe.integrations.doctype.integration_request.integration_request import IntegrationRequest
from frappe.query_builder import Interval
from frappe.query_builder.functions import Now

from pharma_erp.pharma_erp.pos_shift_posting import SERVICE


class POSIntegrationRequest(IntegrationRequest):
    @staticmethod
    def clear_old_logs(days: int = 30):
        table = frappe.qb.DocType("Integration Request")
        unrelated = table.integration_request_service.isnull() | (table.integration_request_service != SERVICE)
        frappe.db.delete(table, filters=(table.modified < (Now() - Interval(days=days))) & unrelated)

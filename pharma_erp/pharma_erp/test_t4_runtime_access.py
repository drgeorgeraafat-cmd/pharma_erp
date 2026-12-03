"""T4 live authorization adapter: isolated fake-Frappe negative tests, no site."""
import unittest
from types import SimpleNamespace as NS
from dataclasses import replace

from pharma_erp.pharma_erp.reporting_foundation.t4_access_policy import (
    T4Request, T4AccessDenied,
)
from pharma_erp.pharma_erp.reporting_foundation.t4_runtime_access import (
    authorize_live_request, authorize_live_record, authorize_live_invoice_item,
)


class FakeDB:
    def __init__(self):
        self.user = {"enabled": 1, "user_type": "System User"}
        self.lines = {
            "itemrow": NS(parent="SI-1", item_code="ITEM-1", warehouse="Stores - C"),
            "itemrow-other": NS(parent="SI-OTHER", item_code="ITEM-1", warehouse="Stores - C"),
        }
    def get_value(self, doctype, name, fields, as_dict=False):
        if doctype == "User":
            return dict(self.user)
        if doctype == "Sales Invoice Item":
            return self.lines.get(name)
        raise RuntimeError("Unexpected database access")


class FakeFrappe:
    def __init__(self):
        self.session = NS(user="manager@example.invalid")
        self.db = FakeDB()
        self.roles = ["Accounts Manager", "Accounts User", "Sales User"]
        self.global_denied = set()
        self.doc_denied = set()
        self.docs = {
            ("Company", "Cure"): NS(name="Cure"),
            ("Branch", "Main Branch"): NS(name="Main Branch"),
            ("Item", "ITEM-1"): NS(name="ITEM-1"),
            ("Sales Invoice", "SI-1"): NS(name="SI-1",company="Cure",docstatus=1,custom_pharmacy_branch="Main Branch"),
            ("Sales Invoice", "SI-OTHER"): NS(name="SI-OTHER",company="Cure",docstatus=1,custom_pharmacy_branch="Other Branch"),
            ("Sales Invoice", "SI-LEGACY"): NS(name="SI-LEGACY",company="Cure",docstatus=1,custom_pharmacy_branch=None),
            ("Sales Invoice", "SI-DRAFT"): NS(name="SI-DRAFT",company="Cure",docstatus=0,custom_pharmacy_branch="Main Branch"),
            ("Sales Invoice", "SI-CROSS"): NS(name="SI-CROSS",company="Other",docstatus=1,custom_pharmacy_branch="Main Branch"),
            ("GL Entry", "GL-1"): NS(name="GL-1",company="Cure",voucher_type="Sales Invoice",voucher_no="SI-1",is_cancelled=0),
            ("GL Entry", "GL-JOURNAL"): NS(name="GL-JOURNAL",company="Cure",voucher_type="Journal Entry",voucher_no="JV-1",is_cancelled=0),
            ("GL Entry", "GL-CROSS"): NS(name="GL-CROSS",company="Other",voucher_type="Sales Invoice",voucher_no="SI-1",is_cancelled=0),
            ("Stock Ledger Entry", "SLE-1"): NS(name="SLE-1",company="Cure",voucher_type="Sales Invoice",voucher_no="SI-1",voucher_detail_no="itemrow",item_code="ITEM-1",warehouse="Stores - C",is_cancelled=0),
            ("Stock Ledger Entry", "SLE-ORPHAN"): NS(name="SLE-ORPHAN",company="Cure",voucher_type="Sales Invoice",voucher_no="SI-1",voucher_detail_no="itemrow-other",item_code="ITEM-1",warehouse="Stores - C",is_cancelled=0),
        }
    def get_roles(self, user):
        if user != self.session.user:
            raise RuntimeError("User mismatch")
        return self.roles
    def get_doc(self, doctype, name):
        if (doctype, name) not in self.docs:
            raise RuntimeError("Unknown document")
        return self.docs[(doctype, name)]
    def has_permission(self, doctype, *, ptype="read", doc=None, user=None):
        if user != self.session.user:
            return False
        if (doctype, ptype) in self.global_denied:
            return False
        if doc is not None and (doctype, doc.name) in self.doc_denied:
            return False
        return True


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.f = FakeFrappe()
        self.req = T4Request("Cure", "Main Branch")
    def allow(self):
        return authorize_live_request(self.req, api=self.f)[0]
    def denied_scope(self, req=None):
        with self.assertRaises(T4AccessDenied):
            authorize_live_request(req or self.req, api=self.f)
    def denied_record(self, sel, dt, name):
        with self.assertRaises(T4AccessDenied):
            authorize_live_record(sel, dt, name, api=self.f)

    def test_manager_current_session_allowed_screen_only(self):
        s, p = authorize_live_request(self.req, api=self.f)
        self.assertEqual(s.user, self.f.session.user)
        self.assertEqual(p.allowed_modes, frozenset({"screen"}))
        self.assertFalse(p.legacy_company_grants)
    def test_mixed_roles_without_manager_denied(self):
        self.f.roles = ["Accounts User", "Sales User", "System Manager"]
        self.denied_scope()
    def test_admin_never_auto_granted(self):
        self.f.session.user = "Administrator"
        self.denied_scope()
    def test_guest_denied(self):
        self.f.session.user = "Guest"
        self.denied_scope()
    def test_disabled_user_denied(self):
        self.f.db.user["enabled"] = 0
        self.denied_scope()
    def test_website_user_denied(self):
        self.f.db.user["user_type"] = "Website User"
        self.denied_scope()
    def test_export_print_disabled(self):
        for mode in ("export", "print"):
            with self.subTest(mode=mode):
                self.denied_scope(replace(self.req, mode=mode))
    def test_legacy_never_opened_by_company_permission(self):
        self.denied_scope(replace(self.req, branch="__NOT_ATTRIBUTABLE__"))
    def test_all_branches_denied(self):
        self.denied_scope(replace(self.req, branch="All Branches"))
    def test_warehouse_filter_denied_without_proven_mapping(self):
        self.denied_scope(replace(self.req, warehouse="Stores - C"))
    def test_source_read_permission_required(self):
        self.f.global_denied.add(("GL Entry", "read"))
        self.denied_scope()
    def test_report_permission_required(self):
        self.f.global_denied.add(("Sales Invoice", "report"))
        self.denied_scope()
    def test_company_doc_read_required(self):
        self.f.doc_denied.add(("Company", "Cure"))
        self.denied_scope()
    def test_branch_doc_read_required(self):
        self.f.doc_denied.add(("Branch", "Main Branch"))
        self.denied_scope()
    def test_invoice_per_record_allowed(self):
        authorize_live_record(self.allow(), "Sales Invoice", "SI-1", api=self.f)
    def test_invoice_per_record_permission_denied(self):
        s = self.allow()
        self.f.doc_denied.add(("Sales Invoice", "SI-1"))
        self.denied_record(s, "Sales Invoice", "SI-1")
    def test_legacy_invoice_is_denied(self):
        self.denied_record(self.allow(), "Sales Invoice", "SI-LEGACY")
    def test_foreign_branch_denied(self):
        self.denied_record(self.allow(), "Sales Invoice", "SI-OTHER")
    def test_foreign_company_denied(self):
        self.denied_record(self.allow(), "Sales Invoice", "SI-CROSS")
    def test_draft_invoice_denied(self):
        self.denied_record(self.allow(), "Sales Invoice", "SI-DRAFT")
    def test_real_gl_with_si_link_allowed(self):
        authorize_live_record(self.allow(), "GL Entry", "GL-1", api=self.f)
    def test_journal_entry_cannot_inherit_branch(self):
        self.denied_record(self.allow(), "GL Entry", "GL-JOURNAL")
    def test_gl_company_mismatch_denied(self):
        self.denied_record(self.allow(), "GL Entry", "GL-CROSS")
    def test_actual_sle_link_allowed(self):
        authorize_live_record(self.allow(), "Stock Ledger Entry", "SLE-1", api=self.f)
    def test_orphan_sle_denied(self):
        self.denied_record(self.allow(), "Stock Ledger Entry", "SLE-ORPHAN")
    def test_invoice_item_member_allowed(self):
        authorize_live_invoice_item(self.allow(), "SI-1", "itemrow", api=self.f)
    def test_invoice_item_other_parent_denied(self):
        with self.assertRaises(T4AccessDenied):
            authorize_live_invoice_item(self.allow(), "SI-1", "itemrow-other", api=self.f)
    def test_session_switch_denied_after_selection(self):
        s = self.allow()
        self.f.session.user = "another@example.invalid"
        self.denied_record(s, "Sales Invoice", "SI-1")
    def test_revoked_role_denied_after_selection(self):
        s = self.allow()
        self.f.roles = ["Accounts User"]
        self.denied_record(s, "Sales Invoice", "SI-1")
    def test_revoked_company_denied_after_selection(self):
        s = self.allow()
        self.f.doc_denied.add(("Company", "Cure"))
        self.denied_record(s, "Sales Invoice", "SI-1")

if __name__ == "__main__":
    unittest.main()

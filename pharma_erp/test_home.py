"""Home navigation contracts. No site, user creation or database writes."""

import json
import unittest
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from urllib.parse import unquote

import frappe

from pharma_erp import home_navigation
from pharma_erp.home_catalog import DESK_PATHS, QUICK_ACCESS, SECTIONS

page = import_module("pharma_erp.www.pharma-home.index")
links = [link for section in SECTIONS for link in section.links]


class HomeContracts(unittest.TestCase):
    def test_catalog_matches_installed_source(self):
        root = Path(__file__).parent / "pharma_erp"

        def names(kind):
            return {json.loads(f.read_text())[kind + "_name"] for f in (root / kind).glob("*/*.json")}

        self.assertEqual(len({g.id for g in SECTIONS}), 9)
        self.assertEqual(len({link.id for link in links}), 41)
        self.assertEqual({link.target for link in links if link.kind == "page"}, names("page"))
        reports = {link.target for link in links if link.kind == "report"}
        self.assertEqual(reports, names("report") - {"Daily Branch Operations Summary"})
        self.assertEqual(len(DESK_PATHS), 37)
        self.assertTrue(set(QUICK_ACCESS) <= {link.id for link in links})
        for link in links:
            self.assertTrue(link.ar and link.en)
            if link.kind == "report":
                self.assertNotIn(" ", link.url("ar"))
                self.assertEqual(unquote(link.url("ar")), "/app/query-report/" + link.target)
            if link.kind == "personnel":
                self.assertTrue(link.url("ar").startswith("/pharmacy-personnel?locale=ar"))

    def test_staff_boundary_and_restricted_landing(self):
        with patch.object(home_navigation, "frappe") as api, patch(
            "pharma_erp.pharma_erp.stock_operator_access.operator_profile"
        ) as restricted:
            api.session.user = "Guest"
            self.assertFalse(home_navigation.staff_access())
            api.session.user = "staff"
            restricted.return_value = True
            self.assertFalse(home_navigation.staff_access())
            api.db.exists.assert_not_called()
            restricted.return_value = False
            api.db.exists.return_value = None
            self.assertFalse(home_navigation.staff_access())
            api.db.exists.assert_called_with("User", {"name": "staff", "enabled": 1, "user_type": "System User"})

    def test_no_discovery_without_staff_access(self):
        with patch.object(page, "staff_access", return_value=False), patch.object(page, "navigation") as nav:
            with self.assertRaises(frappe.PermissionError):
                page.get_context(NS())
            nav.assert_not_called()

    def test_desk_header_contains_only_filtered_desk_destinations_and_appearance(self):
        context = NS(locale="ar", brand_json='{"name_ar":"صيدلية"}')
        groups = [{"links": [{"url": url} for url in (
            "/app/item", "/pharma-settings?locale=ar", "/pharmacy-personnel?locale=ar",
        )]}]
        with patch.object(page, "frappe") as api, patch.object(page, "staff_access", return_value=True), \
                patch.object(page, "configure"), patch.object(page, "navigation", return_value=(groups, [])):
            api.form_dict = {"desk_header": "1"}
            page.get_context(context)
            api.sessions.get_csrf_token.assert_not_called()
        self.assertEqual(json.loads(context.desk_header), {
            "paths": ["/app/item"], "brand": {"name_ar": "صيدلية"},
        })
        self.assertTrue(context.no_cache)

    def test_desk_hook_supports_workspace_entry_without_changing_landing(self):
        with patch.object(home_navigation, "frappe") as api, patch.object(home_navigation, "staff_access") as staff:
            for path in ["/app", "/app/pharmacy", "/app/query-report/Daily Branch Operations Summary", *DESK_PATHS]:
                api.local.request.path = path
                boot = {"home_page": "existing"}
                staff.return_value = True
                home_navigation.desk_return(boot)
                self.assertTrue(boot["pharma_home_enabled"])
                self.assertEqual(boot.get("pharma_home_entry"), path if path in DESK_PATHS else None)
                self.assertEqual(boot["home_page"], "existing")
                staff.return_value = False
                restricted = {}
                home_navigation.desk_return(restricted)
                self.assertFalse(restricted)


class Visibility(unittest.TestCase):
    def mock(self, name, **kwargs):
        p = patch.object(page, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def setUp(self):
        self.api = self.mock("frappe")
        self.mock("can_manage",return_value=False)
        self.api.local.message_log = ["existing"]
        self.api.PermissionError = frappe.PermissionError
        self.api.ValidationError = frappe.ValidationError
        self.api.DoesNotExistError = frappe.DoesNotExistError
        self.api.has_permission.return_value = False
        self.api.get_cached_doc.return_value.get_blocked_modules.return_value = []
        self.api.get_doc.return_value.module = "Pharma Erp"
        self.api.get_doc.return_value.is_permitted.return_value = True
        self.pages = self.mock("get_allowed_pages", return_value={})
        self.reports = self.mock("get_allowed_reports", return_value={})
        self.report = self.mock("get_report_doc", return_value=NS(module="Pharma Erp", ref_doctype="Item"))
        self.driver = self.mock("driver_only", return_value=False)
        self.scopes = self.mock("branch_scopes", return_value=[])

    def ids(self):
        groups, quick = page.navigation("en")
        self.quick = [link["id"] for link in quick]
        return [link["id"] for g in groups for link in g["links"]]

    def test_empty_and_personnel_reads(self):
        self.assertEqual(page.navigation("en"), ([], []))
        for only in ("Employee", "User"):
            self.api.has_permission.side_effect = lambda dt, *a, **kw: dt == only
            self.assertEqual(self.ids(), [])
        self.api.has_permission.side_effect = lambda dt, *a, **kw: kw["ignore_share_permissions"]
        self.assertEqual(self.ids(), ["personnel", "employees", "users"])
        self.api.get_list.assert_not_called()

    def test_page_metadata_and_business_guard_both_required(self):
        self.pages.return_value = {"controlled-online-order-review": {}}
        self.assertEqual(self.ids(), [])
        self.api.has_permission.side_effect = lambda dt, *a, **kw: dt == "Online Order"
        self.assertEqual(self.ids(), ["orders"])
        self.assertEqual(self.quick, ["orders"])
        self.api.get_doc.return_value.is_permitted.return_value = False
        self.assertEqual(self.ids(), [])
        self.assertEqual(self.quick, [])
        self.api.get_doc.return_value.is_permitted.return_value = True
        self.api.get_cached_doc.return_value.get_blocked_modules.return_value = ["Pharma Erp"]
        self.assertEqual(self.ids(), [])

    def test_report_and_reference_denial(self):
        self.reports.return_value = {"Average Item Movement": {}}
        self.assertEqual(self.ids(), [])
        self.api.has_permission.side_effect = lambda dt, *a, **kw: dt == "Item"
        self.assertEqual(self.ids(), ["movement"])
        self.report.side_effect = frappe.PermissionError
        self.assertEqual(self.ids(), [])
        self.report.side_effect = RuntimeError
        self.assertEqual(self.ids(), [])

    def test_scope_and_feature_switch(self):
        self.pages.return_value = {"pharmacy-pos": {}, "pharmacy-inventory-count-workstation": {}}
        with patch.object(page.pos_shift_posting, "operator_allowed", return_value=True), patch.object(
            page.inventory_count_service, "inventory_count_enabled", return_value=False
        ):
            self.assertEqual(self.ids(), [])
            self.scopes.return_value = [NS(company="one", branch="a")]
            check = self.mock("in_scope", side_effect=frappe.PermissionError)
            self.assertEqual(self.ids(), [])
            check.side_effect = None
            check.return_value = True
            self.assertEqual(self.ids(), ["pos"])
            self.assertEqual(self.quick, ["pos"])

    def test_driver_excludes_unavailable_operations(self):
        self.driver.return_value = True
        self.pages.return_value = {"delivery-management": {}, "my-deliveries": {}}
        with patch.object(page.my_deliveries, "_validate_page_access"):
            self.assertEqual(self.ids(), ["mine"])
            self.assertEqual(self.quick, ["mine"])
        self.reports.assert_not_called()
        self.scopes.assert_not_called()

    def test_rejected_probe_does_not_disclose_messages(self):
        def deny():
            self.api.local.message_log.append("private")
            raise frappe.PermissionError

        self.assertFalse(page.checked(deny))
        self.assertEqual(self.api.local.message_log, ["existing"])

    def test_unknown_locale_and_unavailable_workspace(self):
        self.api.form_dict = {"locale": "unknown"}
        self.api.local.lang = "ar"
        self.mock("staff_access", return_value=True)
        self.mock("get_workspace_sidebar_items", side_effect=frappe.PermissionError)
        context = NS()
        page.get_context(context)
        self.assertEqual(context.locale, "ar")
        self.assertFalse(context.workspace)
        self.assertEqual(context.no_cache, 1)

    def test_native_master_data_checks_and_settings_are_separate(self):
        self.api.has_permission.side_effect = lambda dt, *args, **kwargs: dt == "Item"
        meta = self.api.get_meta.return_value
        meta.istable = meta.issingle = False
        meta.get.return_value = False
        meta.module = "Stock"
        self.assertEqual(self.ids(), ["items"])
        self.assertEqual(self.quick, [])
        self.api.get_cached_doc.return_value.get_blocked_modules.return_value = ["Stock"]
        self.assertEqual(self.ids(), [])
        with patch.object(page, "can_manage", return_value=True):
            self.assertEqual(self.ids(), ["settings"])
            self.assertEqual(self.quick, [])

    def test_branch_requires_one_readable_active_link(self):
        self.api.has_permission.return_value = True
        row = frappe._dict(branch="Example")
        self.api.get_list.return_value = [row, row]
        self.assertEqual(page.own_branch(), "")
        self.api.get_list.return_value = [row]
        self.assertEqual(page.own_branch(), "Example")
        self.api.has_permission.side_effect = lambda *args, **kwargs: "doc" not in kwargs
        self.assertEqual(page.own_branch(), "")

    def test_unknown_master_data_is_hidden(self):
        self.api.has_permission.side_effect = lambda dt, *args, **kwargs: dt == "Supplier"
        self.api.get_meta.side_effect = frappe.DoesNotExistError
        self.assertEqual(self.ids(), [])

import re
import sqlite3
import unittest
from unittest.mock import Mock, patch

import frappe

from pharma_erp.pharma_erp import sales_commitments, unified_stock_availability as availability
from pharma_erp.pharma_erp.report.warehouse_sellable_availability import (
    warehouse_sellable_availability as report,
)


CONTEXT = frappe._dict(company="Cure", warehouse="Stores - C")


def item(code, actual=0, batch=False, safety_stock=0):
    return frappe._dict(
        name=code, actual_qty=actual, has_batch_no=batch, safety_stock=safety_stock,
        disabled=0, is_stock_item=1, stock_uom="Box", bin_stock_uom="",
    )


class CatalogScopeTest(unittest.TestCase):
    def test_active_readable_stock_uses_bin_or_company_warehouse_default(self):
        # Local in-memory data exercises the report's actual SQL without site writes.
        fixture = """
          WITH tabItem(name,stock_uom,has_batch_no,is_stock_item,disabled,safety_stock,end_of_life) AS (
              VALUES ('With Bin','Strip',0,1,0,0,NULL),
                     ('Zero Bin','Box',0,1,0,0,NULL),
                     ('No Bin','Box',0,1,0,0,NULL),
                     ('Disabled','Box',0,1,1,0,NULL),
                     ('Service','Box',0,0,0,0,NULL),
                     ('Other Warehouse','Box',0,1,0,0,NULL),
                     ('Other Company','Box',0,1,0,0,NULL),
                     ('Unreadable','Box',1,1,0,0,NULL),
                     ('Unassigned','Box',0,1,0,0,NULL),
                     ('End of Life','Box',0,1,0,0,'2026-12-03')
          ), tabBin(name,item_code,warehouse,actual_qty,stock_uom) AS (
              VALUES ('B1','With Bin','Stores - C',6.25,'Strip'),
                     ('B2','Zero Bin','Stores - C',0,'Box'),
                     ('B3','Unreadable','Stores - C',2,'Box'),
                     ('B4','Other Warehouse','Other - C',5,'Box')
          ), `tabItem Default`(parent,parenttype,parentfield,company,default_warehouse) AS (
              VALUES ('No Bin','Item','item_defaults','Cure','Stores - C'),
                     ('Disabled','Item','item_defaults','Cure','Stores - C'),
                     ('Service','Item','item_defaults','Cure','Stores - C'),
                     ('Other Warehouse','Item','item_defaults','Cure','Other - C'),
                     ('Other Company','Item','item_defaults','Other Co','Stores - C'),
                     ('End of Life','Item','item_defaults','Cure','Stores - C')
          )
        """
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row

        def sql(query, params, as_dict):
            query = re.sub(r"%\((\w+)\)s", r":\1", query)
            return [frappe._dict(dict(row)) for row in db.execute(fixture + query, params)]

        with (
            patch.object(report.frappe, "db", Mock(sql=sql)),
            patch.object(report.frappe, "get_list", return_value=(
                "SELECT name FROM tabItem WHERE disabled=0 AND is_stock_item=1 AND name<>'Unreadable'"
            )) as readable,
            patch.object(report, "nowdate", return_value="2026-12-03"),
        ):
            self.assertEqual(
                [(r.name, r.actual_qty, r.stock_uom) for r in report._catalog_page(CONTEXT, "all", 1)],
                [("No Bin", None, "Box"), ("With Bin", 6.25, "Strip"), ("Zero Bin", 0, "Box")],
            )
            self.assertEqual(
                [r.name for r in report._catalog_page(CONTEXT, "out_of_stock", 1)],
                ["No Bin", "Zero Bin"],
            )
            readable.assert_called_with(
                "Item", filters={"disabled": 0, "is_stock_item": 1}, fields=["name"],
                order_by="", limit_page_length=0, run=False,
            )


class BranchReportTest(unittest.TestCase):
    def setUp(self):
        self.docs = {}
        self.get_doc = self.start_patch(report.frappe, "get_doc", side_effect=self.get_document)
        self.start_patch(report, "_", side_effect=lambda message: message)
        self.report_access = self.start_patch(report, "get_report_doc")
        self.item_access = self.start_patch(report.frappe, "has_permission")
        self.scope = self.start_patch(report, "_canonical_context", return_value=CONTEXT)
        self.catalog = self.start_patch(report, "_catalog_page")
        self.quantities = self.start_patch(report, "get_warehouse_stock_quantities")

    def start_patch(self, target, name, **kwargs):
        replacement = patch.object(target, name, **kwargs)
        self.addCleanup(replacement.stop)
        return replacement.start()

    def get_document(self, doctype, name):
        return self.docs.setdefault((doctype, name), Mock())

    def test_single_item_still_uses_original_quantity_contract_and_columns(self):
        baseline = {
            "canonical_context": {"warehouse": "Stores - C"},
            "item": {"stock_uom": "Box"},
            "quantities": {"physical_qty": 65.5, "committed_qty": 3, "available_to_promise": 62.5},
        }
        with patch.object(report, "get_unified_stock_availability", return_value=baseline) as lookup:
            columns, rows = report.execute(dict(branch="Main Branch", item_code="000001"))
        lookup.assert_called_once_with(
            item_code="000001", branch="Main Branch", operational_role="Sales", include_open_orders=True
        )
        self.assertEqual(len(columns), 11)
        self.assertEqual(rows, [dict(baseline["quantities"], item_code="000001", warehouse="Stores - C", stock_uom="Box")])
        self.catalog.assert_not_called()

    def test_stock_statuses_are_nested_and_keep_existing_units(self):
        self.catalog.return_value = [item("Missing", actual=None), item("Negative", -6), item("Blocked", 4),
                                     item("Committed", 3), item("Available", 1.25)]
        self.quantities.return_value = {
            code: dict(physical_qty=p, item_sellable_qty=s, available_to_promise=a)
            for code, p, s, a in (
                ("Missing", 0, 0, 0), ("Negative", 0, 0, 0), ("Blocked", 4, 0, 0),
                ("Committed", 3, 3, 0), ("Available", 1.25, 1.25, 1.25),
            )
        }
        expected = {
            "out_of_stock": ["Missing", "Negative"],
            "no_sellable_stock": ["Missing", "Negative", "Blocked"],
            "no_available_to_promise": ["Missing", "Negative", "Blocked", "Committed"],
            "all": ["Missing", "Negative", "Blocked", "Committed", "Available"],
        }
        for status, codes in expected.items():
            with self.subTest(status=status):
                columns, rows, message = report.execute(dict(branch="Main Branch", stock_status=status))
                self.assertEqual([row["item_code"] for row in rows], codes)
                self.assertTrue(all(row["stock_uom"] == "Box" for row in rows))
                self.assertEqual(len(columns), 11)
                self.assertIn("negative Bin balances", message)
        self.scope.assert_called_with(branch="Main Branch", operational_role="Sales")
        self.item_access.assert_called_with("Item", "read", throw=True)
        self.report_access.assert_called_with(report.REPORT_NAME)

    def test_checks_named_scope_before_reading_catalog(self):
        for doctype, name in (("Branch", "Main Branch"), ("Company", "Cure"), ("Warehouse", "Stores - C")):
            with self.subTest(doctype=doctype):
                check = self.get_document(doctype, name).check_permission
                check.side_effect = frappe.PermissionError
                with self.assertRaises(frappe.PermissionError):
                    report.execute(dict(branch="Main Branch", warehouse="Other - C"))
                check.assert_called_with("read")
                self.catalog.assert_not_called()
                check.side_effect = None

    def test_report_role_and_item_read_are_required_before_data(self):
        for gate in (self.report_access, self.item_access):
            with self.subTest(gate=gate):
                gate.side_effect = frappe.PermissionError
                with self.assertRaises(frappe.PermissionError):
                    report.execute(dict(branch="Main Branch"))
                self.catalog.assert_not_called()
                gate.side_effect = None

    def test_request_cannot_override_branch_sales_warehouse(self):
        self.catalog.return_value = []
        report.execute(dict(branch="Main Branch", warehouse="Other - C"))
        self.scope.assert_called_once_with(branch="Main Branch", operational_role="Sales")
        self.catalog.assert_called_once_with(CONTEXT, "all", 1)
        self.quantities.assert_called_once_with([], "Stores - C")

    def test_only_catalog_page_is_evaluated_and_more_candidates_are_disclosed(self):
        self.catalog.return_value = [item(str(i)) for i in range(report.PAGE_SIZE + 1)]
        self.quantities.return_value = {
            r.name: {"physical_qty": 1} for r in self.catalog.return_value
        }
        _, rows, message = report.execute(dict(branch="Main Branch", catalog_page=2, stock_status="out_of_stock"))
        self.catalog.assert_called_once_with(CONTEXT, "out_of_stock", 2)
        self.quantities.assert_called_once_with(self.catalog.return_value[:report.PAGE_SIZE], "Stores - C")
        self.assertEqual(rows, [])
        self.assertIn("More candidates", message)


class BulkStockTest(unittest.TestCase):
    def test_bulk_uses_canonical_orders_holds_floor_and_stock_without_incoming(self):
        items = [item("No Bin", None, batch=True), item("Expired", 4, batch=True),
                 item("Promised", 3), item("Overlap", 4.75), item("Fraction", 1.25)]
        # Future stock is deliberately present in these fixture fields.
        items[0].projected_qty = 12
        items[0].ordered_qty = 12
        holds = frappe._dict(item_code="Overlap", reserved_qty=2, delivered_qty=0, voucher_type="Sales Order",
                             voucher_no="SO-1", voucher_detail_no="SO-1-L1")
        orders = [
            frappe._dict(item_code="Overlap", contribution=2.25, sales_order="SO-1", source_row="SO-1-L1"),
            frappe._dict(item_code="Promised", contribution=3, sales_order="SO-2", source_row="SO-2-L1"),
        ]
        with (
            patch.object(availability, "_active_sre_rows", return_value=[holds]) as reservations,
            patch.object(availability, "_batch_rows", return_value=[
                frappe._dict(physical_qty=4, sellable=False)
            ]) as batches,
            patch.object(availability.frappe, "get_all", return_value=[
                frappe._dict(parent="Overlap", warehouse_reorder_level=0.5)
            ]) as reorder,
            patch.object(availability.frappe, "db", Mock(sql=Mock(return_value=orders))),
            patch.object(sales_commitments, "_deduct_sales_returns", return_value=0),
            patch.object(availability, "nowdate", return_value="2026-12-03"),
        ):
            rows = availability.get_warehouse_stock_quantities(items, "Stores - C")
            availability.frappe.db.sql.assert_called_once()
        reservations.assert_called_once_with(("in", [r.name for r in items]), "Stores - C")
        reorder.assert_called_once()
        batches.assert_called_once()
        self.assertEqual(batches.call_args.args, ("Expired", "Stores - C"))
        self.assertEqual(rows["No Bin"]["available_to_promise"], 0)
        self.assertEqual(rows["Expired"]["blocked_qty"], 4)
        self.assertEqual(rows["Expired"]["item_sellable_qty"], 0)
        self.assertEqual(rows["Promised"]["item_sellable_qty"], 3)
        self.assertEqual(rows["Promised"]["available_to_promise"], 0)
        self.assertEqual(rows["Overlap"]["overlap_qty"], 2)
        self.assertEqual(rows["Overlap"]["committed_qty"], 2.25)
        self.assertEqual(rows["Overlap"]["available_to_promise"], 2)
        self.assertEqual(rows["Fraction"]["available_to_promise"], 1.25)


if __name__ == "__main__":
    unittest.main()

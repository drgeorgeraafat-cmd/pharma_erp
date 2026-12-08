import unittest
from datetime import date
from unittest.mock import patch

import frappe

from pharma_erp.pharma_erp import shortage_core as core
from pharma_erp.pharma_erp import shortage_movement as movement
from pharma_erp.pharma_erp import shortage_procurement as procurement

SCOPE = frappe._dict(company="Cure", branch="Main Branch", warehouse="Stores - C")


class QuantityTestCase(unittest.TestCase):
    def setUp(self):
        setting=patch.object(frappe,"get_system_settings",return_value="Banker's Rounding (legacy)")
        setting.start()
        self.addCleanup(setting.stop)


class CatalogSemanticsTest(QuantityTestCase):
    def test_combined_statuses_and_unknown_inbound(self):
        row = {"physical_qty": 8, "item_sellable_qty": 0, "blocked_qty": 8,
               "available_to_promise": 0, "unmet_qty": 2, "incoming_qty": None,
               "record_status": "Reviewed", "reorder_point": 0, "low_stock": True}
        f = {"physical":"positive","sellable":"blocked","atp":"zero","reorder":"low",
             "unmet":"yes","record":"active"}
        self.assertTrue(core.matches(row,f))
        self.assertFalse(core.matches(row,dict(f,incoming="no")))
        self.assertTrue(core.matches(dict(row,incoming_qty=0),dict(f,incoming="no")))

    def test_zero_and_unconfigured_remain_distinct(self):
        self.assertIsNone(core.quantity("", optional=True))
        self.assertEqual(core.quantity(0, optional=True),0)
        self.assertEqual(core.quantity("1.125"),1.125)
        row=dict(record_status=None,low_stock=False,reorder_point=None)
        self.assertTrue(core.matches(row,{"reorder":"unconfigured"}))
        self.assertFalse(core.matches(dict(row,reorder_point=0),{"reorder":"unconfigured"}))

    def test_scope_key_and_filter_bound_continuation(self):
        start=frappe._dict(name="A-100",cursor_metric=-2.75)
        token=core._encode_cursor("abc",start)
        after=core._decode_cursor("abc",token)
        self.assertEqual(after,("A-100",-2.75))
        self.assertNotEqual(core.scope_key(SCOPE,"A-100"),core.scope_key(SCOPE,"A-101"))
        self.assertNotEqual(core.scope_key(SCOPE,"A-100"),
                            core.scope_key(frappe._dict(SCOPE,warehouse="Other"),"A-100"))

    def test_sparse_batch_never_loses_a_later_match(self):
        items=[frappe._dict(name=f"I-{i:03d}",cursor_metric=None) for i in range(310)]
        f=frappe._dict(search="later")
        def candidates(scope,after,limit,**kwargs):
            return [i for i in items if not after or i.name>after[0]][:limit]
        with (patch.object(core,"catalog",side_effect=candidates),
              patch.object(core,"matching_items",side_effect=lambda batch,txt:[r for r in batch if r.name=="I-299"])):
            first=core.scan_page(SCOPE,f,enrich=False)
            second=core.scan_page(SCOPE,f,first["next_cursor"],enrich=False)
        self.assertFalse(first["rows"])
        self.assertIsNotNone(first["next_cursor"])
        self.assertEqual([r.name for r in second["rows"]],["I-299"])
        self.assertIsNone(second["next_cursor"])

    def test_inbound_and_manual_point_do_not_change_canonical_atp(self):
        quantities=dict(physical_qty=4.5, item_sellable_qty=4.5,blocked_qty=0,
                        item_after_reservation_qty=1.5, available_to_promise=.75)
        item=frappe._dict(name="A",item_name="Item A",item_group="Products",stock_uom="Box")
        with (patch.object(core,"get_warehouse_stock_quantities",return_value={"A":quantities}),
              patch.object(core,"manual_points",return_value={"A":1.5}),
              patch.object(core,"case_rows",return_value={}),
              patch.object(core,"demand_lines",return_value=[frappe._dict(item_code="A",qty=2)]),
              patch.object(core,"incoming_lines",return_value=[frappe._dict(item_code="A",qty=20)])):
            row=core.stock_rows(SCOPE,[item])[0]
        self.assertTrue(row["low_stock"])
        self.assertEqual(row["available_to_promise"],.75)
        self.assertEqual(row["incoming_qty"],20)
        self.assertEqual(row["unmet_qty"],2)


class NumericStockCatalogTest(unittest.TestCase):
    def setUp(self):
        translation = patch.object(core, "_", side_effect=lambda message: message)
        translation.start()
        self.addCleanup(translation.stop)
        messages = patch.object(frappe, "msgprint", side_effect=self._raise_validation)
        messages.start()
        self.addCleanup(messages.stop)

    @staticmethod
    def _raise_validation(message, **kwargs):
        raise frappe.ValidationError(message)

    def test_comparators_use_canonical_quantities_and_include_exact_boundaries(self):
        row = {"physical_qty": 65.5, "item_sellable_qty": 62.5, "available_to_promise": 0}
        for kind, condition, value, upper, expected in (
            ("physical", "lt", "65.5", None, False),
            ("physical", "lte", "65.5", None, True),
            ("physical", "gt", "65.5", None, False),
            ("physical", "gte", "65.5", None, True),
            ("physical", "eq", "65.50", None, True),
            ("physical", "eq", "65.5000001", None, False),
            ("physical", "between", "65.5", "66", True),
            ("physical", "between", "0", "65.5", True),
            ("physical", "between", "0", "65.499999", False),
            ("physical", "eq", "62.5", None, False),
            ("sellable", "eq", "62.5", None, True),
            ("atp", "eq", 0, None, True),
        ):
            with self.subTest(kind=kind, condition=condition, value=value, upper=upper):
                filters = dict(stock_type=kind, quantity_condition=condition, stock_quantity=value,
                               quantity_from=value, quantity_to=upper)
                self.assertEqual(core._matches_stock_quantity(row, core._stock_quantity_filter(filters)), expected)

    def test_invalid_active_conditions_are_rejected(self):
        for value in (None, "", " ", "NaN", "Infinity", "2,5", True, "1_000"):
            with self.subTest(value=value), self.assertRaises(frappe.ValidationError):
                core._stock_quantity_filter(dict(quantity_condition="eq", stock_quantity=value))
        for extra in (dict(stock_type="unknown"), dict(quantity_condition="unknown"),
                      dict(quantity_condition="between", quantity_from="2"),
                      dict(quantity_condition="between", quantity_from="2", quantity_to="1")):
            with self.subTest(extra=extra), self.assertRaises(frappe.ValidationError):
                core._stock_quantity_filter(dict({"quantity_condition": "eq", "stock_quantity": 0}, **extra))
        self.assertIsNone(core._stock_quantity_filter(dict(quantity_condition="all", stock_quantity="")))

    def test_sparse_box_matches_keep_continuation_scope_and_skip_legacy_units(self):
        items = [frappe._dict(name=f"I-{index:03d}", stock_uom="Strip" if index == 244 else "Box",
                              cursor_metric=None) for index in range(310)]
        filters = frappe._dict(search="matching name", item_group="Medicines", record="none",
                               quantity_condition="eq", stock_quantity="0")

        def catalog(scope, after, limit, bounds, **kwargs):
            self.assertEqual(bounds, (1, 10))
            self.assertLessEqual(limit, core.SCAN_BATCH + 1)
            return [item for item in items if not after or item.name > after[0]][:limit]

        def stock_rows(scope, candidates):
            return [dict(item_code=item.name, stock_uom=item.stock_uom, record_status=None,
                         physical_qty=0 if item.name >= "I-244" else 1, reorder_point=None, low_stock=False)
                    for item in candidates]

        with (patch.object(core, "catalog", side_effect=catalog),
              patch.object(core, "stock_rows", side_effect=stock_rows),
              patch.object(core, "item_group_bounds", return_value=(1, 10)) as group,
              patch.object(core, "matching_items", side_effect=lambda batch, search: [
                  item for item in batch if int(item.name[2:]) % 40
              ]) as search):
            first = core.scan_page(SCOPE, filters)
            self.assertFalse(first["rows"])
            self.assertEqual(first["scanned"], core.SCAN_LIMIT)
            self.assertIn("Stock UOM is not Box", first["quantity_notice"])
            second = core.scan_page(SCOPE, filters, first["next_cursor"])
            third = core.scan_page(SCOPE, filters, second["next_cursor"])
            self.assertEqual(len(second["rows"]), core.PAGE_SIZE)
            self.assertNotIn("I-244", [row["item_code"] for row in second["rows"]])
            self.assertEqual(second["rows"][0]["item_code"], "I-245")
            self.assertEqual(third["rows"][0]["item_code"], "I-270")
            group.assert_called_with("Medicines")
            self.assertEqual(search.call_args.args[1], "matching name")
            for change in ({"stock_quantity": "1"}, {"quantity_condition": "gt"}, {"stock_type": "atp"}):
                with self.subTest(change=change), self.assertRaises(frappe.ValidationError):
                    core.scan_page(SCOPE, frappe._dict(filters, **change), first["next_cursor"])

    def test_movement_report_keeps_current_uom_when_snapshot_used_a_different_unit(self):
        from pharma_erp.pharma_erp.report.average_item_movement import average_item_movement as report

        rows = [{"item_code": "LEGACY", "stock_uom": "Strip", "physical_qty": 19}]
        snapshot = frappe._dict(item_code="LEGACY", stock_uom="Box", period_end=date(2026, 12, 3),
                                stale=False, daily_rate=2)
        options = frappe._dict(window=30, end_date=snapshot.period_end)
        with (patch.object(report, "_", side_effect=lambda message: message),
              patch.object(report, "has_permission", return_value=False),
              patch.object(report, "get_report_doc"),
              patch.object(core, "scope_for", return_value=SCOPE),
              patch.object(core, "scan_page", return_value={"rows": rows, "scanned": 1, "next_cursor": None}),
              patch.object(movement, "movement_options", return_value=options),
              patch.object(movement, "read_snapshots", return_value=[snapshot])):
            columns, result, _ = report.execute(SCOPE)
        self.assertEqual(next(col for col in columns if col["fieldname"] == "stock_uom")["fieldtype"], "Data")
        self.assertEqual(result[0]["stock_uom"], "Strip")
        self.assertEqual(result[0]["physical_qty"], 19)
        self.assertNotIn("daily_rate", result[0])


class MovementRulesTest(QuantityTestCase):
    end=date(2026,12,3)

    def test_partial_observations_and_signed_returns(self):
        events=[
            frappe._dict(posting_date=date(2026,11,29),qty=8,is_return=False,exception=False),
            frappe._dict(posting_date=date(2026,12,1),qty=1.25,is_return=False,exception=False),
            frappe._dict(posting_date=date(2026,12,3),qty=2.5,is_return=True,exception=False),
            frappe._dict(posting_date=date(2026,12,2),qty=10,is_return=True,exception=True),
        ]
        result=movement.window_facts(90,self.end,date(2026,12,1),events,date(2026,12,2))
        self.assertEqual((result["gross_qty"],result["return_qty"],result["net_qty"]),(1.25,2.5,-1.25))
        self.assertEqual(result["coverage_days"],3)
        self.assertEqual(result["monthly_rate"],-12.5)
        self.assertEqual(result["attribution_exceptions"],1)
        self.assertEqual(result["history_status"],"Provisional")
        self.assertTrue(result["stockout_observed"])

    def test_all_window_boundaries_and_zero_versus_missing_history(self):
        recent=date(2026,1,1)
        for days in movement.WINDOWS:
            available=movement.window_facts(days,self.end,recent,[])
            missing=movement.window_facts(days,self.end,None,[])
            self.assertEqual(available["coverage_days"],days)
            self.assertEqual(available["daily_rate"],0)
            self.assertEqual(missing["coverage_days"],0)
            self.assertEqual(missing["history_status"],"Insufficient history")
            self.assertIsNone(missing["daily_rate"])

    def test_return_scope_uses_original_and_flags_bad_links(self):
        back=frappe._dict(is_return=1,return_against="SALE",original="SALE",qty=.25,
                          warehouse="Quarantine",branch="Other",original_warehouse="Stores - C",
                          original_branch="Main Branch")
        self.assertEqual(movement.classify_sale(SCOPE,back),"included")
        self.assertEqual(movement.classify_sale(SCOPE,frappe._dict(back,original=None)),"exception")
        self.assertEqual(movement.classify_sale(SCOPE,frappe._dict(back,original_warehouse="Other")),"other")
        standalone=frappe._dict(back,return_against=None,warehouse="Stores - C",branch="Main Branch")
        self.assertEqual(movement.classify_sale(SCOPE,standalone),"included")

    def test_production_has_no_implicit_coverage(self):
        with (patch.object(movement,"source_provenance",return_value="Production"),
              patch.object(movement.frappe,"conf",{})):
            self.assertIsNone(movement.coverage_start(SCOPE))
        with (patch.object(movement,"source_provenance",return_value="Production"),
              patch.object(movement.frappe,"conf",{"shortage_movement_production_start":{"Main Branch":"2026-12-01"}})):
            self.assertEqual(movement.coverage_start(SCOPE),date(2026,12,1))

    def test_later_authorized_item_coverage_trims_early_days(self):
        cutoff=date(2026,11,1)
        starts={"Main Branch":{"Stores - C":{"A":"2026-12-01"}}}
        with (patch.object(movement,"source_provenance",return_value="Production"),
              patch.object(movement.frappe,"conf",{"shortage_movement_item_start":starts})):
            start=movement.item_coverage_start(SCOPE,"A",cutoff)
            self.assertEqual(movement.item_coverage_start(SCOPE,"B",cutoff),cutoff)
            self.assertEqual(movement.window_facts(90,self.end,start,[])["coverage_days"],3)


class ProcurementMathTest(QuantityTestCase):
    def test_partial_receipts_and_unplaced_balance_are_counted_once(self):
        submitted=frappe._dict(stock_qty=10,ordered_qty=7,docstatus=1,status="Partially Ordered")
        self.assertEqual(procurement.remaining_purchase_qty(submitted,2.25),5.25)
        self.assertEqual(procurement.remaining_purchase_qty(frappe._dict(submitted,status="Stopped"),2.25),2.25)

    def test_deleted_rejected_and_cancelled_drafts_release_quantities(self):
        draft=frappe._dict(stock_qty=2.25,ordered_qty=0,docstatus=0,status="Draft")
        self.assertEqual(procurement.remaining_purchase_qty(draft,0),2.25)
        self.assertEqual(procurement.remaining_purchase_qty(frappe._dict(draft,status="Rejected"),0),0)
        self.assertEqual(procurement.remaining_purchase_qty(frappe._dict(draft,docstatus=2,status="Cancelled"),0),0)
        self.assertEqual(procurement.remaining_purchase_qty(frappe._dict(draft,docstatus=None,stock_qty=None),0),0)


class ManualQuantityWorkflowTest(QuantityTestCase):
    def test_checkbox_keeps_unset_separate_from_zero_and_rejects_hidden_values(self):
        self.assertIsNone(procurement.manual_quantity(0, ""))
        self.assertIsNone(procurement.manual_quantity("0", "0.00"))
        self.assertEqual(procurement.manual_quantity("1", "0"), 0)
        self.assertEqual(procurement.manual_quantity(1, "2.25"), 2.25)
        with (patch.object(procurement, "_", side_effect=lambda text: text),
              patch.object(core, "_", side_effect=lambda text: text),
              patch.object(frappe, "throw", side_effect=frappe.ValidationError)):
            for flag, value in ((0, "5"), (0, "0.00000001"), (1, ""), (1, "-1"), (1, "NaN"), ("bad", "0")):
                with self.subTest(flag=flag, value=value), self.assertRaises(frappe.ValidationError):
                    procurement.manual_quantity(flag, value)

    def test_first_proposal_requires_original_item_matching_uom_and_no_history(self):
        case = frappe._dict(name="SHORTAGE-A", item_code="A", stock_uom="Box", has_manual_qty=1,
                            manual_qty=5, review_decision="Use requested item")
        item = frappe._dict(name="A", stock_uom="Box")
        self.assertEqual(procurement.first_purchase_quantity(case, item, []), 5)
        self.assertIsNone(procurement.first_purchase_quantity(frappe._dict(case, manual_qty=0), item, []))
        self.assertIsNone(procurement.first_purchase_quantity(frappe._dict(case, has_manual_qty=0), item, []))
        self.assertIsNone(procurement.first_purchase_quantity(case, frappe._dict(item, stock_uom="Strip"), []))
        for stock_uom in ("Box", "Strip"):
            alternative = frappe._dict(name="B", stock_uom=stock_uom)
            self.assertIsNone(procurement.first_purchase_quantity(
                frappe._dict(case, review_decision="Approve alternative"), alternative, []))
        for status in ("Draft", "Partially Received", "Received", "Cancelled", "Deleted", "Line removed or changed"):
            row = frappe._dict(shortage="EARLIER", requested_item="A", ordered_item="B", status=status, pending_qty=0)
            with self.subTest(status=status):
                self.assertIsNone(procurement.first_purchase_quantity(case, item, [row]))

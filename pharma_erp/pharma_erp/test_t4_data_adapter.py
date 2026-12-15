"""Pure Step 2B tests — no site, Frappe or DB access."""
from __future__ import annotations

import unittest
from decimal import Decimal

from pharma_erp.pharma_erp.reporting_foundation.t4_data_adapter import adapt_snapshot
from pharma_erp.pharma_erp.reporting_foundation.t4_profit_return_fee import (
    AMBIGUOUS, MISSING_COST, VERIFIED, T4ContractError,
)
from pharma_erp.pharma_erp.reporting_foundation.t4_live_report import measures
from pharma_erp.pharma_erp.reporting_foundation.t4_zero_cost_fifo import matches_zero_fifo, stock_gl_agrees


class T4AdapterTests(unittest.TestCase):
    def invoice(self, *, invoice="INV-1", item="DRUG", qty=1, value=300,
                stock=1, update=1, row="ITEM-1", is_return=0, branch="Main Branch"):
        return dict(
            invoice=invoice, line_id=row, company="Cure", posting_date="2026-11-20",
            docstatus=1, item_code=item, is_stock_item=stock,
            is_return=is_return, update_stock=update, stock_qty=qty,
            base_net_amount=value, warehouse="Stores - C", income_account="Sales - C",
            branch=branch,
        )

    def sle(self, *, voucher="INV-1", detail="ITEM-1", actual=-1, change=-200,
            item="DRUG", warehouse="Stores - C", name="SLE-1"):
        return dict(sle_id=name, voucher_type="Sales Invoice", voucher_no=voucher,
                    voucher_detail_no=detail, item_code=item, warehouse=warehouse,
                    actual_qty=actual, stock_value_difference=change, is_cancelled=0)

    def cogs(self, *, voucher="INV-1", amount=200, name="GL-C1"):
        return dict(gl_id=name, voucher_type="Sales Invoice", voucher_no=voucher,
                    company="Cure", account="Cost of Goods Sold - C",
                    debit=amount, credit=0, is_cancelled=0)

    def gl(self, *, voucher="INV-1", amount=25, name="GL-F1", typ="Sales Invoice"):
        return dict(gl_id=name, voucher_type=typ, voucher_no=voucher,
                    company="Cure", account="Other Income - C",
                    posting_date="2026-11-20", debit=0, credit=amount, is_cancelled=0)

    def run_adapt(self, sales, sle=(), cogs=(), gl=(), *, zero_ids=()):
        return adapt_snapshot(sales, sle, cogs, gl, company="Cure",
                             from_date="2026-11-01", to_date="2026-11-30",
                             fee_account="Other Income - C",
                             cogs_account="Cost of Goods Sold - C",
                             verified_zero_sle_ids=frozenset(zero_ids))

    def test_direct_sle_and_cogs_verify_cost(self):
        x = self.run_adapt([self.invoice()], [self.sle()], [self.cogs()])
        self.assertEqual(x.sale_lines[0].cost_status, VERIFIED)
        self.assertEqual(x.diagnostics["kernel_summary"]["product_gross_profit"], Decimal("100.00"))

    def test_missing_cost_and_no_stock_posting(self):
        x = self.run_adapt([self.invoice(update=0)], [], [])
        self.assertEqual(x.sale_lines[0].cost_status, MISSING_COST)
        self.assertIsNone(x.diagnostics["kernel_summary"]["combined_financial_impact"])

    def test_incoming_rate_is_never_used(self):
        row = self.invoice()
        row["incoming_rate"] = 200
        x = self.run_adapt([row], [], [])
        self.assertEqual(x.sale_lines[0].cost_status, MISSING_COST)

    def test_quantity_mismatch_is_ambiguous(self):
        x = self.run_adapt([self.invoice()], [self.sle(actual=-2)], [self.cogs()])
        self.assertEqual(x.sale_lines[0].cost_status, AMBIGUOUS)

    def test_cost_gl_mismatch_is_ambiguous(self):
        x = self.run_adapt([self.invoice()], [self.sle()], [self.cogs(amount=199)])
        self.assertEqual(x.sale_lines[0].cost_status, AMBIGUOUS)

    def test_no_cogs_is_ambiguous_not_zero(self):
        x = self.run_adapt([self.invoice()], [self.sle()], [])
        self.assertEqual(x.sale_lines[0].cost_status, AMBIGUOUS)

    def test_return_signed_cost(self):
        row = self.invoice(qty=-1, value=-300, is_return=1)
        x = self.run_adapt([row], [self.sle(actual=1, change=200)], [self.cogs(amount=-200)])
        self.assertEqual(x.sale_lines[0].cost_status, VERIFIED)
        self.assertEqual(x.sale_lines[0].signed_verified_cost, Decimal("-200"))
        self.assertEqual(x.diagnostics["kernel_summary"]["product_gross_profit"], Decimal("-100.00"))

    def test_fee_and_other_journal_separate(self):
        row = self.invoice(item="Return-Fee", stock=0, value=25)
        row["income_account"] = "Other Income - C"
        x = self.run_adapt([row], [], [], [self.gl(), self.gl(voucher="JV-1", amount=10, name="GL-F2", typ="Journal Entry")])
        s = x.diagnostics["kernel_summary"]
        self.assertEqual(s["return_fee_income"], Decimal("25.00"))
        self.assertEqual(s["other_income_adjustments"][0]["net_credit"], Decimal("10.00"))

    def test_nonstock_service_excluded(self):
        x = self.run_adapt([self.invoice(item="Blood Sugar Test", stock=0, value=40)])
        self.assertEqual(x.diagnostics["kernel_summary"]["nonstock_service_revenue_excluded"], Decimal("40.00"))

    def test_unattributable_branch_not_inferred(self):
        x = self.run_adapt([self.invoice(update=0, branch=None)])
        self.assertIsNone(x.sale_lines[0].branch)
        self.assertEqual(x.diagnostics["kernel_summary"]["unattributable_branch_line_count"], 1)

    def test_cross_company_rejected(self):
        row = self.invoice()
        row["company"] = "Other"
        with self.assertRaises(T4ContractError):
            self.run_adapt([row])

    def test_duplicate_sle_rejected(self):
        with self.assertRaises(T4ContractError):
            self.run_adapt([self.invoice()], [self.sle(), self.sle()])

    def test_orphan_sle_blocks_automatic_verification(self):
        x = self.run_adapt([self.invoice()], [self.sle(), self.sle(name="ORPHAN", detail="NO-LINK", actual=-1, change=-200)], [self.cogs()])
        self.assertEqual(x.sale_lines[0].cost_status, AMBIGUOUS)

    def test_multiple_stock_items_one_invoice_reconciled(self):
        rows = [self.invoice(row="ITEM-1", item="A", qty=1, value=300),
                self.invoice(row="ITEM-2", item="B", qty=2, value=150)]
        sl = [self.sle(detail="ITEM-1", item="A", actual=-1, change=-200),
              self.sle(name="SLE-2", detail="ITEM-2", item="B", actual=-2, change=-50)]
        x = self.run_adapt(rows, sl, [self.cogs(amount=250)])
        self.assertEqual([r.cost_status for r in x.sale_lines], [VERIFIED, VERIFIED])
        self.assertEqual(x.diagnostics["kernel_summary"]["product_gross_profit"], Decimal("200.00"))

    def test_multiple_stock_items_partial_evidence_not_inferred(self):
        rows = [self.invoice(row="ITEM-1", item="A"), self.invoice(row="ITEM-2", item="B")]
        x = self.run_adapt(rows, [self.sle(item="A")], [self.cogs(amount=200)])
        self.assertEqual(x.sale_lines[0].cost_status, AMBIGUOUS)
        self.assertEqual(x.sale_lines[1].cost_status, MISSING_COST)
        self.assertIsNone(x.diagnostics["kernel_summary"]["product_gross_profit"])

    def test_nonstock_bundle_with_cost_cannot_be_marked_complete(self):
        row = self.invoice(item="BUNDLE", stock=0)
        with self.assertRaises(T4ContractError):
            self.run_adapt([row], [], [self.cogs()])

    def test_orphan_packed_sle_with_nonstock_is_rejected(self):
        row = self.invoice(item="BUNDLE", stock=0)
        with self.assertRaises(T4ContractError):
            self.run_adapt([row], [self.sle(detail="PACKED-1")], [])

    def test_zero_cost_requires_attributable_stock_and_valuation_proof(self):
        x = self.run_adapt([self.invoice()], [self.sle(change=0)], [self.cogs(amount=0)])
        self.assertEqual(x.sale_lines[0].cost_status, AMBIGUOUS)
        y = self.run_adapt([self.invoice()], [], [self.cogs(amount=0)])
        self.assertEqual(y.sale_lines[0].cost_status, MISSING_COST)

    def test_verified_zero_cost_sale_without_gl(self):
        result = self.run_adapt([self.invoice()], [self.sle(change=0)], zero_ids=("SLE-1",))
        self.assertEqual(result.sale_lines[0].cost_status, VERIFIED)
        self.assertEqual(measures(result.sale_lines)["cogs"], 0)
        self.assertEqual(measures(result.sale_lines)["gross_profit"], 300)
        self.assertEqual(measures(result.sale_lines)["margin"], 100)

    def test_verified_partial_zero_cost_return(self):
        result = self.run_adapt([self.invoice(qty="-0.2", value=-60, is_return=1)],
                                [self.sle(actual="0.2", change=0)], zero_ids=("SLE-1",))
        totals = measures(result.sale_lines)
        self.assertEqual(totals["net_sales"], -60)
        self.assertEqual(totals["cogs"], 0)
        self.assertEqual(totals["gross_profit"], -60)
        self.assertEqual(totals["margin"], -100)

    def test_verified_zero_cannot_cover_missing_nonzero_gl(self):
        rows = [self.invoice(), self.invoice(row="ITEM-2")]
        sle = [self.sle(change=0), self.sle(name="SLE-2", detail="ITEM-2")]
        good = self.run_adapt(rows, sle, [self.cogs()], zero_ids=("SLE-1",))
        self.assertEqual([row.cost_status for row in good.sale_lines], [VERIFIED, VERIFIED])
        self.assertEqual(measures(good.sale_lines)["gross_profit"], 400)
        for cogs, proof in [((), ("SLE-1",)), ([self.cogs()], ())]:
            with self.subTest(cogs=cogs, proof=proof):
                denied = self.run_adapt(rows, sle, cogs, zero_ids=proof)
                self.assertIsNone(measures(denied.sale_lines)["cogs"])

    def test_zero_proof_never_converts_missing_amount_or_offsetting_values(self):
        missing = self.run_adapt([self.invoice()], [self.sle(change=None)], zero_ids=("SLE-1",))
        offset = self.run_adapt([self.invoice(qty=2)], [self.sle(change=-25), self.sle(change=25, name="SLE-2")],
                                [self.cogs(amount=0)])
        for snapshot in (missing, offset):
            self.assertIsNone(measures(snapshot.sale_lines)["gross_profit"])


class ZeroFifoEvidenceTests(unittest.TestCase):
    def setUp(self):
        identity = dict(item_code="DRUG", warehouse="Stores - C")
        self.line = dict(**identity, qty="0.2", conversion_factor=5, stock_qty=1, stock_uom="Box", is_return=0,
                         has_serial_no=0, has_batch_no=0, batch_no=None, serial_and_batch_bundle=None)
        self.previous = dict(**identity, stock_value=210, qty_after_transaction=3, stock_queue="[[2, 0], [1, 210]]")
        self.movement = dict(**identity, stock_value=210, qty_after_transaction=2, stock_queue="[[1, 0], [1, 210]]",
                             actual_qty=-1, outgoing_rate=0, stock_value_difference=0, stock_uom="Box", batch_no=None,
                             serial_and_batch_bundle=None)

    def test_zero_fifo_sale_and_return(self):
        self.assertTrue(matches_zero_fifo(self.line, self.movement, self.previous))
        returned = dict(self.line, qty="-0.04", stock_qty="-0.2", is_return=1)
        incoming = dict(self.movement, actual_qty="0.2", incoming_rate=0, qty_after_transaction="3.2",
                        stock_queue="[[2, 0], [1, 210], [0.2, 0]]")
        self.assertTrue(matches_zero_fifo(returned, incoming, self.previous))

    def test_missing_or_contradictory_valuation(self):
        for updates in (dict(stock_queue=None), dict(stock_value=200), dict(stock_value_difference=None),
                        dict(outgoing_rate=1), dict(stock_queue="[[2, 0]]"), dict(stock_uom="Strip"),
                        dict(actual_qty=-2), dict(warehouse="Other"), dict(item_code="OTHER"), dict(batch_no="WRONG")):
            with self.subTest(updates=updates):
                self.assertFalse(matches_zero_fifo(self.line, dict(self.movement, **updates), self.previous))
        paid_layer_first = dict(self.previous, stock_queue="[[1, 210], [2, 0]]")
        self.assertFalse(matches_zero_fifo(self.line, self.movement, paid_layer_first))
        self.assertFalse(matches_zero_fifo(dict(self.line, conversion_factor=1), self.movement, self.previous))

    def test_zero_value_gl_cannot_offset_or_attach_contradictory_cost_to_zero_line(self):
        postings = [dict(side="inventory", debit=0, credit=20, voucher_detail_no="PAID"),
                    dict(side="expense", debit=20, credit=0, voucher_detail_no="PAID")]
        self.assertTrue(stock_gl_agrees([self.movement], [], {"ZERO"}))
        for invalid in (postings, [*postings, dict(side="inventory", debit=20, credit=0, voucher_detail_no=None)]):
            self.assertFalse(stock_gl_agrees([self.movement], invalid, {"ZERO"}))
        mixed = [self.movement, dict(self.movement, stock_value_difference=-20)]
        self.assertTrue(stock_gl_agrees(mixed, postings, {"ZERO"}))
        self.assertFalse(stock_gl_agrees(mixed, [], {"ZERO"}))
        self.assertFalse(stock_gl_agrees(mixed, [dict(row, voucher_detail_no="ZERO") for row in postings], {"ZERO"}))


if __name__ == "__main__":
    unittest.main()

"""Source-only T4 kernel tests: no Frappe database or remote access."""
from __future__ import annotations

import unittest
from decimal import Decimal

from pharma_erp.pharma_erp.reporting_foundation.t4_profit_return_fee import (
    AMBIGUOUS,
    MISSING_COST,
    VERIFIED,
    IncomePosting,
    SaleLine,
    T4ContractError,
    classify,
)


class T4KernelTests(unittest.TestCase):
    def row(self, invoice, item, amount, **kwargs):
        args = dict(
            invoice=invoice,
            line_id=f"{invoice}:{item}",
            company="Cure",
            posting_date="2026-06-14",
            branch="Main Branch",
            item_code=item,
            is_return=False,
            is_stock_item=True,
            base_net_amount=Decimal(str(amount)),
        )
        args.update(kwargs)
        return SaleLine(**args)

    def gl(self, voucher, amount, voucher_type="Sales Invoice"):
        return IncomePosting(
            voucher_type=voucher_type,
            voucher_no=voucher,
            company="Cure",
            posting_date="2026-06-14",
            account="Other Income - C",
            net_credit=Decimal(str(amount)),
        )

    def run_kernel(self, rows, postings):
        return classify(
            rows, postings,
            company="Cure",
            from_date="2026-06-01",
            to_date="2026-06-30",
            fee_account="Other Income - C",
        )

    def test_verified_product_return_and_fee_separation(self):
        lines = [
            self.row("INV1", "DRUG", 300, cost_status=VERIFIED,
                     signed_verified_cost=Decimal("200"), cost_evidence="SLE:1"),
            self.row("RET1", "DRUG", -100, is_return=True, cost_status=VERIFIED,
                     signed_verified_cost=Decimal("-60"), cost_evidence="SLE:2"),
            self.row("RET1", "Return-Fee", 25, is_return=True, is_stock_item=False,
                     income_account="Other Income - C", line_id="RET1:fee"),
            self.row("INV2", "Blood Sugar Test", 40, is_stock_item=False),
        ]
        r = self.run_kernel(lines, [self.gl("RET1", 25)])
        self.assertEqual(r["product_gross_profit"], Decimal("60.00"))
        self.assertEqual(r["return_fee_income"], Decimal("25.00"))
        self.assertEqual(r["combined_financial_impact"], Decimal("85.00"))
        self.assertEqual(r["nonstock_service_revenue_excluded"], Decimal("40.00"))
        self.assertEqual(r["status"], "Complete")

    def test_missing_cost_never_becomes_zero(self):
        rows = [self.row(f"INV{i}", "MED", 300, cost_status=MISSING_COST)
                for i in range(9)]
        r = self.run_kernel(rows, [])
        self.assertEqual(r["unverified_stock_line_count"], 9)
        self.assertEqual(r["unverified_stock_sales_signed"], Decimal("2700.00"))
        self.assertIsNone(r["product_gross_profit"])
        self.assertIsNone(r["combined_financial_impact"])
        self.assertEqual(r["status"], "Incomplete / Not reliable")

    def test_journal_adjustment_not_return_fee(self):
        lines = [self.row("RET1", "Return-Fee", 337, is_stock_item=False,
                          is_return=True, income_account="Other Income - C")]
        postings = [self.gl("RET1", 337), self.gl("ACC-JV-2026-00200", 10, "Journal Entry")]
        r = self.run_kernel(lines, postings)
        self.assertEqual(r["return_fee_income"], Decimal("337.00"))
        self.assertTrue(r["fee_reconciled"])
        self.assertEqual(r["other_income_adjustments"][0]["net_credit"], Decimal("10.00"))

    def test_historical_negative_fee_kept_signed(self):
        r = self.run_kernel(
            [self.row("RETOLD", "Return-Fee", -1, is_stock_item=False,
                      is_return=True, income_account="Other Income - C")],
            [self.gl("RETOLD", -1)],
        )
        self.assertEqual(r["return_fee_income"], Decimal("-1.00"))
        self.assertEqual(r["unusual_historical_fee_count"], 1)

    def test_unmatched_gl_blocks_combined(self):
        r = self.run_kernel(
            [self.row("RET1", "Return-Fee", 25, is_stock_item=False,
                      income_account="Other Income - C")],
            [self.gl("RET1", 24)],
        )
        self.assertFalse(r["fee_reconciled"])
        self.assertIsNone(r["combined_financial_impact"])
        self.assertEqual(r["fee_voucher_discrepancies"][0]["difference"], Decimal("-1.00"))

    def test_zero_requires_evidence(self):
        verified = self.row("INV1", "DRUG", 100, cost_status=VERIFIED,
                            signed_verified_cost=0, cost_evidence="SLE:verified-zero")
        self.assertEqual(self.run_kernel([verified], [])["product_gross_profit"], Decimal("100.00"))
        with self.assertRaises(T4ContractError):
            self.run_kernel([self.row("INV1", "DRUG", 100, cost_status=VERIFIED,
                                      signed_verified_cost=0)], [])

    def test_ambiguous_cost_blocks_total(self):
        r = self.run_kernel([self.row("INV1", "DRUG", 100, cost_status=AMBIGUOUS)], [])
        self.assertIsNone(r["product_gross_profit"])

    def test_scope_and_duplicate_guards(self):
        row = self.row("INV1", "DRUG", 100)
        with self.assertRaises(T4ContractError):
            self.run_kernel([row, row], [])
        with self.assertRaises(T4ContractError):
            self.run_kernel([self.row("INV1", "DRUG", 100, company="Other")], [])
        with self.assertRaises(T4ContractError):
            self.run_kernel([self.row("INV1", "DRUG", 100, docstatus=0)], [])


if __name__ == "__main__":
    unittest.main()

"""EC-R1 T4 Step 4A: fail-closed internal screen presentation tests."""
from dataclasses import replace
from decimal import Decimal
import unittest

from .reporting_foundation.t4_access_policy import T4AccessDenied
from .reporting_foundation.t4_data_adapter import AdaptedSnapshot
from .reporting_foundation.t4_profit_return_fee import (
    IncomePosting, MISSING_COST, SaleLine, VERIFIED, classify,
)
from .reporting_foundation.t4_report_scope_gate import T4RawScopeCertificate
from .reporting_foundation.t4_report_presentation import build_t4_source_only_preview

COMPANY = "Cure"
BRANCH = "Main Branch"
START = "2026-11-01"
END = "2026-11-28"
FEE = "Other Income - C"


def line(*, invoice="SI-TEST", name="LINE1", item="PRODUCT", amount="100.00",
         status=VERIFIED, cost="60.00", evidence="Direct SLE:SLE-1; Invoice COGS GL:COGS", branch=BRANCH,
         is_stock=True, income=None):
    return SaleLine(
        invoice=invoice, line_id=name, company=COMPANY, branch=branch,
        posting_date="2026-11-20", item_code=item, is_return=False,
        is_stock_item=is_stock, base_net_amount=Decimal(amount),
        cost_status=status, signed_verified_cost=Decimal(cost) if cost is not None else None,
        cost_evidence=evidence, income_account=income,
    )


def fee_line(**kw):
    values = dict(item="Return-Fee", name="FEE1", amount="5.00", is_stock=False,
                  cost=None, evidence=None, status=MISSING_COST, income=FEE)
    values.update(kw)
    return line(**values)


def gl(*, invoice="SI-TEST", amount="5.00"):
    return IncomePosting("Sales Invoice", invoice, COMPANY, "2026-11-20", FEE, Decimal(amount))


def fixture(rows=None, postings=None):
    if rows is None:
        rows = (line(), fee_line())
    if postings is None:
        postings = (gl(),)
    rows, postings = tuple(rows), tuple(postings)
    snapshot = AdaptedSnapshot(
        sale_lines=rows, fee_income_postings=postings,
        diagnostics={"kernel_summary": classify(rows, postings, company=COMPANY,
          from_date=START, to_date=END, fee_account=FEE)},
    )
    cert = T4RawScopeCertificate(
        user="manager@example.test", company=COMPANY, branch=BRANCH,
        from_date=START, to_date=END, invoice_count=len({x.invoice for x in rows}),
        item_count=len(rows), sle_count=1, cogs_gl_count=1, fee_gl_count=len(postings),
    )
    return cert, snapshot


class PresentationTests(unittest.TestCase):
    def render(self, rows=None, postings=None):
        cert, snapshot = fixture(rows, postings)
        return build_t4_source_only_preview(certificate=cert, snapshot=snapshot, fee_account=FEE)

    def test_verified_three_measures(self):
        obj = self.render()
        self.assertEqual([x.value for x in obj.measures], ["40.00", "5.00", "45.00"])
        self.assertFalse(obj.report_registered)
        self.assertFalse(obj.final_acceptance)
        self.assertIn('NOT net profit', obj.disclaimer)

    def test_missing_cost_withholds_product_and_combined(self):
        obj = self.render(rows=(line(status=MISSING_COST, cost=None, evidence=None), fee_line()))
        self.assertEqual([x.value for x in obj.measures], [None,"5.00",None])
        self.assertIn(("unverified_stock_line_count", "1"), obj.diagnostics)
        self.assertIn(("unverified_stock_sales_signed", "100.00"), obj.diagnostics)

    def test_zero_cost_verified_only_with_evidence(self):
        obj = self.render(rows=(line(cost="0.00",evidence="Direct SLE:SLE; GL:COGS"),fee_line()))
        self.assertEqual(obj.measures[0].value, "100.00")

    def test_zero_cost_without_evidence_rejected(self):
        cert,snapshot=fixture()
        tampered_line=replace(snapshot.sale_lines[0], signed_verified_cost=Decimal("0.00"), cost_evidence=None)
        with self.assertRaises(T4AccessDenied):
            build_t4_source_only_preview(certificate=cert,snapshot=replace(snapshot,sale_lines=(tampered_line,*snapshot.sale_lines[1:])),fee_account=FEE)

    def test_fee_mismatch_withholds_fee_and_combined_but_preserves_verified_gp(self):
        obj=self.render(postings=(gl(amount="4.00"),))
        self.assertEqual([x.value for x in obj.measures],["40.00",None,None])
        self.assertIn("Reconciliation", obj.measures[1].state)
        self.assertIn(("fee_voucher_discrepancy_count","1"),obj.diagnostics)
        self.assertTrue(any("fee amount and combined impact withheld" in w for w in obj.warnings))

    def test_missing_invoice_linked_fee_gl_withholds_fee_and_combined(self):
        obj=self.render(postings=())
        self.assertEqual([x.value for x in obj.measures],["40.00",None,None])
        self.assertIn(("fee_voucher_discrepancy_count","1"),obj.diagnostics)

    def test_extraneous_invoice_linked_fee_gl_withholds_fee_and_combined(self):
        obj=self.render(rows=(line(),),postings=(gl(amount="3.00"),))
        self.assertEqual([x.value for x in obj.measures],["40.00",None,None])
        self.assertIn(("fee_voucher_discrepancy_count","1"),obj.diagnostics)

    def test_negative_fee_gl_mismatch_withholds_amount(self):
        obj=self.render(rows=(line(),fee_line(amount="-5.00")),postings=(gl(amount="-4.00"),))
        self.assertEqual([x.value for x in obj.measures],["40.00",None,None])
        self.assertIn("Reconciliation",obj.measures[1].state)

    def test_empty_scope_not_claimed_as_zero(self):
        obj=self.render(rows=(),postings=())
        self.assertEqual([x.value for x in obj.measures],[None,None,None])
        self.assertTrue(any('No submitted' in s for s in obj.warnings))

    def test_fee_negative_sign_retained(self):
        obj=self.render(rows=(line(),fee_line(amount="-5.00")),postings=(gl(amount="-5.00"),))
        self.assertEqual(obj.measures[1].value, "-5.00")
        self.assertEqual(obj.measures[2].value, "35.00")

    def test_nonstock_service_excluded_from_products_and_fee(self):
        service=line(name="SERVICE",item="SHIPPING",amount="40",is_stock=False,cost=None,evidence=None)
        obj=self.render(rows=(line(),fee_line(),service))
        self.assertEqual(obj.measures[0].value,"40.00")
        self.assertEqual(obj.measures[1].value,"5.00")
        self.assertIn(("excluded_nonstock_service_sales_signed","40.00"),obj.diagnostics)

    def test_unattributable_branch_refused(self):
        c,s=fixture(rows=(line(branch=None),))
        with self.assertRaises(T4AccessDenied):build_t4_source_only_preview(certificate=c,snapshot=s,fee_account=FEE)

    def test_other_branch_row_refused(self):
        c,s=fixture(rows=(line(branch="Other Branch"),))
        with self.assertRaises(T4AccessDenied):build_t4_source_only_preview(certificate=c,snapshot=s,fee_account=FEE)

    def test_certificate_item_count_mismatch_denied(self):
        c,s=fixture()
        with self.assertRaises(T4AccessDenied):build_t4_source_only_preview(certificate=replace(c,item_count=1),snapshot=s,fee_account=FEE)

    def test_certificate_invoice_count_mismatch_denied(self):
        c,s=fixture()
        with self.assertRaises(T4AccessDenied):build_t4_source_only_preview(certificate=replace(c,invoice_count=2),snapshot=s,fee_account=FEE)

    def test_certificate_fee_count_mismatch_denied(self):
        c,s=fixture()
        with self.assertRaises(T4AccessDenied):build_t4_source_only_preview(certificate=replace(c,fee_gl_count=99),snapshot=s,fee_account=FEE)

    def test_wrong_fee_posting_issuer_denied(self):
        c,s=fixture()
        bad=replace(s.fee_income_postings[0],voucher_type="Journal Entry")
        with self.assertRaises(T4AccessDenied):build_t4_source_only_preview(certificate=c,snapshot=replace(s,fee_income_postings=(bad,)),fee_account=FEE)

    def test_wrong_fee_posting_invoice_denied(self):
        c,s=fixture()
        bad=replace(s.fee_income_postings[0],voucher_no="SI-UNRELATED")
        with self.assertRaises(T4AccessDenied):build_t4_source_only_preview(certificate=c,snapshot=replace(s,fee_income_postings=(bad,)),fee_account=FEE)

    def test_stale_kernel_summary_denied(self):
        c,s=fixture()
        bad=dict(s.diagnostics);bad['kernel_summary']=dict(bad['kernel_summary'])
        bad['kernel_summary']['return_fee_income']=Decimal('999')
        with self.assertRaises(T4AccessDenied):build_t4_source_only_preview(certificate=c,snapshot=replace(s,diagnostics=bad),fee_account=FEE)

    def test_deny_unapproved_legacy_scope(self):
        c,s=fixture()
        with self.assertRaises(T4AccessDenied):build_t4_source_only_preview(certificate=replace(c,branch="__NOT_ATTRIBUTABLE__"),snapshot=s,fee_account=FEE)

    def test_deny_unapproved_all_branches_scope(self):
        c,s=fixture()
        with self.assertRaises(T4AccessDenied):build_t4_source_only_preview(certificate=replace(c,branch="All Branches"),snapshot=s,fee_account=FEE)

    def test_deny_guest_and_administrator(self):
        c,s=fixture()
        for user in ("Guest","Administrator"):
            with self.subTest(user=user),self.assertRaises(T4AccessDenied):
                build_t4_source_only_preview(certificate=replace(c,user=user),snapshot=s,fee_account=FEE)

    def test_deny_missing_certificate(self):
        _,s=fixture()
        with self.assertRaises(T4AccessDenied):build_t4_source_only_preview(certificate=None,snapshot=s,fee_account=FEE)

    def test_deny_non_tuple_rows(self):
        c,s=fixture()
        with self.assertRaises(T4AccessDenied):build_t4_source_only_preview(certificate=c,snapshot=replace(s,sale_lines=list(s.sale_lines)),fee_account=FEE)

    def test_money_format_large_values(self):
        obj=self.render(rows=(line(amount='12345.678',cost='345.678'),fee_line()))
        self.assertEqual(obj.measures[0].value,'12,000.00')

    def test_screen_only_no_report_registration_or_export(self):
        obj=self.render()
        self.assertEqual(obj.output_mode,'screen-only (not enabled)')
        self.assertFalse(hasattr(obj,'export_url'))
        self.assertFalse(hasattr(obj,'print_url'))
        self.assertFalse(obj.report_registered)
        self.assertFalse(obj.final_acceptance)


if __name__ == "__main__":
    unittest.main()

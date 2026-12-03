"""Step 4H draft-only display model tests; no database/session/network."""
from __future__ import annotations

import ast
from dataclasses import replace
import inspect
import unittest

from .reporting_foundation.t4_access_policy import T4AccessDenied
from .reporting_foundation.t4_report_presentation import PreviewMeasure, T4Preview
from .reporting_foundation import t4_draft_screen as screen


def fixture() -> T4Preview:
    return T4Preview(
        title='Product Profitability & Return-Fee — Internal Preview',
        scope=(('company','Cure'), ('branch','Main Branch'),
               ('from_date','2026-11-01'), ('to_date','2026-11-28')),
        measures=(
            PreviewMeasure('product_gross_profit','Product Gross Profit','40.00','Verified Supplied Rows',
                           'Stock products require SLE and GL evidence.'),
            PreviewMeasure('return_fee_income','Return-Fee Income (Signed)','5.00','Reconciled Supplied Rows',
                           'Signed fee income from submitted invoices.'),
            PreviewMeasure('combined_financial_impact','Combined Financial Impact','45.00','Verified Supplied Rows',
                           'Not pharmacy net profit.'),
        ),
        diagnostics=(
            ('invoice_count','1'), ('invoice_item_count','2'), ('stock_line_count','1'),
            ('unverified_stock_line_count','0'), ('unverified_stock_sales_signed','0.00'),
            ('fee_voucher_discrepancy_count','0'),
            ('excluded_nonstock_service_sales_signed','0.00'),
            ('unusual_historical_fee_count','0'), ('source_sle_count','1'),
            ('source_cogs_gl_count','1'), ('source_fee_gl_count','1'),
        ),
        warnings=('Source-only preview, NOT a registered or user-authorized financial report.',),
        output_mode='screen-only (not enabled)',
        report_registered=False,
        final_acceptance=False,
        disclaimer='Combined Financial Impact is NOT net profit. Export and print remain disabled.',
    )


def altered_measure(source: T4Preview, index: int, **changes) -> T4Preview:
    measures=list(source.measures)
    measures[index]=replace(measures[index],**changes)
    return replace(source,measures=tuple(measures))


def altered_diagnostic(source: T4Preview, key: str, value: str) -> T4Preview:
    return replace(source, diagnostics=tuple((k,value if k==key else v) for k,v in source.diagnostics))


class DraftScreenTests(unittest.TestCase):
    def render(self, preview=None):
        return screen.build_t4_unregistered_draft_screen(preview=fixture() if preview is None else preview)

    def denied(self, source):
        with self.assertRaises(T4AccessDenied):
            self.render(source)

    def test_approved_profit_report_title_with_separate_breakdown(self):
        model=self.render()
        self.assertEqual(model.title,'تقرير الأرباح')
        self.assertEqual([c.label for c in model.cards],
                         ['أرباح المنتجات','رسوم المرتجعات','إجمالي الأثر المالي'])
        self.assertEqual([c.key for c in model.cards],
                         ['product_gross_profit','return_fee_income','combined_financial_impact'])
        self.assertNotIn('Return-Fee',model.title)

    def test_fee_is_signed_retained_not_profit_discount(self):
        model=self.render()
        self.assertEqual([c.value for c in model.cards],['40.00','5.00','45.00'])
        self.assertIn('خصم من المبلغ المسترد',model.cards[1].note)
        p=altered_measure(fixture(),1,value='-5.00')
        p=altered_measure(p,2,value='35.00')
        self.assertEqual([c.value for c in self.render(p).cards],['40.00','-5.00','35.00'])

    def test_incomplete_report_still_withholds_gp_and_total(self):
        p=altered_measure(fixture(),0,state='Incomplete / Not reliable',value=None)
        p=altered_measure(p,2,state='WITHHELD — Incomplete',value=None)
        p=altered_diagnostic(p,'unverified_stock_line_count','9')
        p=replace(p,warnings=p.warnings+('Product cost evidence is incomplete.',))
        model=self.render(p)
        self.assertEqual(model.title,'تقرير الأرباح')
        self.assertEqual([c.value for c in model.cards],[None,'5.00',None])
        self.assertFalse(model.export_enabled or model.print_enabled or model.refresh_enabled)

    def test_positive_three_metrics_order_and_signed_fee(self):
        model=self.render()
        self.assertEqual([c.key for c in model.cards], ['product_gross_profit','return_fee_income','combined_financial_impact'])
        self.assertEqual([c.value for c in model.cards],['40.00','5.00','45.00'])

    def test_scope_is_company_branch_dates_read_only(self):
        model=self.render()
        self.assertEqual([(x.key,x.value,x.editable) for x in model.filters],
                         [('company','Cure',False),('branch','Main Branch',False),
                          ('from_date','2026-11-01',False),('to_date','2026-11-28',False)])

    def test_all_output_actions_hard_disabled(self):
        model=self.render()
        self.assertFalse(any((model.report_registered,model.final_acceptance,
                              model.export_enabled,model.print_enabled,model.refresh_enabled)))
        self.assertEqual(model.mode,'source-only-unregistered')

    def test_signed_negative_fee_and_combined(self):
        p=altered_measure(fixture(),1,value='-5.00')
        p=altered_measure(p,2,value='35.00')
        self.assertEqual([c.value for c in self.render(p).cards],['40.00','-5.00','35.00'])

    def test_fee_unreconciled_monetary_number_hidden(self):
        p=altered_measure(fixture(),1,state='Reconciliation / Coverage Pending')
        p=altered_measure(p,2,state='WITHHELD — Incomplete',value=None)
        p=replace(p,warnings=p.warnings+('Return-Fee income reconciliation is incomplete.',))
        m=self.render(p)
        self.assertIsNone(m.cards[1].value)
        self.assertIsNone(m.cards[2].value)

    def test_missing_cost_hides_product_and_combined(self):
        p=altered_measure(fixture(),0,state='Incomplete / Not reliable',value=None)
        p=altered_measure(p,2,state='WITHHELD — Incomplete',value=None)
        p=altered_diagnostic(p,'unverified_stock_line_count','9')
        p=replace(p,warnings=p.warnings+('Product cost evidence is incomplete.',))
        m=self.render(p)
        self.assertIsNone(m.cards[0].value)
        self.assertEqual(m.cards[1].value,'5.00')
        self.assertIsNone(m.cards[2].value)
        self.assertEqual(m.coverage_status,'Incomplete / Not reliable')

    def test_no_data_all_values_withheld(self):
        p=fixture()
        for i,state in enumerate(('Incomplete / Not reliable', 'Reconciliation / Coverage Pending','WITHHELD — Incomplete')):
            p=altered_measure(p,i,state=state,value=None)
        p=replace(p,warnings=p.warnings+('No submitted invoice items in supplied scope.',))
        self.assertEqual([c.value for c in self.render(p).cards],[None]*3)

    def test_wrong_company_denied(self):
        self.denied(replace(fixture(),scope=(('company','Other'),)+fixture().scope[1:]))

    def test_other_branch_denied(self):
        self.denied(replace(fixture(),scope=tuple((k,'Other Branch' if k=='branch' else v) for k,v in fixture().scope)))

    def test_all_branch_denied(self):
        self.denied(replace(fixture(),scope=tuple((k,'All Branches' if k=='branch' else v) for k,v in fixture().scope)))

    def test_legacy_bucket_denied(self):
        self.denied(replace(fixture(),scope=tuple((k,'__NOT_ATTRIBUTABLE__' if k=='branch' else v) for k,v in fixture().scope)))

    def test_missing_scope_field_denied(self):
        self.denied(replace(fixture(),scope=fixture().scope[:-1]))

    def test_duplicate_scope_field_denied(self):
        self.denied(replace(fixture(),scope=fixture().scope[:-1]+(fixture().scope[0],)))

    def test_dates_reversed_denied(self):
        self.denied(replace(fixture(),scope=(('company','Cure'),('branch','Main Branch'),('from_date','2026-12-01'),('to_date','2026-11-01'))))

    def test_date_over_366_days_denied(self):
        self.denied(replace(fixture(),scope=(('company','Cure'),('branch','Main Branch'),('from_date','2025-01-01'),('to_date','2026-11-01'))))

    def test_malformed_date_denied(self):
        self.denied(replace(fixture(),scope=(('company','Cure'),('branch','Main Branch'),('from_date','2026-02-30'),('to_date','2026-11-01'))))

    def test_missing_measure_denied(self):
        self.denied(replace(fixture(),measures=fixture().measures[:-1]))

    def test_reordered_measure_denied(self):
        p=fixture()
        self.denied(replace(p,measures=p.measures[::-1]))

    def test_forged_verified_value_denied(self):
        self.denied(altered_measure(fixture(),2,value='999,999.00'))

    def test_missing_cost_impossible_verified_denied(self):
        self.denied(altered_diagnostic(fixture(),'unverified_stock_line_count','9'))

    def test_fee_discrepancy_impossible_reconciled_denied(self):
        self.denied(altered_diagnostic(fixture(),'fee_voucher_discrepancy_count','1'))

    def test_missing_combined_components_denied(self):
        self.denied(altered_measure(fixture(),0,state='Incomplete / Not reliable',value=None))

    def test_withheld_gp_leak_denied(self):
        self.denied(altered_measure(fixture(),0,state='Incomplete / Not reliable',value='40.00'))

    def test_verified_amount_absent_denied(self):
        self.denied(altered_measure(fixture(),0,value=None))

    def test_not_registered_false_required(self):
        self.denied(replace(fixture(),report_registered=True))

    def test_acceptance_false_required(self):
        self.denied(replace(fixture(),final_acceptance=True))

    def test_output_mode_fixed(self):
        self.denied(replace(fixture(),output_mode='export'))

    def test_missing_diagnostics_denied(self):
        self.denied(replace(fixture(),diagnostics=fixture().diagnostics[:-1]))

    def test_extra_diagnostic_denied(self):
        self.denied(replace(fixture(),diagnostics=fixture().diagnostics+(('user_email','private'),)))

    def test_duplicate_diagnostic_denied(self):
        self.denied(replace(fixture(),diagnostics=fixture().diagnostics+(fixture().diagnostics[0],)))

    def test_invalid_count_denied(self):
        self.denied(altered_diagnostic(fixture(),'source_sle_count','-1'))

    def test_invalid_money_denied(self):
        self.denied(altered_measure(fixture(),1,value='NaN'))

    def test_unsafe_warning_absent_denied(self):
        self.denied(replace(fixture(),warnings=('Financial acceptance confirmed',)))

    def test_incomplete_warning_mandatory(self):
        p=altered_measure(fixture(),0,state='Incomplete / Not reliable',value=None)
        p=altered_measure(p,2,state='WITHHELD — Incomplete',value=None)
        self.denied(p)

    def test_object_mutation_prevented(self):
        p=fixture()
        m=self.render(p)
        with self.assertRaises(AttributeError):
            m.mode='registered'
        self.assertEqual(p,fixture())

    def test_source_only_module_has_no_frappe_or_sql_api(self):
        tree=ast.parse(inspect.getsource(screen))
        for node in ast.walk(tree):
            if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
                self.assertFalse(node.decorator_list)
            if isinstance(node,(ast.Import,ast.ImportFrom)):
                module_names=([a.name for a in node.names] if isinstance(node,ast.Import)
                              else [node.module or ''])
                self.assertFalse(any(x=='frappe' or x.startswith('frappe.') for x in module_names))
            if isinstance(node,ast.Attribute):
                self.assertNotIn(node.attr,{'whitelist','get_all','get_list','sql','db','get_doc','save','insert'})

    def test_real_existing_step4f_pipeline_preview_projects_without_changing_inputs(self):
        from unittest.mock import patch
        from .reporting_foundation import t4_report_scope_gate as gate
        from .reporting_foundation import t4_complete_internal_preview as pipeline
        from .reporting_foundation.t4_access_policy import AuthorizedSelection, VerifiedAccessContext
        from .test_t4_complete_internal_preview import example
        data=example()
        user='manager@example.test'
        selection=AuthorizedSelection(user,'Cure','Main Branch','screen',None)
        with patch.object(gate,'authorize_live_request',return_value=(selection,VerifiedAccessContext(user=user))):
            with patch.object(gate,'authorize_live_record',return_value=None):
                with patch.object(gate,'authorize_live_invoice_item',return_value=None):
                    internal=pipeline.build_t4_complete_internal_preview(**data)
        draft=self.render(internal)
        self.assertEqual([c.value for c in draft.cards],['40.00','5.00','45.00'])
        self.assertFalse(draft.report_registered)

    def test_real_existing_step4f_preview_mismatched_fee_is_withheld(self):
        from unittest.mock import patch
        from .reporting_foundation import t4_report_scope_gate as gate
        from .reporting_foundation import t4_complete_internal_preview as pipeline
        from .reporting_foundation.t4_access_policy import AuthorizedSelection, VerifiedAccessContext
        from .test_t4_complete_internal_preview import example
        data=example()
        changed=list(data['fee_gl_rows'])
        changed[0]=dict(changed[0],credit='4.00')
        data['fee_gl_rows']=tuple(changed)
        user='manager@example.test'
        selection=AuthorizedSelection(user,'Cure','Main Branch','screen',None)
        with patch.object(gate,'authorize_live_request',return_value=(selection,VerifiedAccessContext(user=user))):
            with patch.object(gate,'authorize_live_record',return_value=None):
                with patch.object(gate,'authorize_live_invoice_item',return_value=None):
                    internal=pipeline.build_t4_complete_internal_preview(**data)
        draft=self.render(internal)
        self.assertEqual(draft.cards[0].value,'40.00')
        self.assertIsNone(draft.cards[1].value)
        self.assertIsNone(draft.cards[2].value)

    def test_no_client_request_arguments(self):
        self.assertEqual(list(inspect.signature(screen.build_t4_unregistered_draft_screen).parameters),['preview'])


if __name__=='__main__':
    unittest.main()

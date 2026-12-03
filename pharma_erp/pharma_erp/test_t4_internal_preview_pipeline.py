"""Step 4B: source-only security/composition tests; never open Frappe DB."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from unittest.mock import patch
import ast
import inspect
import unittest

from .reporting_foundation import t4_report_scope_gate as gate
from .reporting_foundation import t4_internal_preview_pipeline as pipeline
from .reporting_foundation.t4_access_policy import (
    AuthorizedSelection, T4AccessDenied, VerifiedAccessContext,
)
from .reporting_foundation.t4_profit_return_fee import T4ContractError

COMPANY = 'Cure'
BRANCH = 'Main Branch'
START = '2026-11-01'
END = '2026-11-28'
COGS = 'Cost of Goods Sold - C'
FEE = 'Other Income - C'


def fixture():
    item_stock = dict(invoice='SI-100', line_id='ITEM-1', company=COMPANY,
                      branch=BRANCH, posting_date='2026-11-20', docstatus=1,
                      item_code='PROD-1', warehouse='Stores - C',
                      is_stock_item=1, is_return=0, update_stock=1,
                      stock_qty='1', base_net_amount='100.00',
                      income_account='Sales - C')
    item_fee = dict(item_stock, line_id='ITEM-FEE', item_code='Return-Fee',
                    warehouse=None, is_stock_item=0, update_stock=0,
                    stock_qty='0', base_net_amount='5.00', income_account=FEE)
    item_service = dict(item_stock, line_id='ITEM-SERV', item_code='DELIVERY-SERVICE',
                        warehouse=None, is_stock_item=0, update_stock=0,
                        stock_qty='0', base_net_amount='10.00', income_account='Services - C')
    sle = dict(sle_id='SLE-1', voucher_type='Sales Invoice', voucher_no='SI-100',
               voucher_detail_no='ITEM-1', item_code='PROD-1', warehouse='Stores - C',
               actual_qty='-1', stock_value_difference='-60.00', is_cancelled=0)
    gl_cost = dict(gl_id='GL-COST-1', voucher_type='Sales Invoice', voucher_no='SI-100',
                   company=COMPANY, account=COGS, posting_date='2026-11-20',
                   debit='60.00', credit='0.00', is_cancelled=0)
    gl_fee = dict(gl_id='GL-FEE-1', voucher_type='Sales Invoice', voucher_no='SI-100',
                  company=COMPANY, account=FEE, posting_date='2026-11-20',
                  debit='0.00', credit='5.00', is_cancelled=0)
    return dict(company=COMPANY, branch=BRANCH, from_date=START, to_date=END,
                cogs_account=COGS, fee_account=FEE,
                invoice_rows=(item_stock, item_fee, item_service),
                sle_rows=(sle,), cogs_gl_rows=(gl_cost,), fee_gl_rows=(gl_fee,))


class PipelineContractTests(unittest.TestCase):
    def setUp(self):
        self.inputs = fixture()
        self.selection = AuthorizedSelection('manager@example.test', COMPANY, BRANCH, 'screen', None)
        self.proof = VerifiedAccessContext(user=self.selection.user)
        self.denied = set()
        self.audit = []
        self.patch_request = patch.object(gate, 'authorize_live_request', side_effect=self.authorize_request)
        self.patch_record = patch.object(gate, 'authorize_live_record', side_effect=self.authorize_record)
        self.patch_item = patch.object(gate, 'authorize_live_invoice_item', side_effect=self.authorize_item)
        for p in (self.patch_request, self.patch_record, self.patch_item):
            p.start()
            self.addCleanup(p.stop)

    def authorize_request(self, request, *, api=None):
        self.audit.append(('request',request.company,request.branch,request.mode))
        if (request.company,request.branch,request.mode,request.warehouse) != (COMPANY,BRANCH,'screen',None):
            raise T4AccessDenied('request not authorized')
        return self.selection,self.proof

    def authorize_record(self, selection, doctype, docname, *, api=None):
        self.audit.append(('record',doctype,docname))
        if selection != self.selection or (doctype,docname) in self.denied:
            raise T4AccessDenied('source document denied')

    def authorize_item(self, selection, invoice, item, *, api=None):
        self.audit.append(('item',invoice,item))
        if selection != self.selection or ('Sales Invoice Item',item) in self.denied:
            raise T4AccessDenied('invoice item denied')

    def render(self):
        return pipeline.build_t4_internal_scoped_preview(**self.inputs)

    def deny(self):
        with self.assertRaises((T4AccessDenied,T4ContractError)):
            self.render()

    def test_complete_scoped_pipeline_metrics(self):
        result=self.render()
        self.assertEqual([m.value for m in result.measures],['40.00','5.00','45.00'])
        self.assertEqual(result.diagnostics[0],('invoice_count','1'))
        self.assertIn(('excluded_nonstock_service_sales_signed','10.00'),result.diagnostics)
        self.assertEqual(len(self.audit),8)  # request + invoice + 3 items + SLE + COGS + fee GL

    def test_no_registered_output(self):
        result=self.render()
        self.assertFalse(result.report_registered)
        self.assertFalse(result.final_acceptance)
        self.assertEqual(result.output_mode,'screen-only (not enabled)')
        self.assertFalse(hasattr(result,'export_url'))
        self.assertFalse(hasattr(result,'print_url'))

    def test_original_rows_are_unchanged(self):
        original=deepcopy(self.inputs)
        self.render()
        self.assertEqual(original,self.inputs)

    def test_missing_stock_cost_suppresses_profit_and_combined(self):
        self.inputs['sle_rows']=()
        self.inputs['cogs_gl_rows']=()
        m=self.render().measures
        self.assertEqual([x.value for x in m],[None,'5.00',None])
        self.assertIn('Incomplete',m[0].state)

    def test_fee_gl_mismatch_withholds_fee_and_combined(self):
        self.inputs['fee_gl_rows'][0]['credit']='4.00'
        self.assertEqual([x.value for x in self.render().measures],['40.00',None,None])

    def test_nonstock_service_only_does_not_add_profit(self):
        self.inputs['invoice_rows']=self.inputs['invoice_rows'][:2]
        self.assertEqual([x.value for x in self.render().measures],['40.00','5.00','45.00'])

    def test_empty_dataset_must_not_claim_zero(self):
        for name in ('invoice_rows','sle_rows','cogs_gl_rows','fee_gl_rows'):
            self.inputs[name]=()
        self.assertEqual([x.value for x in self.render().measures],[None,None,None])

    def test_signed_negative_fee_retained(self):
        self.inputs['invoice_rows'][1]['base_net_amount']='-5.00'
        self.inputs['invoice_rows'][1]['is_return']=1
        self.inputs['fee_gl_rows'][0]['credit']='0'
        self.inputs['fee_gl_rows'][0]['debit']='5.00'
        self.assertEqual([x.value for x in self.render().measures],['40.00','-5.00','35.00'])

    def test_unapproved_other_branch_denied(self):
        self.inputs['branch']='Other Branch'
        self.deny()

    def test_legacy_scope_denied(self):
        self.inputs['branch']='__NOT_ATTRIBUTABLE__'
        self.deny()

    def test_all_branches_denied(self):
        self.inputs['branch']='All Branches'
        self.deny()

    def test_other_company_invoice_denied(self):
        self.inputs['invoice_rows'][0]['company']='Another'
        self.deny()

    def test_invoice_denial_halts_before_financial_adapter(self):
        self.denied.add(('Sales Invoice','SI-100'))
        with patch.object(pipeline, 'adapt_snapshot', side_effect=AssertionError('ADAPTER CALLED')):
            with self.assertRaises(T4AccessDenied):
                self.render()
        self.assertEqual(self.audit[0][0],'request')

    def test_invoice_item_denial_halts_before_financial_adapter(self):
        self.denied.add(('Sales Invoice Item','ITEM-FEE'))
        with patch.object(pipeline, 'adapt_snapshot', side_effect=AssertionError('ADAPTER CALLED')):
            with self.assertRaises(T4AccessDenied):
                self.render()

    def test_sle_denial_halts_before_financial_adapter(self):
        self.denied.add(('Stock Ledger Entry','SLE-1'))
        with patch.object(pipeline,'adapt_snapshot',side_effect=AssertionError('ADAPTER CALLED')):
            with self.assertRaises(T4AccessDenied):
                self.render()

    def test_gl_denial_halts_before_financial_adapter(self):
        self.denied.add(('GL Entry','GL-COST-1'))
        with patch.object(pipeline,'adapt_snapshot',side_effect=AssertionError('ADAPTER CALLED')):
            with self.assertRaises(T4AccessDenied):
                self.render()

    def test_unlinked_stock_ledger_denied(self):
        self.inputs['sle_rows'][0]['voucher_no']='SI-FOREIGN'
        self.deny()

    def test_unrelated_fee_journal_entry_denied(self):
        self.inputs['fee_gl_rows'][0]['voucher_type']='Journal Entry'
        self.deny()

    def test_unapproved_fee_account_denied(self):
        self.inputs['fee_gl_rows'][0]['account']='Other Expense - C'
        self.deny()

    def test_no_fee_or_cost_same_account_allowed(self):
        self.inputs['fee_account']=COGS
        self.deny()
        self.assertEqual(self.audit,[])

    def test_non_tuple_raw_rows_denied_before_access(self):
        self.inputs['invoice_rows']=list(self.inputs['invoice_rows'])
        self.deny()
        self.assertEqual(self.audit,[])

    def test_lazy_generator_denied_before_access(self):
        self.inputs['sle_rows']=(row for row in self.inputs['sle_rows'])
        self.deny()
        self.assertEqual(self.audit,[])

    def test_malformed_raw_row_denied_before_access(self):
        self.inputs['invoice_rows']=(None,)
        self.deny()
        self.assertEqual(self.audit,[])

    def test_missing_account_denied_before_access(self):
        self.inputs['fee_account']=''
        self.deny()
        self.assertEqual(self.audit,[])

    def test_does_not_accept_external_certificate_or_user(self):
        signature=inspect.signature(pipeline.build_t4_internal_scoped_preview)
        self.assertNotIn('certificate',signature.parameters)
        self.assertNotIn('proof',signature.parameters)
        self.assertNotIn('user',signature.parameters)
        self.assertNotIn('api',signature.parameters)

    def test_direct_user_rows_never_become_client_endpoint(self):
        tree=ast.parse(inspect.getsource(pipeline))
        for node in ast.walk(tree):
            if isinstance(node,(ast.Import,ast.ImportFrom)):
                names=([a.name for a in node.names] if isinstance(node,ast.Import)
                       else [node.module or ''])
                self.assertFalse(any(x=='frappe' or x.startswith('frappe.') for x in names))
            if isinstance(node,ast.Attribute):
                self.assertNotIn(node.attr,{'whitelist','get_all','get_list','db','sql'})
            if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
                self.assertEqual(node.decorator_list,[])

    def test_first_authorizes_then_adapts_then_formats(self):
        original_adapt=pipeline.adapt_snapshot
        original_format=pipeline.build_t4_source_only_preview
        with patch.object(pipeline,'adapt_snapshot',side_effect=lambda **kw:(self.audit.append(('phase','adapt')),original_adapt(**kw))[1]):
            with patch.object(pipeline,'build_t4_source_only_preview',side_effect=lambda **kw:(self.audit.append(('phase','format')),original_format(**kw))[1]):
                self.render()
        phase_positions=[(x[0],x[1]) for x in self.audit if x[0]=='phase']
        self.assertEqual(phase_positions,[('phase','adapt'),('phase','format')])
        self.assertTrue(all(x[0] in ('request','item','record') for x in self.audit[:-2]))


if __name__=='__main__':
    unittest.main()

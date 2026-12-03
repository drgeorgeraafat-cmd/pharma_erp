"""Step 3E-A: pure negative and success-path tests for pre-aggregation gate."""
import unittest
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch

from .reporting_foundation.t4_access_policy import (
    T4AccessDenied, AuthorizedSelection, VerifiedAccessContext,
)
from .reporting_foundation import t4_report_scope_gate as gate

BASE = {
    'company': 'Cure', 'branch': 'Main Branch',
    'from_date': '2026-11-01', 'to_date': '2026-11-28',
    'cogs_account': 'Cost of Goods Sold - C',
    'fee_account': 'Other Income - C',
    'invoice_rows': [{
        'invoice': 'SI-MAIN', 'line_id': 'ITEM1',
        'company': 'Cure', 'branch': 'Main Branch',
        'posting_date': '2026-11-17', 'docstatus': 1,
        'item_code': '000001', 'warehouse': 'Stores - C',
    }],
    'sle_rows': [{
        'sle_id': 'SLE1', 'voucher_type': 'Sales Invoice',
        'voucher_no': 'SI-MAIN', 'voucher_detail_no': 'ITEM1',
        'item_code': '000001', 'warehouse': 'Stores - C', 'is_cancelled': 0,
    }],
    'cogs_gl_rows': [{
        'gl_id': 'COGS1', 'voucher_type': 'Sales Invoice', 'voucher_no': 'SI-MAIN',
        'company': 'Cure', 'account': 'Cost of Goods Sold - C',
        'posting_date': '2026-11-17', 'is_cancelled': 0,
    }],
    'fee_gl_rows': [{
        'gl_id': 'FEE1', 'voucher_type': 'Sales Invoice', 'voucher_no': 'SI-MAIN',
        'company': 'Cure', 'account': 'Other Income - C',
        'posting_date': '2026-11-17', 'is_cancelled': 0,
    }],
}


class GateTests(unittest.TestCase):
    def setUp(self):
        self.args = deepcopy(BASE)
        self.selection = AuthorizedSelection('manager@example.test', 'Cure', 'Main Branch', 'screen', None)
        self.proof = VerifiedAccessContext(user='manager@example.test')
        self.checked = []
        self.p_req = patch.object(gate, 'authorize_live_request', side_effect=self._authorize_request)
        self.p_row = patch.object(gate, 'authorize_live_record', side_effect=self._authorize_record)
        self.p_item = patch.object(gate, 'authorize_live_invoice_item', side_effect=self._authorize_item)
        self.p_req.start();self.p_row.start();self.p_item.start()
        self.addCleanup(self.p_req.stop);self.addCleanup(self.p_row.stop);self.addCleanup(self.p_item.stop)

    def _authorize_request(self, request, *, api=None):
        self.checked.append(('request', request.branch))
        if request.company != 'Cure' or request.branch != 'Main Branch' or request.mode != 'screen':
            raise T4AccessDenied('Mock runtime denied')
        return self.selection, self.proof

    def _authorize_record(self, selection, kind, name, *, api=None):
        self.checked.append((kind,name))
        if selection != self.selection or name.startswith('FORBIDDEN'):
            raise T4AccessDenied('Mock source denied')

    def _authorize_item(self, selection, invoice, child, *, api=None):
        self.checked.append(('item', child))
        if selection != self.selection or child.startswith('FORBIDDEN'):
            raise T4AccessDenied('Mock child denied')

    def run_gate(self):
        return gate.authorize_raw_report_scope(**self.args)

    def assert_denies(self):
        with self.assertRaises(T4AccessDenied):
            self.run_gate()

    def test_complete_allowed_bundle_checks_every_source(self):
        cert=self.run_gate()
        self.assertEqual((cert.invoice_count, cert.item_count, cert.sle_count, cert.cogs_gl_count, cert.fee_gl_count),(1,1,1,1,1))
        self.assertEqual(len(self.checked),6)  # request, invoice, item, SLE, two GL

    def test_empty_invoices_no_grant_but_safe(self):
        for key in ('invoice_rows','sle_rows','cogs_gl_rows','fee_gl_rows'):
            self.args[key]=[]
        cert=self.run_gate()
        self.assertEqual(cert.invoice_count,0)

    def test_invoice_other_company_denied(self):
        self.args['invoice_rows'][0]['company']='Foreign';self.assert_denies()

    def test_invoice_other_branch_denied(self):
        self.args['invoice_rows'][0]['branch']='Other Branch';self.assert_denies()

    def test_invoice_without_branch_denied(self):
        self.args['invoice_rows'][0]['branch']=None;self.assert_denies()

    def test_invoice_missing_date_denied(self):
        self.args['invoice_rows'][0].pop('posting_date');self.assert_denies()

    def test_invoice_before_period_denied(self):
        self.args['invoice_rows'][0]['posting_date']='2026-10-31';self.assert_denies()

    def test_invoice_after_period_denied(self):
        self.args['invoice_rows'][0]['posting_date']='2026-11-29';self.assert_denies()

    def test_draft_invoice_denied(self):
        self.args['invoice_rows'][0]['docstatus']=0;self.assert_denies()

    def test_duplicate_invoice_item_denied(self):
        self.args['invoice_rows']*=2;self.assert_denies()

    def test_invoice_permission_denied(self):
        self.args['invoice_rows'][0]['invoice']='FORBIDDEN-SI';self.assert_denies()

    def test_item_permission_denied(self):
        self.args['invoice_rows'][0]['line_id']='FORBIDDEN-CHILD';self.assert_denies()

    def test_sle_wrong_item_denied(self):
        self.args['sle_rows'][0]['item_code']='WRONG';self.assert_denies()

    def test_sle_wrong_warehouse_denied(self):
        self.args['sle_rows'][0]['warehouse']='Wrong - C';self.assert_denies()

    def test_sle_orphan_denied(self):
        self.args['sle_rows'][0]['voucher_no']='FOREIGN';self.assert_denies()

    def test_sle_different_row_denied(self):
        self.args['sle_rows'][0]['voucher_detail_no']='WRONG';self.assert_denies()

    def test_sle_cancelled_denied(self):
        self.args['sle_rows'][0]['is_cancelled']=1;self.assert_denies()

    def test_sle_non_sales_voucher_denied(self):
        self.args['sle_rows'][0]['voucher_type']='Delivery Note';self.assert_denies()

    def test_sle_duplicate_denied(self):
        self.args['sle_rows']*=2;self.assert_denies()

    def test_sle_permission_denied(self):
        self.args['sle_rows'][0]['sle_id']='FORBIDDEN-SLE';self.assert_denies()

    def test_cogs_non_invoice_denied(self):
        self.args['cogs_gl_rows'][0]['voucher_type']='Journal Entry';self.assert_denies()

    def test_cogs_unknown_invoice_denied(self):
        self.args['cogs_gl_rows'][0]['voucher_no']='SI-UNKNOWN';self.assert_denies()

    def test_cogs_unexpected_account_denied(self):
        self.args['cogs_gl_rows'][0]['account']='Cash - C';self.assert_denies()

    def test_cogs_other_company_denied(self):
        self.args['cogs_gl_rows'][0]['company']='Elsewhere';self.assert_denies()

    def test_cogs_outside_period_denied(self):
        self.args['cogs_gl_rows'][0]['posting_date']='2026-10-01';self.assert_denies()

    def test_cogs_permission_denied(self):
        self.args['cogs_gl_rows'][0]['gl_id']='FORBIDDEN-COGS';self.assert_denies()

    def test_fee_journal_entry_not_attributed_denied(self):
        self.args['fee_gl_rows'][0]['voucher_type']='Journal Entry';self.assert_denies()

    def test_fee_wrong_account_denied(self):
        self.args['fee_gl_rows'][0]['account']='Unrelated - C';self.assert_denies()

    def test_fee_cancelled_denied(self):
        self.args['fee_gl_rows'][0]['is_cancelled']=1;self.assert_denies()

    def test_fee_gl_duplicate_cogs_gl_denied(self):
        self.args['fee_gl_rows'][0]['gl_id']='COGS1';self.assert_denies()

    def test_fee_gl_unrelated_invoice_denied(self):
        self.args['fee_gl_rows'][0]['voucher_no']='Legacy';self.assert_denies()

    def test_fee_gl_permission_denied(self):
        self.args['fee_gl_rows'][0]['gl_id']='FORBIDDEN-FEE';self.assert_denies()

    def test_legacy_branch_request_denied(self):
        self.args['branch']='__NOT_ATTRIBUTABLE__';self.assert_denies()

    def test_all_branches_request_denied(self):
        self.args['branch']='All Branches';self.assert_denies()

    def test_wrong_company_request_denied(self):
        self.args['company']='Other';self.assert_denies()

    def test_dates_reversed_denied(self):
        self.args['from_date']='2026-12-01';self.assert_denies()

    def test_invalid_date_denied(self):
        self.args['to_date']='invalid';self.assert_denies()

    def test_dates_longer_than_366_days_denied(self):
        self.args['from_date']='2025-01-01';self.assert_denies()

    def test_empty_account_config_denied(self):
        self.args['cogs_account']='';self.assert_denies()

    def test_generator_extract_not_supported_denied(self):
        self.args['invoice_rows']=(x for x in self.args['invoice_rows']);self.assert_denies()

    def test_overflow_items_denied_not_silently_truncated(self):
        self.args['invoice_rows']*=501;self.assert_denies()

    def test_invalid_runtime_proof_identity_denied(self):
        self.proof=replace(self.proof,user='other@example.test');self.assert_denies()

    def test_valid_two_invoice_branch_rows(self):
        self.args['invoice_rows'].append({**self.args['invoice_rows'][0], 'invoice':'SI-MAIN2','line_id':'ITEM2'})
        cert=self.run_gate();self.assertEqual(cert.invoice_count,2)
        self.assertEqual(cert.item_count,2)


if __name__=='__main__':
    unittest.main()

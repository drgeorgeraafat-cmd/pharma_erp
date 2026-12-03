"""EC-R1 T4 Step 4D: pure in-memory exact-SQL-ID completeness tests."""
from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from unittest import TestCase
import ast
import inspect

from .reporting_foundation import t4_extraction_completeness as mod
from .reporting_foundation.t4_access_policy import T4AccessDenied


def fixture():
    invoice_rows = (
        dict(invoice='SI-A', line_id='LINE-A'),
        dict(invoice='SI-A', line_id='LINE-B'),
        dict(invoice='SI-B', line_id='LINE-C'),
    )
    sle_rows = (
        dict(sle_id='SLE-1', voucher_type='Sales Invoice', voucher_no='SI-A', voucher_detail_no='LINE-A'),
        dict(sle_id='SLE-2', voucher_type='Sales Invoice', voucher_no='SI-B', voucher_detail_no='LINE-C'),
    )
    cogs_gl_rows = (
        dict(gl_id='GL-1', voucher_type='Sales Invoice', voucher_no='SI-A'),
        dict(gl_id='GL-2', voucher_type='Sales Invoice', voucher_no='SI-B'),
    )
    fee_gl_rows = (dict(gl_id='GL-3', voucher_type='Sales Invoice', voucher_no='SI-A'),)
    expected = mod.T4ExpectedSourceIds(
        invoice_names=('SI-A', 'SI-B'),
        item_keys=(('SI-A', 'LINE-A'), ('SI-A', 'LINE-B'), ('SI-B', 'LINE-C')),
        sle_ids=('SLE-1', 'SLE-2'),
        cogs_gl_ids=('GL-1', 'GL-2'),
        fee_gl_ids=('GL-3',),
    )
    return dict(expected=expected, invoice_rows=invoice_rows, sle_rows=sle_rows,
                cogs_gl_rows=cogs_gl_rows, fee_gl_rows=fee_gl_rows)


class T4CompletenessTests(TestCase):
    def setUp(self):
        self.data = fixture()

    def check(self):
        return mod.verify_t4_extraction_completeness(**self.data)

    def denied(self):
        with self.assertRaises(T4AccessDenied):
            self.check()

    def test_complete_invoices_and_ledger_ids(self):
        self.assertEqual(self.check(), mod.T4ExtractionCounts(2, 3, 2, 2, 1))

    def test_permuted_id_order_is_fine(self):
        self.data['invoice_rows'] = self.data['invoice_rows'][::-1]
        self.data['sle_rows'] = self.data['sle_rows'][::-1]
        self.assertEqual(self.check().items, 3)

    def test_missing_one_invoice_line_denied(self):
        self.data['invoice_rows'] = self.data['invoice_rows'][:-1]
        self.denied()

    def test_missing_one_header_from_manifest_denied(self):
        self.data['expected'] = replace(self.data['expected'], invoice_names=('SI-A',))
        self.denied()

    def test_header_without_item_denied(self):
        self.data['expected'] = replace(self.data['expected'], invoice_names=('SI-A', 'SI-B', 'SI-C'))
        self.denied()

    def test_missing_one_canonical_item_denied(self):
        self.data['expected'] = replace(self.data['expected'], item_keys=(('SI-A', 'LINE-A'), ('SI-B', 'LINE-C')))
        self.denied()

    def test_duplicate_canonical_header_denied(self):
        self.data['expected'] = replace(self.data['expected'], invoice_names=('SI-A', 'SI-A', 'SI-B'))
        self.denied()

    def test_duplicate_canonical_item_denied(self):
        self.data['expected'] = replace(self.data['expected'], item_keys=self.data['expected'].item_keys + (('SI-A', 'LINE-A'),))
        self.denied()

    def test_duplicate_actual_item_denied(self):
        self.data['invoice_rows'] = self.data['invoice_rows'] + (self.data['invoice_rows'][0],)
        self.denied()

    def test_extra_foreign_invoice_line_denied(self):
        self.data['invoice_rows'] = self.data['invoice_rows'] + (dict(invoice='SI-FOREIGN', line_id='LINE-X'),)
        self.denied()

    def test_missing_sle_denied(self):
        self.data['sle_rows'] = self.data['sle_rows'][:-1]
        self.denied()

    def test_extra_sle_denied(self):
        self.data['sle_rows'] = self.data['sle_rows'] + (dict(sle_id='SLE-X', voucher_type='Sales Invoice', voucher_no='SI-A', voucher_detail_no='LINE-A'),)
        self.denied()

    def test_mismatched_sle_item_denied(self):
        self.data['sle_rows'][0]['voucher_detail_no'] = 'OTHER-ITEM'
        self.denied()

    def test_orphaned_sle_invoice_denied(self):
        self.data['sle_rows'][0]['voucher_no'] = 'SI-OTHER'
        self.denied()

    def test_non_invoice_sle_denied(self):
        self.data['sle_rows'][0]['voucher_type'] = 'Delivery Note'
        self.denied()

    def test_missing_cogs_gl_denied(self):
        self.data['cogs_gl_rows'] = self.data['cogs_gl_rows'][:-1]
        self.denied()

    def test_missing_fee_gl_denied(self):
        self.data['fee_gl_rows'] = ()
        self.denied()

    def test_extra_fee_gl_denied(self):
        self.data['fee_gl_rows'] = self.data['fee_gl_rows'] + (dict(gl_id='GL-X', voucher_type='Sales Invoice', voucher_no='SI-A'),)
        self.denied()

    def test_orphaned_fee_gl_denied(self):
        self.data['fee_gl_rows'][0]['voucher_no'] = 'SI-OTHER'
        self.denied()

    def test_journal_entry_fee_denied(self):
        self.data['fee_gl_rows'][0]['voucher_type'] = 'Journal Entry'
        self.denied()

    def test_overlap_cost_fee_gl_denied(self):
        self.data['expected'] = replace(self.data['expected'], fee_gl_ids=('GL-1',))
        self.denied()

    def test_duplicate_actual_gl_denied(self):
        self.data['cogs_gl_rows'] = self.data['cogs_gl_rows'] + (self.data['cogs_gl_rows'][0],)
        self.denied()

    def test_empty_scope_denied_not_zero(self):
        self.data = dict(expected=mod.T4ExpectedSourceIds((), (), (), (), ()),
                         invoice_rows=(), sle_rows=(), cogs_gl_rows=(), fee_gl_rows=())
        self.denied()

    def test_extracted_list_not_tuple_denied(self):
        self.data['invoice_rows'] = list(self.data['invoice_rows'])
        self.denied()

    def test_canonical_list_not_tuple_denied(self):
        self.data['expected'] = replace(self.data['expected'], sle_ids=['SLE-1', 'SLE-2'])
        self.denied()

    def test_malformed_id_denied(self):
        self.data['sle_rows'][0]['sle_id'] = ' SLE-1 '
        self.denied()

    def test_malformed_row_denied(self):
        self.data['invoice_rows'] = (None,)
        self.denied()

    def test_no_source_mutations(self):
        from copy import deepcopy
        before=deepcopy(self.data)
        self.check()
        self.assertEqual(self.data, before)

    def test_immutable_result(self):
        with self.assertRaises(FrozenInstanceError):
            self.check().invoices = 999

    def test_zero_fee_gl_valid_when_independent_sql_expects_none(self):
        self.data['expected'] = replace(self.data['expected'], fee_gl_ids=())
        self.data['fee_gl_rows'] = ()
        self.assertEqual(self.check().fee_gl, 0)

    def test_not_a_web_endpoint_or_db_extractor(self):
        tree=ast.parse(inspect.getsource(mod))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.assertEqual(node.decorator_list, [])
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names=[a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or '']
                self.assertFalse(any(name=='frappe' or name.startswith('frappe.') for name in names))
            if isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, {'whitelist', 'sql', 'get_all', 'get_list'})


if __name__ == '__main__':
    import unittest
    unittest.main()

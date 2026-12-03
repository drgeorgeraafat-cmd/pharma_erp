"""Step 4F: in-memory contract tests; NEVER open Frappe DB or HTTP."""
from __future__ import annotations

import ast
import inspect
import unittest
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch

from .reporting_foundation import t4_complete_internal_preview as linked
from .reporting_foundation import t4_report_scope_gate as gate
from .reporting_foundation.t4_access_policy import (
    AuthorizedSelection, T4AccessDenied, VerifiedAccessContext,
)
from .reporting_foundation.t4_extraction_completeness import T4ExpectedSourceIds
from .reporting_foundation.t4_profit_return_fee import T4ContractError
from .test_t4_internal_preview_pipeline import fixture, COMPANY, BRANCH


def example():
    inputs = fixture()
    # Only test fixtures derive canonical IDs from the detail rows.
    # Production expected manifests MUST be independently queried in SQL.
    expected = T4ExpectedSourceIds(
        invoice_names=('SI-100',),
        item_keys=tuple((r['invoice'], r['line_id']) for r in inputs['invoice_rows']),
        sle_ids=('SLE-1',),
        cogs_gl_ids=('GL-COST-1',),
        fee_gl_ids=('GL-FEE-1',),
    )
    return dict(expected=expected, **inputs)


class CompletePreviewTests(unittest.TestCase):
    def setUp(self):
        self.inputs = example()
        self.selection = AuthorizedSelection('manager@example.test', COMPANY, BRANCH, 'screen', None)
        self.proof = VerifiedAccessContext(user=self.selection.user)
        self.audit = []
        self.denied = set()
        self.allowed = True
        self.request_patch = patch.object(gate, 'authorize_live_request', side_effect=self.request)
        self.record_patch = patch.object(gate, 'authorize_live_record', side_effect=self.record)
        self.item_patch = patch.object(gate, 'authorize_live_invoice_item', side_effect=self.item)
        for patcher in (self.request_patch, self.record_patch, self.item_patch):
            patcher.start()
            self.addCleanup(patcher.stop)

    def request(self, req, *, api=None):
        self.audit.append(('request', req.company, req.branch))
        if (not self.allowed or req.company != COMPANY or req.branch != BRANCH
                or req.mode != 'screen' or req.warehouse):
            raise T4AccessDenied('deny request')
        return self.selection, self.proof

    def record(self, selection, doctype, name, *, api=None):
        self.audit.append(('record', doctype, name))
        if selection != self.selection or (doctype, name) in self.denied:
            raise T4AccessDenied('deny record')

    def item(self, selection, invoice, item, *, api=None):
        self.audit.append(('item', invoice, item))
        if selection != self.selection or ('Sales Invoice Item', item) in self.denied:
            raise T4AccessDenied('deny child')

    def render(self):
        return linked.build_t4_complete_internal_preview(**self.inputs)

    def denied_call(self):
        with self.assertRaises((T4AccessDenied, T4ContractError)):
            self.render()

    def test_authorized_complete_real_pipeline_positive(self):
        result = self.render()
        self.assertEqual([m.value for m in result.measures], ['40.00', '5.00', '45.00'])
        self.assertFalse(result.report_registered)
        self.assertFalse(result.final_acceptance)
        self.assertEqual(len(self.audit), 8)

    def test_no_new_report_or_export_permissions(self):
        result = self.render()
        self.assertIn('not enabled', result.output_mode)
        self.assertFalse(hasattr(result, 'export_url'))
        self.assertFalse(hasattr(result, 'print_url'))

    def test_completeness_checked_before_session_or_financial_pipeline(self):
        self.inputs['invoice_rows'] = self.inputs['invoice_rows'][:-1]
        with patch.object(linked, 'build_t4_internal_scoped_preview', side_effect=AssertionError('PIPELINE CALLED')):
            self.denied_call()
        self.assertEqual(self.audit, [])

    def test_missing_invoice_item_denied(self):
        self.inputs['invoice_rows'] = self.inputs['invoice_rows'][:-1]
        self.denied_call()
        self.assertEqual(self.audit, [])

    def test_duplicate_invoice_item_denied(self):
        self.inputs['invoice_rows'] += (self.inputs['invoice_rows'][0],)
        self.denied_call()
        self.assertEqual(self.audit, [])

    def test_foreign_invoice_item_denied(self):
        self.inputs['invoice_rows'] += (dict(self.inputs['invoice_rows'][0], invoice='SI-OTHER', line_id='OTHER'),)
        self.denied_call()
        self.assertEqual(self.audit, [])

    def test_missing_sle_denied(self):
        self.inputs['sle_rows'] = ()
        self.denied_call()
        self.assertEqual(self.audit, [])

    def test_duplicate_sle_denied(self):
        self.inputs['sle_rows'] += self.inputs['sle_rows']
        self.denied_call()
        self.assertEqual(self.audit, [])

    def test_missing_cogs_denied(self):
        self.inputs['cogs_gl_rows'] = ()
        self.denied_call()
        self.assertEqual(self.audit, [])

    def test_missing_fee_gl_denied(self):
        self.inputs['fee_gl_rows'] = ()
        self.denied_call()
        self.assertEqual(self.audit, [])

    def test_extra_fee_gl_denied(self):
        self.inputs['fee_gl_rows'] += (dict(self.inputs['fee_gl_rows'][0], gl_id='GL-EXTRA'),)
        self.denied_call()
        self.assertEqual(self.audit, [])

    def test_duplicate_manifest_invoice_denied(self):
        self.inputs['expected'] = replace(self.inputs['expected'], invoice_names=('SI-100', 'SI-100'))
        self.denied_call()
        self.assertEqual(self.audit, [])

    def test_client_style_non_tuple_rows_denied(self):
        self.inputs['invoice_rows'] = list(self.inputs['invoice_rows'])
        self.denied_call()
        self.assertEqual(self.audit, [])

    def test_missing_canonical_manifest_denied(self):
        self.inputs['expected'] = None
        self.denied_call()
        self.assertEqual(self.audit, [])

    def test_invalid_scope_after_completeness_denied(self):
        self.inputs['branch'] = 'Other Branch'
        self.denied_call()
        self.assertEqual(self.audit[0][0], 'request')

    def test_legacy_scope_after_completeness_denied(self):
        self.inputs['branch'] = '__NOT_ATTRIBUTABLE__'
        self.denied_call()

    def test_permission_request_denied_before_adapter(self):
        self.allowed = False
        with patch('pharma_erp.pharma_erp.reporting_foundation.t4_internal_preview_pipeline.adapt_snapshot',
                   side_effect=AssertionError('ADAPTER CALLED')):
            self.denied_call()
        self.assertEqual(self.audit[0][0], 'request')

    def test_denied_invoice_halts_before_financial_adapter(self):
        self.denied.add(('Sales Invoice', 'SI-100'))
        with patch('pharma_erp.pharma_erp.reporting_foundation.t4_internal_preview_pipeline.adapt_snapshot',
                   side_effect=AssertionError('ADAPTER CALLED')):
            self.denied_call()

    def test_denied_child_halts_before_financial_adapter(self):
        self.denied.add(('Sales Invoice Item', 'ITEM-FEE'))
        with patch('pharma_erp.pharma_erp.reporting_foundation.t4_internal_preview_pipeline.adapt_snapshot',
                   side_effect=AssertionError('ADAPTER CALLED')):
            self.denied_call()

    def test_denied_sle_halts_before_financial_adapter(self):
        self.denied.add(('Stock Ledger Entry', 'SLE-1'))
        with patch('pharma_erp.pharma_erp.reporting_foundation.t4_internal_preview_pipeline.adapt_snapshot',
                   side_effect=AssertionError('ADAPTER CALLED')):
            self.denied_call()

    def test_denied_gl_halts_before_financial_adapter(self):
        self.denied.add(('GL Entry', 'GL-FEE-1'))
        with patch('pharma_erp.pharma_erp.reporting_foundation.t4_internal_preview_pipeline.adapt_snapshot',
                   side_effect=AssertionError('ADAPTER CALLED')):
            self.denied_call()

    def test_canonical_empty_fee_manifest_can_be_valid(self):
        # No fee items: no fee GL is allowed; display intentionally not asserted.
        self.inputs['expected'] = replace(self.inputs['expected'], fee_gl_ids=())
        self.inputs['fee_gl_rows'] = ()
        self.inputs['invoice_rows'] = tuple(
            row for row in self.inputs['invoice_rows'] if row['line_id'] != 'ITEM-FEE'
        )
        self.inputs['expected'] = replace(self.inputs['expected'],
            item_keys=tuple((row['invoice'], row['line_id']) for row in self.inputs['invoice_rows']))
        self.assertIsNotNone(self.render())

    def test_source_rows_unchanged(self):
        before = deepcopy(self.inputs)
        self.render()
        self.assertEqual(before, self.inputs)

    def test_no_unsafe_public_entrypoint(self):
        tree = ast.parse(inspect.getsource(linked))
        self.assertEqual([f.name for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)],
                         ['build_t4_complete_internal_preview'])
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.assertFalse(node.decorator_list)
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or '']
                self.assertFalse(any(name == 'frappe' or name.startswith('frappe.') for name in names))
            if isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, {'whitelist', 'get_all', 'get_list', 'sql', 'db'})

    def test_no_session_user_or_access_certificate_arguments(self):
        names = set(inspect.signature(linked.build_t4_complete_internal_preview).parameters)
        self.assertNotIn('user', names)
        self.assertNotIn('api', names)
        self.assertNotIn('certificate', names)
        self.assertNotIn('proof', names)

    def test_same_rows_to_completeness_and_to_authorized_pipeline(self):
        seen = []
        original_check = linked.verify_t4_extraction_completeness
        original_pipeline = linked.build_t4_internal_scoped_preview
        with patch.object(linked, 'verify_t4_extraction_completeness', side_effect=lambda **kw:
                          (seen.append(('complete', kw['invoice_rows'])), original_check(**kw))[1]):
            with patch.object(linked, 'build_t4_internal_scoped_preview', side_effect=lambda **kw:
                              (seen.append(('pipeline', kw['invoice_rows'])), original_pipeline(**kw))[1]):
                self.render()
        self.assertEqual([x[0] for x in seen], ['complete', 'pipeline'])
        self.assertIs(seen[0][1], seen[1][1])


if __name__ == '__main__':
    unittest.main()

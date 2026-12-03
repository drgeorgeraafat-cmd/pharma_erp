"""Pure negative authorization tests; no site, DB, roles or users are changed."""

import unittest
from dataclasses import replace

from pharma_erp.pharma_erp.reporting_foundation.t4_access_policy import (
    NOT_ATTRIBUTABLE,
    T4AccessDenied,
    T4Request,
    VerifiedAccessContext,
    VerifiedRecord,
    authorize_record,
    authorize_request,
)


class T4AccessPolicyTests(unittest.TestCase):
    def manager(self, **changes):
        base = VerifiedAccessContext(
            user="manager@example.invalid",
            roles=frozenset({"Accounts Manager"}),
            readable_doctypes=frozenset(
                {"Sales Invoice", "GL Entry", "Stock Ledger Entry", "Item", "Account"}
            ),
            permitted_companies=frozenset({"Cure"}),
            permitted_branches=frozenset({"Main Branch"}),
            trusted_runtime_evidence=True,
        )
        return replace(base, **changes)

    def main(self, **changes):
        return replace(T4Request(company="Cure", branch="Main Branch"), **changes)

    def legacy(self, **changes):
        return replace(T4Request(company="Cure", branch=NOT_ATTRIBUTABLE), **changes)

    def row(self, **changes):
        return replace(
            VerifiedRecord(
                company="Cure", branch="Main Branch", source_doctype="Sales Invoice",
                source_read_verified=True, branch_attribution_verified=True,
            ),
            **changes,
        )

    def deny_request(self, req, proof):
        with self.assertRaises(T4AccessDenied):
            authorize_request(req, proof)

    def deny_row(self, req, proof, row):
        approved = authorize_request(req, proof)
        with self.assertRaises(T4AccessDenied):
            authorize_record(approved, proof, row)

    def test_accounts_manager_main_screen_allowed(self):
        p=self.manager()
        s=authorize_request(self.main(),p)
        authorize_record(s,p,self.row())

    def test_accounts_user_only_denied(self):
        self.deny_request(self.main(),self.manager(roles=frozenset({"Accounts User"})))

    def test_system_manager_only_denied(self):
        self.deny_request(self.main(),self.manager(roles=frozenset({"System Manager"})))

    def test_administrator_not_implicitly_granted(self):
        self.deny_request(self.main(),self.manager(user="Administrator",roles=frozenset()))

    def test_sales_user_denied(self):
        self.deny_request(self.main(),self.manager(roles=frozenset({"Sales User"})))

    def test_delivery_denied(self):
        self.deny_request(self.main(),self.manager(roles=frozenset({"Delivery"})))

    def test_mixed_roles_without_manager_denied(self):
        self.deny_request(self.main(),self.manager(roles=frozenset({"Accounts User","System Manager"})))

    def test_manager_with_extra_roles_requires_no_extra_grant(self):
        p=self.manager(roles=frozenset({"Accounts Manager","Sales User"}))
        authorize_request(self.main(),p)

    def test_untrusted_permission_snapshot_denied(self):
        self.deny_request(self.main(),self.manager(trusted_runtime_evidence=False))

    def test_guest_denied(self):
        self.deny_request(self.main(),self.manager(user="Guest"))

    def test_missing_required_doctype_read_denied(self):
        self.deny_request(self.main(),self.manager(readable_doctypes=frozenset({"Sales Invoice"})))

    def test_wrong_company_denied(self):
        self.deny_request(self.main(company="Other"),self.manager())

    def test_no_branch_denied(self):
        self.deny_request(self.main(branch=""),self.manager())

    def test_all_branches_disabled(self):
        for value in ("All Branches","__ALL_PERMITTED_BRANCHES__"):
            with self.subTest(value=value):
                self.deny_request(self.main(branch=value),self.manager())

    def test_unknown_branch_denied(self):
        self.deny_request(self.main(branch="Other Branch"),self.manager())

    def test_legacy_requires_independent_company_grant(self):
        self.deny_request(self.legacy(),self.manager())

    def test_legacy_explicit_company_grant_allowed(self):
        p=self.manager(legacy_company_grants=frozenset({"Cure"}))
        s=authorize_request(self.legacy(),p)
        authorize_record(s,p,self.row(branch=None,branch_attribution_verified=False))

    def test_legacy_grant_for_other_company_denied(self):
        self.deny_request(self.legacy(),self.manager(legacy_company_grants=frozenset({"Other"})))

    def test_legacy_with_warehouse_filter_denied(self):
        p=self.manager(legacy_company_grants=frozenset({"Cure"}))
        self.deny_request(self.legacy(warehouse="Stores - C"),p)

    def test_nonattributable_record_not_automatically_main(self):
        self.deny_row(self.main(),self.manager(),self.row(branch=None,branch_attribution_verified=False))

    def test_main_record_does_not_appear_in_legacy(self):
        p=self.manager(legacy_company_grants=frozenset({"Cure"}))
        self.deny_row(self.legacy(),p,self.row())

    def test_wrong_branch_record_denied(self):
        self.deny_row(self.main(),self.manager(),self.row(branch="Other Branch"))

    def test_wrong_company_record_denied(self):
        self.deny_row(self.main(),self.manager(),self.row(company="Other"))

    def test_missing_record_permission_denied(self):
        self.deny_row(self.main(),self.manager(),self.row(source_read_verified=False))

    def test_missing_branch_evidence_denied(self):
        self.deny_row(self.main(),self.manager(),self.row(branch_attribution_verified=False))

    def test_gl_row_without_proven_voucher_link_denied(self):
        self.deny_row(self.main(),self.manager(),self.row(source_doctype="GL Entry",branch_attribution_verified=False))

    def test_gl_with_proven_voucher_link_allowed(self):
        p=self.manager()
        authorize_record(authorize_request(self.main(),p),p,self.row(source_doctype="GL Entry"))

    def test_unknown_source_doc_denied(self):
        self.deny_row(self.main(),self.manager(),self.row(source_doctype="Unknown DocType"))

    def test_screen_export_print_require_individual_mode_approval(self):
        p=self.manager()
        authorize_request(self.main(mode="screen"),p)
        for mode in ("export","print"):
            with self.subTest(mode=mode):
                self.deny_request(self.main(mode=mode),p)
        p=replace(p,allowed_modes=frozenset({"screen","export","print"}))
        for mode in ("screen","export","print"):
            with self.subTest(mode=mode):
                s=authorize_request(self.main(mode=mode),p)
                authorize_record(s,p,self.row())

    def test_unknown_output_mode_denied(self):
        self.deny_request(self.main(mode="admin"),self.manager(allowed_modes=frozenset({"admin"})))

    def test_warehouse_request_requires_verified_mapping(self):
        p=self.manager(allowed_warehouses=frozenset({"Stores - C"}))
        self.deny_request(self.main(warehouse="Stores - C"),p)

    def test_wrong_mapped_branch_denied(self):
        p=self.manager(allowed_warehouses=frozenset({"Stores - C"}),
                       verified_warehouse_branch_map={"Stores - C":"Other Branch"})
        self.deny_request(self.main(warehouse="Stores - C"),p)

    def test_verified_mapped_warehouse_and_record_allowed(self):
        p=self.manager(allowed_warehouses=frozenset({"Stores - C"}),
                       verified_warehouse_branch_map={"Stores - C":"Main Branch"})
        s=authorize_request(self.main(warehouse="Stores - C"),p)
        authorize_record(s,p,self.row(warehouse="Stores - C"))

    def test_record_wrong_warehouse_denied(self):
        p=self.manager(allowed_warehouses=frozenset({"Stores - C"}),
                       verified_warehouse_branch_map={"Stores - C":"Main Branch"})
        self.deny_row(self.main(warehouse="Stores - C"),p,self.row(warehouse="Other"))

    def test_changed_user_identity_denied(self):
        p=self.manager()
        selection=authorize_request(self.main(),p)
        with self.assertRaises(T4AccessDenied):
            authorize_record(selection,replace(p,user="another@example.invalid"),self.row())

    def test_revoked_legacy_grant_denied_at_record_time(self):
        p=self.manager(legacy_company_grants=frozenset({"Cure"}))
        sel=authorize_request(self.legacy(),p)
        with self.assertRaises(T4AccessDenied):
            authorize_record(sel,replace(p,legacy_company_grants=frozenset()),
                             self.row(branch=None,branch_attribution_verified=False))

    def test_no_client_supplied_legacy_override_field(self):
        with self.assertRaises(TypeError):
            T4Request(company="Cure",branch=NOT_ATTRIBUTABLE,legacy_override=True)


if __name__ == "__main__":
    unittest.main()

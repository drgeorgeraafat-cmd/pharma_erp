"""Purchase Order lifecycle protection for exact shortage procurement lines."""

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar

import frappe
from frappe import _

from pharma_erp.pharma_erp import shortage_order_allocation as allocation
from pharma_erp.pharma_erp import purchase_order_estimate as estimate
from pharma_erp.pharma_erp.shortage_core import BROWSE_ROLES


NATIVE_ROLES = BROWSE_ROLES | {"Accounts User", "Accounts Manager"}
REVIEW_FIELD = "shortage_order_review"
_prepared = ContextVar("shortage_po_prepared", default=None)
_updating_items = ContextVar("shortage_po_updating_items", default=None)


@contextmanager
def prepared_draft(doc, proposed, protected):
    token = _prepared.set((doc, proposed, protected))
    try:
        yield
    finally:
        _prepared.reset(token)


def _reference(row):
    return row.get("material_request"), row.get("material_request_item")


def _sources(rows, *, lock=False):
    quote_rows = sorted({row.get("supplier_quotation_item") for row in rows if row.get("supplier_quotation_item")})
    quotes = {}
    if quote_rows:
        quotes = {
            row.name: row for row in frappe.db.get_values(
                "Supplier Quotation Item", {"name": ["in", quote_rows]},
                ["name", "parent", "item_code", "material_request", "material_request_item"],
                as_dict=True, order_by="name", for_update=lock, wait=not lock,
            )
        }
    refs = [_reference(row) for row in [*rows, *quotes.values()]]
    protected = allocation.protected_sources(
        {request for request, _ in refs if request}, {detail for _, detail in refs if detail},
        NATIVE_ROLES, lock=lock,
    )
    return protected, quotes


def _check_references(rows, protected, quotes, *, lock=False):
    request_items = {(source.material_request, source.ordered_item) for source in protected.values()}
    checked_quotes = set()
    for row in rows:
        request, detail = _reference(row)
        quote = quotes.get(row.get("supplier_quotation_item"))
        if quote and (quote.material_request_item in protected or
                      (quote.material_request, quote.item_code) in request_items):
            allocation._check_trace(
                quote.parent == row.get("supplier_quotation") and quote.item_code == row.get("item_code")
                and _reference(quote) == (request, detail)
            )
            if quote.parent not in checked_quotes:
                frappe.get_doc("Supplier Quotation", quote.parent).check_permission("read")
                checked_quotes.add(quote.parent)
        if detail in protected:
            allocation._check_trace(request == protected[detail].material_request)
        elif (request, row.get("item_code")) in request_items:
            allocation.native_reference(request, detail, row.get("item_code"), lock=lock)


def _check_lineage(doc, before, amended, protected):
    rows = {row.name: row for row in doc.items}
    original = {row.name: row for row in (before.items if before else [])}
    removed = set()
    for name, row in original.items():
        if row.material_request_item not in protected:
            continue
        if name in rows:
            allocation._check_trace(_reference(rows[name]) == _reference(row))
        else:
            removed.add(row.item_code)

    # Removing a line releases it. An unlinked replacement in that same edit loses
    # the known lineage. An ordinary duplicate with its own exact reference is valid.
    for row in doc.items:
        if row.name not in original and row.item_code in removed and row.material_request_item not in protected:
            allocation.native_reference(row.material_request, row.material_request_item, row.item_code, lock=True)

    if amended:
        old_rows = {row.name: row for row in amended.items if row.material_request_item in protected}
        old_counts = Counter(_reference(row) for row in old_rows.values())
        new_counts = Counter(_reference(row) for row in doc.items)
        for row in doc.items:
            predecessor = old_rows.get(row.get("_amended_from"))
            if predecessor:
                allocation._check_trace(_reference(row) == _reference(predecessor))
            elif any(old.item_code == row.item_code and new_counts[_reference(old)] < old_counts[_reference(old)]
                     for old in old_rows.values()):
                if row.material_request_item not in protected:
                    allocation.native_reference(row.material_request, row.material_request_item, row.item_code, lock=True)


def _amended_order(doc, before):
    if before or not doc.amended_from:
        return None
    if not frappe.db.get_value("Purchase Order", doc.amended_from, for_update=True, wait=False):
        allocation.changed()
    amended = frappe.get_doc("Purchase Order", doc.amended_from, for_update=True)
    amended.check_permission("read")
    return amended


def _check_child_ownership(doc, before):
    names = [row.name for row in doc.items if row.name]
    if len(names) != len(set(names)):
        frappe.throw(_("Each Purchase Order item row must have a unique identity."))
    previous = {row.name for row in before.items} if before else set()
    supplied = sorted({row.name for row in doc.items if row.name and not row.is_new()} - previous)
    if supplied and frappe.db.get_values(
        "Purchase Order Item", {"name": ["in", supplied]}, "name", for_update=True, wait=False,
    ):
        # Parent table synchronization updates named child rows by primary key.
        frappe.throw(_("An item row belongs to another Purchase Order. Add a new row instead."))


def _validate(doc, before, *, release=False, projected=False):
    if before and not projected:
        _check_child_ownership(doc, before)
    amended = None if release else _amended_order(doc, before)
    old = before or amended
    protected, quotes = _sources([*doc.items, *(old.items if old else [])], lock=True)
    review = doc.get(REVIEW_FIELD)
    reviewed_modified = doc.get("shortage_order_review_modified")
    if review and not protected:
        allocation.changed()
    if not protected:
        return protected, {}
    if release:
        if before:
            # Generic REST can carry child edits in the same request as Cancel.
            def released_lines(order):
                return {
                    row.name: (_reference(row), row.item_code, row.warehouse, row.stock_uom, row.uom,
                               row.qty, row.conversion_factor, row.stock_qty)
                    for row in order.items if row.material_request_item in protected
                }

            allocation._check_trace(doc.company == before.company and released_lines(doc) == released_lines(before))
        return protected, {}

    _check_references(doc.items, protected, quotes, lock=True)
    _check_lineage(doc, before, amended, protected)
    proposed = allocation.document_quantities(doc, protected, persisted=not projected)
    old_keys = {row.material_request_item for row in old.items} if old else set()
    relevant = {key: source for key, source in protected.items() if key in proposed or key in old_keys}
    if not relevant:
        if review:
            allocation.changed()
        return protected, {}
    if any(relevant[key].request_status == 2 for key in proposed):
        allocation.changed()
    if not review or (before and not reviewed_modified):
        if frappe.flags.in_import:
            allocation.changed(_("CSV Data Import cannot review shortage-backed Purchase Orders. Use Purchase Management or Refresh & Review Purchase Request in the Purchase Order form."))
        allocation.changed(_("A current Purchase Request review and, for an existing order, its reviewed document version are required. Use Purchase Management or Refresh & Review Purchase Request in the Purchase Order form."))
    if before and str(before.modified) != str(reviewed_modified):
        allocation.order_changed()
    if not isinstance(review, dict):
        allocation.changed()

    states = allocation.allocation_states(relevant, lock=True, exclude_order=before.name if before else None)
    if set(review) != set(states) or any(review[key] != state.revision for key, state in states.items()):
        allocation.changed()
    allocation.check_capacity(relevant, states, proposed)
    return protected, proposed


def validate_order(doc, method=None):
    with allocation.allocation_transaction():
        draft = _prepared.get()
        update = _updating_items.get()
        if update and update[0] == doc.name:
            _verify_update_result(doc, update[1], update[2], update[3])
            return
        before = doc.get_doc_before_save()
        if draft and draft[0] is doc:
            allocation._check_trace(allocation.document_quantities(doc, draft[2]) == draft[1])
        else:
            _validate(doc, before)
        changed = estimate.preserve_saved_rates(doc, before)
        if doc.flags.purchase_management_estimates:
            rows, rates = doc.flags.purchase_management_estimates
            changed = estimate.apply_estimates(doc, rows, rates) or changed
        elif doc.docstatus == 0:
            prior_rows = {row.name for row in before.items} if before else set()
            changed = estimate.apply_estimates(doc, (row for row in doc.items if row.name not in prior_rows)) or changed
        if changed:
            doc.calculate_taxes_and_totals()
            doc.set_payment_schedule()
            doc.set_total_in_words()


def release_order(doc, method=None):
    with allocation.allocation_transaction():
        _validate(doc, doc.get_doc_before_save(), release=True)


def protect_order_child(doc, method=None):
    """Standalone children cannot establish an atomic protected parent mutation."""
    with allocation.allocation_transaction():
        old = doc.get_doc_before_save()
        if method == "on_trash":
            old = frappe.get_doc("Purchase Order Item", doc.name, for_update=True)
        update = _updating_items.get()
        if update and doc.parent == update[0] and (not old or old.parent == update[0]):
            return
        rows = [doc, old] if old else [doc]
        protected, quotes = _sources(rows, lock=True)
        if protected:
            _check_references(rows, protected, quotes, lock=True)
            if any(row.material_request_item in protected for row in rows):
                frappe.throw(_("Change shortage-linked items from the Purchase Order, not through a standalone item operation."))


def _verify_update_result(doc, protected, proposed, required_refs):
    actual_refs = {row.name: _reference(row) for row in doc.items if row.material_request_item in protected}
    allocation._check_trace(actual_refs == required_refs)
    allocation._check_trace(allocation.document_quantities(doc, protected) == proposed)


@frappe.whitelist(methods=["GET"])
def get_purchase_order_review(name=None, rows=None, amended_from=None):
    """Capture allocation revisions without locks while a buyer reviews a form."""
    original = frappe.get_doc("Purchase Order", name) if name else None
    if original:
        original.check_permission("read")
    else:
        frappe.has_permission("Purchase Order", "create", throw=True)
    amended = frappe.get_doc("Purchase Order", amended_from) if amended_from and not original else None
    if amended:
        amended.check_permission("read")
    supplied = frappe.parse_json(rows) or []
    if not isinstance(supplied, list) or len(supplied) > 500 or not all(isinstance(row, dict) for row in supplied):
        frappe.throw(_("Provide a valid list of up to 500 Purchase Order lines."))
    source_rows = [*(original.items if original else []), *(amended.items if amended else []), *supplied]
    protected, _ = _sources(source_rows)
    keys = {row.get("material_request_item") for row in source_rows}
    relevant = {key: source for key, source in protected.items() if key in keys}
    states = allocation.allocation_states(relevant, current_order=original.name if original else None)
    return {
        "modified": str(original.modified) if original else None,
        "revisions": {key: state.revision for key, state in states.items()},
        "lines": [
            {"item": relevant[key].ordered_item, "uom": relevant[key].stock_uom,
             "requested": float(relevant[key].requested), "allocated": float(state.used),
             "remaining": float(state.remaining), "current_order": float(state.current),
             "other_orders": float(state.used - state.current),
             "edit_capacity": float(max(relevant[key].requested - (state.used - state.current), 0)),
             "request_line": key}
            for key, state in states.items()
        ],
    }


@frappe.whitelist(methods=["POST", "PUT"])
def update_child_qty_rate(parent_doctype, trans_items, parent_doctype_name, child_docname="items",
                          shortage_order_review=None, modified=None):
    from erpnext.controllers.accounts_controller import update_child_qty_rate as native_update

    if parent_doctype != "Purchase Order":
        return native_update(parent_doctype, trans_items, parent_doctype_name, child_docname)

    with allocation.allocation_transaction():
        # Lock the parent before its children, matching the native document save.
        if not frappe.db.get_value("Purchase Order", parent_doctype_name, for_update=True, wait=False):
            allocation.changed()
        before = frappe.get_doc("Purchase Order", parent_doctype_name, for_update=True)
        before.check_permission("write")
        if modified is not None and str(before.modified) != str(modified):
            allocation.order_changed()
        allocation._check_trace(child_docname == "items")
        changes = frappe.parse_json(trans_items)
        if not isinstance(changes, list) or not all(isinstance(row, dict) for row in changes):
            frappe.throw(_("Provide a valid list of Purchase Order items."))
        old = {row.name: row for row in before.items}
        edits = {}
        additions = []
        for row in changes:
            name = row.get("docname")
            if name:
                if name not in old or name in edits:
                    frappe.throw(_("An Update Items row does not belong to this Purchase Order or is duplicated."))
                edits[name] = row
            elif row.get("material_request") or row.get("material_request_item") or row.get("supplier_quotation_item"):
                frappe.throw(_("Use the Purchase Order workflow to add lines with procurement references."))
            elif row.get("item_code"):
                additions.append(row.get("item_code"))

        doc = frappe.get_doc(before.as_dict())
        doc.set(REVIEW_FIELD, frappe.parse_json(shortage_order_review))
        doc.set("shortage_order_review_modified", modified)
        doc.items = [row for row in doc.items if row.name in edits]
        for row in doc.items:
            edit = edits[row.name]
            if edit.get("item_code"):
                row.qty = edit.get("qty")
                if edit.get("uom"):
                    row.uom = edit["uom"]
                    if row.uom != old[row.name].uom and not edit.get("conversion_factor"):
                        from erpnext.stock.get_item_details import get_conversion_factor

                        row.conversion_factor = get_conversion_factor(row.item_code, row.uom).get("conversion_factor")
                if edit.get("conversion_factor"):
                    row.conversion_factor = edit["conversion_factor"]
                prior = old[row.name]
                if estimate.uses_estimate(before, prior) and estimate.is_quantity_change(row, prior):
                    edit["rate"] = prior.rate
        for item_code in additions:
            doc.append("items", {"item_code": item_code})
        protected, proposed = _validate(doc, before, projected=True)
        native_items = frappe.as_json(changes)
        if not protected:
            return native_update(parent_doctype, native_items, parent_doctype_name, child_docname)

        # The native updater persists children before saving the parent. The narrowly
        # scoped context lets those writes proceed after validation of the full edit.
        required_refs = {row.name: _reference(row) for row in doc.items if row.material_request_item in protected}
        savepoint = "shortage_update_items"
        frappe.db.savepoint(savepoint)
        token = _updating_items.set((before.name, protected, proposed, required_refs))
        try:
            return native_update(parent_doctype, native_items, parent_doctype_name, child_docname)
        except frappe.QueryDeadlockError:
            raise  # MariaDB already rolled back the transaction.
        except Exception:
            frappe.db.rollback(save_point=savepoint)
            raise
        finally:
            _updating_items.reset(token)

"""Exact Material Request line allocations for shortage-backed Purchase Management drafts."""

import hashlib
import json
import re
from collections import defaultdict
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import frappe
from frappe import _

from pharma_erp.pharma_erp import shortage_core as core


PRECISION = Decimal("0.000001")
RECEIPT_SERVICE = "Shortage Purchase Order Draft"
LOCK = " FOR UPDATE NOWAIT"


class PurchaseRequestChanged(frappe.ValidationError):
    pass


class PurchaseAllocationExceeded(frappe.ValidationError):
    pass


def changed(message=None):
    frappe.throw(
        message or _("Purchase Order allocation changed. Your changes were not saved. Refresh and review the latest quantities before confirming."),
        exc=PurchaseRequestChanged,
        title=_("Purchase Request Has Changed"),
    )


def order_changed():
    response = getattr(frappe.local, "response", None)
    if response is not None:
        response["shortage_review_reason"] = "order"
    changed(_("The Purchase Order changed. Your changes were not saved. Refresh and review the latest order before confirming."))


@contextmanager
def allocation_transaction():
    try:
        yield
    except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
        response = getattr(frappe.local, "response", None)
        if response is not None:
            response["shortage_review_reason"] = "contention"
        changed(_("Another purchase update is in progress. Your changes were not saved. Refresh and review before confirming."))


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _decimal(value):
    try:
        amount = Decimal(str(value))
        if amount.is_finite() and 0 <= amount <= Decimal("999999999999999"):
            return amount
    except (InvalidOperation, ValueError):
        pass
    frappe.throw(_("A shortage allocation has an invalid quantity or conversion factor."))


def _stock_quantity(qty, conversion):
    factor = _decimal(conversion)
    if not factor:
        frappe.throw(_("A shortage allocation requires a positive UOM conversion factor."))
    return _decimal(_decimal(qty) * factor).quantize(PRECISION, rounding=ROUND_HALF_UP)


def _check_trace(condition):
    if not condition:
        frappe.throw(_("A shortage procurement link no longer matches its request line, item, scope or UOM."))


def get_links(requests=(), rows=(), *, lock=False):
    if not (requests or rows) or not frappe.db.exists("DocType", core.PROCUREMENT):
        return []
    return frappe.db.sql(
        """SELECT l.material_request, l.request_line, l.shortage, l.ordered_item,
                  l.stock_qty, l.stock_uom, s.company, s.branch, s.warehouse
             FROM `tabPharmacy Shortage Procurement` l
             LEFT JOIN `tabPharmacy Shortage` s ON s.name=l.shortage
            WHERE l.material_request IN %s OR l.request_line IN %s
            ORDER BY l.material_request, l.request_line""" + (LOCK if lock else ""),
        (tuple(sorted(set(requests))) or ("",), tuple(sorted(set(rows))) or ("",)), as_dict=True,
    )


def request_lines(doc, links, roles):
    """Match by exact child identity, including detection of removed or reassigned links."""
    native = {row.name: row for row in doc.items}
    scoped = set()
    lines = {}
    for link in links:
        if link.material_request != doc.name and link.request_line not in native:
            continue
        row = native.get(link.request_line)
        _check_trace(row and link.material_request == doc.name and doc.material_request_type == "Purchase"
                     and link.company == doc.company and row.item_code == link.ordered_item
                     and row.warehouse and row.warehouse == link.warehouse and row.stock_uom
                     and row.stock_uom == link.stock_uom and row.uom and link.branch)
        scope = (link.company, link.branch, link.warehouse)
        if scope not in scoped:
            core.scope_for(*scope, roles=roles)
            scoped.add(scope)
        frappe.get_doc("Item", row.item_code).check_permission("read")
        _check_trace(frappe.db.get_value("Item", row.item_code, "stock_uom") == row.stock_uom)
        requested = _stock_quantity(row.qty, row.conversion_factor)
        _check_trace(requested > 0 and requested == _stock_quantity(row.stock_qty, 1)
                     and requested == _stock_quantity(link.stock_qty, 1))
        lines[row.name] = frappe._dict(link, row=row, requested=requested, request_status=doc.docstatus,
                                       request_modified=doc.modified, request_line_count=len(native))
    return lines


def allocation_states(lines, *, lock=False, exclude_order=None, current_order=None):
    if not lines:
        return {}
    lock_clause = LOCK if lock else ""
    request_items = {(source.material_request, source.ordered_item) for source in lines.values() if not source.ordinary}
    records = frappe.db.sql(
        """SELECT i.name, i.parent, i.material_request, i.material_request_item, i.item_code,
                  i.warehouse, i.uom, i.stock_uom, i.qty, i.conversion_factor, i.stock_qty,
                  i.received_qty, i.schedule_date, p.company, p.supplier, p.docstatus, p.status,
                  mr.parent AS native_request, mr.item_code AS native_item
             FROM `tabPurchase Order Item` i JOIN `tabPurchase Order` p ON p.name=i.parent
             LEFT JOIN `tabMaterial Request Item` mr ON mr.name=i.material_request_item
            WHERE i.material_request_item IN %s OR (i.material_request IN %s AND i.item_code IN %s)
            ORDER BY i.material_request_item, i.parent, i.name""" + lock_clause,
        (tuple(sorted(lines)), tuple(sorted({name for name, item in request_items})),
         tuple(sorted({item for name, item in request_items}))), as_dict=True,
    )
    history = defaultdict(list)
    draft = defaultdict(Decimal)
    submitted = defaultdict(Decimal)
    current = defaultdict(Decimal)
    for record in records:
        source = lines.get(record.material_request_item)
        if not source:
            if record.docstatus in (0, 1) and (record.material_request, record.item_code) in request_items:
                _check_trace(record.native_request == record.material_request and record.native_item == record.item_code)
            continue
        history[record.material_request_item].append(dict(record))
        if record.docstatus not in (0, 1) or (exclude_order and record.parent == exclude_order):
            continue
        matches = (record.material_request == source.material_request and record.item_code == source.ordered_item
                   and record.company == source.company and record.warehouse == source.warehouse
                   and record.stock_uom == source.stock_uom)
        if source.ordinary and not matches:
            continue
        _check_trace(matches)
        quantity = _stock_quantity(record.qty, record.conversion_factor)
        _check_trace(quantity == _stock_quantity(record.stock_qty, 1))
        allocations = draft if record.docstatus == 0 else submitted
        allocations[record.material_request_item] += quantity
        if current_order and record.parent == current_order:
            current[record.material_request_item] += quantity

    return {
        key: frappe._dict(used=draft[key]+submitted[key], draft=draft[key], submitted=submitted[key],
            current=current[key], remaining=max(source.requested-draft[key]-submitted[key], Decimal(0)),
            revision=_digest([source.material_request, key, source.shortage, source.row.uom,
                source.company, source.branch, source.warehouse, source.ordered_item, source.stock_uom,
                source.requested, source.row.conversion_factor, source.row.modified, source.request_status,
                source.request_modified, history[key]]))
        for key, source in lines.items()
    }


def request_allocation_summary(request, protected):
    """Report exact, in-scope lines for a request with shortage traceability."""
    lines = protected.copy()
    warehouses = {source.warehouse for source in protected.values()}
    for row in request.items:
        if (row.name in lines or row.warehouse not in warehouses or not row.stock_uom
                or not frappe.has_permission("Item", "read", row.item_code)):
            continue
        lines[row.name] = frappe._dict(
            ordinary=True, material_request=request.name, request_line=row.name, row=row,
            ordered_item=row.item_code, warehouse=row.warehouse, company=request.company,
            stock_uom=row.stock_uom, requested=_stock_quantity(row.stock_qty, 1),
        )
    states = allocation_states(lines)
    details = [
        dict(line=key, item=source.ordered_item, item_name=source.row.item_name, uom=source.stock_uom,
             requested=source.requested, draft=states[key].draft, submitted=states[key].submitted,
             allocated=states[key].used, remaining=states[key].remaining)
        for key, source in lines.items()
    ]
    if any(states[key].used > source.requested for key, source in lines.items()):
        status = "over"
    elif all(not state.remaining for state in states.values()):
        status = "full"
    elif any(state.used for state in states.values()):
        status = "partial"
    else:
        status = "open"
    return dict(lines=details, status=status, complete=len(lines) == len(request.items))


def source_reference(row):
    if row.get("source_doctype") == "Material Request":
        return row.get("material_request") or row.get("source_name"), row.get("material_request_item") or row.get("source_detail")
    return row.get("material_request"), row.get("material_request_item")


def protected_sources(requests, details, roles, *, lock=False):
    links = get_links(requests, details, lock=lock)
    protected = {}
    for name in sorted({link.material_request for link in links}):
        if lock:
            if not frappe.db.get_value("Material Request", name, for_update=True, wait=False):
                changed()
            # Frappe's document load cannot pass NOWAIT to its child-table query.
            frappe.db.sql(
                """SELECT name FROM `tabMaterial Request Item` WHERE parent=%s
                   AND parenttype='Material Request' AND parentfield='items' ORDER BY name""" + LOCK,
                name,
            )
        if not lock and not frappe.db.exists("Material Request", name):
            changed()
        doc = frappe.get_doc("Material Request", name, for_update=lock)
        doc.check_permission("read")
        protected.update(request_lines(doc, links, roles))
    return protected


def native_reference(request, detail, item, *, lock=False):
    ordinary = frappe.db.get_value(
        "Material Request Item", detail, ["parent", "item_code"], as_dict=True,
        for_update=lock, wait=not lock,
    ) if detail else None
    _check_trace(ordinary and ordinary.parent == request and ordinary.item_code == item)


def order_sources(payload, header, roles):
    """Require exact source identities at save and serialize drafts on the native source rows."""
    rows = payload.get("items", [])
    references = [source_reference(row) for row in rows]
    for row, (name, detail) in zip(rows, references):
        if row.get("shortage_allocation_revision"):
            _check_trace(name and detail)
    requests = {name for name, detail in references if name}
    details = {detail for name, detail in references if detail}
    for row in rows:
        if row.get("source_doctype") == "Material Request":
            if row.get("source_name"):
                requests.add(row["source_name"])
            if row.get("source_detail"):
                details.add(row["source_detail"])
    if header:
        requests.add(header)
    protected = protected_sources(requests, details, roles, lock=True)
    if not protected:
        if any(row.get("shortage_allocation_revision") for row in rows):
            changed()
        return {}, []

    protected_items = {(source.material_request, source.ordered_item) for source in protected.values()}
    selected = []
    for row, (name, detail) in zip(rows, references):
        if row.get("source_doctype") == "Material Request" and (detail in protected or row.get("source_detail") in protected):
            _check_trace(not row.get("source_name") or row["source_name"] == name)
            _check_trace(not row.get("source_detail") or row["source_detail"] == detail)
        if detail not in protected:
            if row.get("shortage_allocation_revision"):
                changed()
            if (name or header, row.get("item_code")) in protected_items:
                # The same item may occur on an ordinary line. Require its actual native identity too.
                native_reference(name or header, detail, row.get("item_code"), lock=True)
            continue
        source = protected[detail]
        if source.request_status == 2:
            changed()
        _check_trace(name == source.material_request and source.ordered_item == row.get("item_code")
                     and payload.get("company") == source.company and payload.get("warehouse") == source.warehouse
                     and (row.get("warehouse") or payload.get("warehouse")) == source.warehouse)
        selected.append((row, source))
    return protected, selected


def _verified_quantity(row, source):
    uom = row.get("uom") or source.row.uom
    if uom == source.stock_uom:
        factor = 1
    elif uom == source.row.uom:
        factor = source.row.conversion_factor
    else:
        factor = frappe.db.get_value("UOM Conversion Detail", {"parent": source.ordered_item, "uom": uom}, "conversion_factor")
    submitted_factor = row.get("conversion_factor")
    _check_trace(factor and (not submitted_factor or _decimal(submitted_factor) == _decimal(factor)))
    quantity = _stock_quantity(row.get("qty"), factor)
    if quantity <= 0:
        frappe.throw(_("Order quantity must be positive in Stock UOM."))
    return quantity, uom, factor


def _proposed_quantity(row, source):
    quantity, uom, factor = _verified_quantity(row, source)
    row.update(uom=uom, conversion_factor=float(factor), material_request=source.material_request,
               material_request_item=source.request_line)
    return quantity


def validate_draft(payload, selected):
    if not selected:
        return None, {}
    token = payload.get("shortage_order_token")
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
        frappe.throw(_("Reload the Purchase Request before creating this shortage order draft."))
    fingerprint = _digest(payload)
    action = frappe._dict(name=_digest([RECEIPT_SERVICE, frappe.session.user, token]), fingerprint=fingerprint)
    receipt = frappe.db.get_value("Integration Request", action.name,
        ["integration_request_service", "reference_doctype", "reference_docname", "data"],
        as_dict=True, for_update=True, wait=False)
    if receipt:
        data = frappe.parse_json(receipt.data) or {}
        if (receipt.integration_request_service != RECEIPT_SERVICE or receipt.reference_doctype != "Purchase Order"
                or data.get("fingerprint") != fingerprint):
            frappe.throw(_("This draft action was already used with different values. Reload the request."))
        if not frappe.db.get_value("Purchase Order", receipt.reference_docname, for_update=True, wait=False):
            frappe.throw(_("The earlier Purchase Order was deleted. Reload the request before allocating again."))
        previous = frappe.get_doc("Purchase Order", receipt.reference_docname, for_update=True)
        previous.check_permission("read")
        if previous.docstatus != 0 or str(previous.modified) != data.get("modified"):
            frappe.throw(_("The earlier Purchase Order changed. Reload the request before allocating again."))
        action.existing = previous
        return action, {}

    lines = {source.request_line: source for row, source in selected}
    states = allocation_states(lines, lock=True)
    proposed = defaultdict(Decimal)
    for row, source in selected:
        state = states[source.request_line]
        if row.get("shortage_allocation_revision") != state.revision:
            changed()
        proposed[source.request_line] += _proposed_quantity(row, source)
    check_capacity(lines, states, proposed)
    return action, dict(proposed)


def check_capacity(lines, states, proposed):
    exceeded = [key for key, quantity in proposed.items() if states[key].used + quantity > lines[key].requested]
    if not exceeded:
        return
    requests = {lines[key].material_request for key in exceeded}
    full = all(
        not any(states[key].remaining for key in lines if lines[key].material_request == request)
        and sum(source.material_request == request for source in lines.values()) ==
        next(source.request_line_count for source in lines.values() if source.material_request == request)
        for request in requests
    )
    title = _("Purchase Request Fully Allocated") if full else _("Purchase Quantity Exceeds Availability")
    intro = (_("No additional purchase order can be created from this request.") if full else
             _("Order quantity exceeds the remaining shortage request allocation. Adjust the proposed quantity and confirm again."))
    details = [
        _("{0}: {1} requested, {2} allocated, {3} remaining {4}.").format(
            frappe.utils.escape_html(lines[key].ordered_item),
            format(lines[key].requested.normalize(), "f"),
            format(states[key].used.normalize(), "f"),
            format(states[key].remaining.normalize(), "f"),
            frappe.utils.escape_html(lines[key].stock_uom),
        ) for key in exceeded
    ]
    frappe.throw(intro + "<br>" + "<br>".join(details), exc=PurchaseAllocationExceeded, title=title)


def document_quantities(doc, protected, *, persisted=True):
    actual = defaultdict(Decimal)
    for item in doc.items:
        if item.material_request_item in protected:
            source = protected[item.material_request_item]
            _check_trace(item.material_request == source.material_request and item.item_code == source.ordered_item
                         and item.warehouse == source.warehouse and item.stock_uom == source.stock_uom
                         and doc.company == source.company and item.uom and item.conversion_factor)
            quantity, _, _ = _verified_quantity(item, source)
            if persisted:
                _check_trace(quantity == _stock_quantity(item.stock_qty, 1))
            actual[item.material_request_item] += quantity
    return dict(actual)


def record_draft(action, doc, proposed, protected):
    actual = document_quantities(doc, protected)
    if dict(actual) != proposed:
        frappe.throw(_("The saved order rows no longer match the verified shortage allocation."))
    # Internal receipt with the existing framework record. Keep it in the PO transaction.
    receipt = frappe.get_doc({"doctype": "Integration Request", "integration_request_service": RECEIPT_SERVICE,
        "is_remote_request": 0, "status": "Completed", "reference_doctype": "Purchase Order",
        "reference_docname": doc.name, "data": frappe.as_json({"fingerprint": action.fingerprint,
                                                               "modified": str(doc.modified)})})
    receipt.flags._name = action.name
    receipt.insert(ignore_permissions=True)

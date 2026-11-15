from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json

import frappe
from frappe.utils import cint, flt, now_datetime

from pharma_erp.pharma_erp.location_service import (
    get_allocated_qty,
    get_unallocated_qty,
    post_movement,
    validate_location,
)


EPSILON = 1e-9
SETTING_DOCTYPE = "Pharmacy Purchase Settings"
SOURCE_DOCTYPES = {"Purchase Receipt", "Purchase Invoice"}


def _enabled():
    if not frappe.get_meta(SETTING_DOCTYPE).has_field("enable_automatic_putaway"):
        return False
    return cint(
        frappe.db.get_single_value(
            SETTING_DOCTYPE,
            "enable_automatic_putaway",
        )
    ) == 1


def _eligible(doc):
    if doc.doctype not in SOURCE_DOCTYPES:
        return False
    if cint(doc.get("docstatus")) != 1:
        return False
    if cint(doc.get("is_return")):
        return False
    if doc.doctype == "Purchase Invoice" and not cint(doc.get("update_stock")):
        return False
    return _enabled()


def _item_rows(doc):
    return {
        row.name: row
        for row in (doc.get("items") or [])
        if row.get("name")
    }


def _source_error(sle, message):
    frappe.throw(
        "Automatic Putaway source validation failed for Stock Ledger Entry "
        f"{sle.get('name')}: {message}"
    )


def _same_qty(first, second):
    return flt(flt(first) - flt(second), 6) == 0


def _batch_slices(doc, sle):
    """Resolve stock-UOM quantities from the official inward Bundle or SLE."""
    quantity = flt(sle.get("actual_qty"), 6)
    if quantity <= 0:
        _source_error(sle, "the incoming quantity must be positive.")

    bundle_name = sle.get("serial_and_batch_bundle")
    if not bundle_name:
        batch_no = (sle.get("batch_no") or "").strip()
        if cint(sle.get("has_batch_no")) and not batch_no:
            _source_error(sle, "a batch-tracked receipt has no batch or Bundle.")
        return [(batch_no or None, quantity)]

    bundle = frappe.db.get_value(
        "Serial and Batch Bundle",
        bundle_name,
        [
            "name", "docstatus", "is_cancelled", "is_rejected",
            "item_code", "warehouse", "voucher_type", "voucher_no",
            "voucher_detail_no", "type_of_transaction", "total_qty",
            "has_batch_no",
        ],
        as_dict=True,
    )
    if not bundle:
        _source_error(sle, f"Bundle {bundle_name} does not exist.")
    if cint(bundle.get("docstatus")) != 1 or cint(bundle.get("is_cancelled")):
        _source_error(sle, f"Bundle {bundle_name} is not submitted and active.")
    expected = {
        "item_code": sle.get("item_code"),
        "warehouse": sle.get("warehouse"),
        "voucher_type": doc.doctype,
        "voucher_no": doc.name,
        "voucher_detail_no": sle.get("voucher_detail_no"),
        "type_of_transaction": "Inward",
    }
    for fieldname, value in expected.items():
        if bundle.get(fieldname) != value:
            _source_error(sle, f"Bundle {bundle_name} has mismatched {fieldname}.")
    if cint(bundle.get("is_rejected")):
        _source_error(sle, "a rejected Bundle cannot allocate accepted stock.")

    entries = frappe.get_all(
        "Serial and Batch Entry",
        filters={
            "parent": bundle_name,
            "parenttype": "Serial and Batch Bundle",
            "parentfield": "entries",
        },
        fields=["name", "batch_no", "serial_no", "qty", "warehouse"],
        order_by="idx asc, name asc",
    )
    if not entries:
        _source_error(sle, f"Bundle {bundle_name} has no entries.")

    slices = {}
    total = 0.0
    batched = cint(sle.get("has_batch_no")) or cint(bundle.get("has_batch_no"))
    for entry in entries:
        entry_qty = flt(entry.get("qty"), 6)
        batch_no = (entry.get("batch_no") or "").strip()
        entry_warehouse = entry.get("warehouse")
        if entry_qty <= 0:
            _source_error(sle, f"Bundle {bundle_name} has a non-positive entry.")
        if entry_warehouse and entry_warehouse != sle.get("warehouse"):
            _source_error(sle, f"Bundle {bundle_name} has a wrong entry Warehouse.")
        if batched and not batch_no:
            _source_error(sle, f"Bundle {bundle_name} has an entry without a Batch.")
        slices[batch_no] = flt(slices.get(batch_no, 0) + entry_qty, 6)
        total += entry_qty

    if not _same_qty(total, quantity):
        _source_error(sle, f"Bundle {bundle_name} entries do not match the SLE quantity.")
    if not _same_qty(bundle.get("total_qty"), quantity):
        _source_error(sle, f"Bundle {bundle_name} total does not match the SLE quantity.")
    return [(batch_no or None, slices[batch_no]) for batch_no in sorted(slices)]


def _stock_rows(doc):
    """Read accepted inward stock only, without changing ERPNext stock."""
    rows = frappe.db.sql(
        """
        SELECT name, item_code, warehouse, actual_qty, batch_no,
               voucher_detail_no, serial_and_batch_bundle, has_batch_no
        FROM `tabStock Ledger Entry`
        WHERE voucher_type=%s
          AND voucher_no=%s
          AND actual_qty > 0
          AND is_cancelled=0
        ORDER BY creation ASC, name ASC
        """,
        (doc.doctype, doc.name),
        as_dict=True,
    )

    item_rows = _item_rows(doc)
    grouped = {}
    received = {}
    for sle in rows:
        source_row_name = sle.get("voucher_detail_no")
        source_row = item_rows.get(source_row_name)
        if not source_row:
            _source_error(sle, "the source item row is missing.")
        warehouse = sle.get("warehouse")
        item_code = sle.get("item_code")
        if not warehouse or item_code != source_row.get("item_code"):
            _source_error(sle, "the source Item or Warehouse is inconsistent.")

        accepted_warehouse = source_row.get("warehouse")
        if warehouse != accepted_warehouse:
            if warehouse == source_row.get("rejected_warehouse"):
                continue
            _source_error(sle, "the SLE is outside the source row destination.")
        if flt(source_row.get("conversion_factor")) <= 0:
            _source_error(sle, "the source UOM conversion factor is invalid.")

        for batch_no, quantity in _batch_slices(doc, sle):
            key = (warehouse, item_code, batch_no or "", source_row_name)
            bucket = grouped.setdefault(
                key,
                {
                    "warehouse": warehouse,
                    "item_code": item_code,
                    "batch_no": batch_no,
                    "source_row": source_row_name,
                    "stock_qty": 0.0,
                },
            )
            bucket["stock_qty"] = flt(bucket["stock_qty"] + quantity, 6)
            received[source_row_name] = flt(
                received.get(source_row_name, 0) + quantity, 6
            )

    for source_row_name, quantity in received.items():
        if not _same_qty(quantity, item_rows[source_row_name].get("stock_qty")):
            frappe.throw(
                "Automatic Putaway received stock does not match the source "
                f"stock quantity for row {source_row_name}."
            )

    return sorted(
        grouped.values(),
        key=lambda row: (
            row["warehouse"], row["source_row"],
            row["item_code"], row["batch_no"] or "",
        ),
    )


def _rule(item_code, warehouse):
    fields = [
        "name",
        "item_code",
        "primary_location",
        "overflow_location",
        "priority",
    ]
    base_filters = {
        "warehouse": warehouse,
        "disabled": 0,
    }
    order_by = "priority asc, modified desc, name asc"

    exact = frappe.get_all(
        "Pharmacy Item Location Rule",
        filters={**base_filters, "item_code": item_code},
        fields=fields,
        order_by=order_by,
        limit_page_length=1,
    )
    if exact:
        return exact[0]

    item_group = frappe.db.get_value("Item", item_code, "item_group")
    if not item_group:
        return None

    grouped = frappe.get_all(
        "Pharmacy Item Location Rule",
        filters={**base_filters, "item_group": item_group},
        fields=fields,
        order_by=order_by,
        limit_page_length=50,
    )
    for candidate in grouped:
        if not (candidate.get("item_code") or "").strip():
            return candidate
    return None


def _destination(rule, warehouse):
    if not rule:
        return None, 0

    for fieldname, is_overflow in (
        ("primary_location", 0),
        ("overflow_location", 1),
    ):
        location = rule.get(fieldname)
        if not location:
            continue
        target = frappe.db.get_value(
            "Pharmacy Storage Location",
            location,
            ["name", "warehouse", "disabled"],
            as_dict=True,
        )
        if not target or target.get("warehouse") != warehouse or cint(target.get("disabled")):
            continue
        return location, is_overflow

    return None, 0


def _status(allocated_qty, unallocated_qty):
    if unallocated_qty <= EPSILON:
        return "Allocated"
    if allocated_qty > EPSILON:
        return "Partially Allocated"
    return "Unallocated"

PUTAWAY_DOCTYPE = "Pharmacy Putaway"
PUTAWAY_ITEM_DOCTYPE = "Pharmacy Putaway Item"
_OPERATION = ContextVar("pharma_automatic_putaway_operation", default=None)
HEADER_FIELDS = (
    "warehouse", "source_voucher_type", "source_voucher_no",
    "automatic_putaway", "source_event_key",
)
ROW_TEXT_FIELDS = (
    "item_code", "batch_no", "to_location", "source_voucher_row",
    "allocation_status", "allocation_reason", "location_rule",
)
ROW_QUANTITY_FIELDS = (
    "qty", "stock_qty", "allocated_qty", "unallocated_qty",
)


def _key(prefix, values):
    payload = json.dumps(values, ensure_ascii=True, separators=(",", ":"))
    return prefix + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _event_key(source_type, source_name, warehouse):
    return _key("APW|", [source_type, source_name, warehouse])


def _movement_key(putaway, row, reversal=False):
    return _key(
        "APW-C|" if reversal else "APW-S|",
        [
            putaway.get("source_voucher_type"),
            putaway.get("source_voucher_no"),
            putaway.get("warehouse"),
            row.get("source_voucher_row"),
            row.get("item_code"),
            row.get("batch_no") or "",
        ],
    )


def _require_schema():
    required = {
        PUTAWAY_DOCTYPE: HEADER_FIELDS,
        PUTAWAY_ITEM_DOCTYPE: (
            *ROW_TEXT_FIELDS, *ROW_QUANTITY_FIELDS,
            "source_qty", "conversion_factor", "is_overflow",
        ),
    }
    for doctype, fields in required.items():
        meta = frappe.get_meta(doctype)
        missing = [name for name in fields if not meta.has_field(name)]
        if missing:
            frappe.throw(
                f"Automatic Putaway schema is incomplete for {doctype}: "
                + ", ".join(missing)
            )


def _source_lock(doc):
    if doc.doctype not in SOURCE_DOCTYPES:
        frappe.throw("Unsupported Automatic Putaway source.")
    fields = "name, docstatus, is_return"
    if doc.doctype == "Purchase Invoice":
        fields += ", update_stock"
    rows = frappe.db.sql(
        f"SELECT {fields} FROM `tab{doc.doctype}` WHERE name=%s FOR UPDATE",
        (doc.name,),
        as_dict=True,
    )
    if not rows:
        frappe.throw("Automatic Putaway source document does not exist.")
    return rows[0]


def _existing_putaways(doc):
    return frappe.db.sql(
        """
        SELECT name, warehouse, docstatus, source_event_key
        FROM `tabPharmacy Putaway`
        WHERE automatic_putaway=1
          AND source_voucher_type=%s AND source_voucher_no=%s
        ORDER BY warehouse ASC, name ASC
        FOR UPDATE
        """,
        (doc.doctype, doc.name),
        as_dict=True,
    )


def _lock_inventory(rows):
    keys = sorted({
        (row.get("warehouse"), row.get("item_code"))
        for row in rows
        if row.get("warehouse") and row.get("item_code")
    })
    for warehouse, item_code in keys:
        bins = frappe.db.sql(
            """
            SELECT name FROM `tabBin`
            WHERE warehouse=%s AND item_code=%s FOR UPDATE
            """,
            (warehouse, item_code),
            as_dict=True,
        )
        if not bins:
            frappe.throw("Official Warehouse stock row is missing for Automatic Putaway.")
        frappe.db.sql(
            """
            SELECT name, qty FROM `tabPharmacy Location Balance`
            WHERE warehouse=%s AND item_code=%s
            ORDER BY name ASC FOR UPDATE
            """,
            (warehouse, item_code),
            as_dict=True,
        )


def _plan_items(doc, warehouse, rows):
    item_rows = _item_rows(doc)
    available = {}
    planned = []
    for source in rows:
        stock_qty = flt(source["stock_qty"], 6)
        source_row = item_rows[source["source_row"]]
        conversion = flt(source_row.get("conversion_factor"), 9)
        if stock_qty <= 0 or conversion <= 0:
            frappe.throw("Automatic Putaway source quantities are invalid.")

        rule = _rule(source["item_code"], warehouse)
        destination, overflow = _destination(rule, warehouse)
        allocated = 0.0
        reason = "No matching rule" if not rule else "No valid destination"
        if destination:
            balance_key = (source["item_code"], source["batch_no"] or "")
            if balance_key not in available:
                available[balance_key] = max(
                    flt(get_unallocated_qty(
                        source["item_code"], warehouse, source["batch_no"]
                    ), 6),
                    0,
                )
            allocated = flt(min(stock_qty, available[balance_key]), 6)
            available[balance_key] = flt(available[balance_key] - allocated, 6)
            reason = (
                "Allocated" if _same_qty(allocated, stock_qty)
                else "Insufficient unallocated stock"
            )
        unallocated = flt(stock_qty - allocated, 6)
        planned.append({
            "item_code": source["item_code"],
            "batch_no": source["batch_no"],
            "qty": allocated,
            "to_location": destination if allocated > 0 else None,
            "is_overflow": overflow if allocated > 0 else 0,
            "source_voucher_row": source["source_row"],
            "source_qty": flt(stock_qty / conversion, 9),
            "stock_qty": stock_qty,
            "conversion_factor": conversion,
            "allocated_qty": allocated,
            "unallocated_qty": unallocated,
            "allocation_status": _status(allocated, unallocated),
            "allocation_reason": reason,
            "location_rule": rule.get("name") if rule else None,
        })
    return planned


def _signature(putaway):
    header = tuple(
        cint(putaway.get(name)) if name == "automatic_putaway"
        else (putaway.get(name) or "")
        for name in HEADER_FIELDS
    )
    items = []
    for row in putaway.get("items") or []:
        items.append((
            tuple(row.get(name) or "" for name in ROW_TEXT_FIELDS),
            tuple(flt(row.get(name), 6) for name in ROW_QUANTITY_FIELDS),
            flt(row.get("source_qty"), 9),
            flt(row.get("conversion_factor"), 9),
            cint(row.get("is_overflow")),
        ))
    return header, tuple(items)


@contextmanager
def _operation(action, putaway):
    token = _OPERATION.set((action, _signature(putaway)))
    try:
        yield
    finally:
        _OPERATION.reset(token)


def _assert_operation(action, putaway):
    active = _OPERATION.get()
    if not active or active != (action, _signature(putaway)):
        frappe.throw(
            "Automatic Putaway records are managed through the source "
            "Purchase Receipt or stock-updating Purchase Invoice."
        )
    if cint(putaway.get("automatic_putaway")) != 1:
        frappe.throw("Automatic Putaway identity cannot be changed.")
    expected_key = _event_key(
        putaway.get("source_voucher_type"),
        putaway.get("source_voucher_no"),
        putaway.get("warehouse"),
    )
    if putaway.get("source_event_key") != expected_key:
        frappe.throw("Automatic Putaway source event key is inconsistent.")


def is_automatic_putaway(putaway):
    if cint(putaway.get("automatic_putaway")) or putaway.get("source_event_key"):
        return True
    if not putaway.get("name") or not putaway.meta.has_field("automatic_putaway"):
        return False
    stored = frappe.db.get_value(
        PUTAWAY_DOCTYPE, putaway.name,
        ["automatic_putaway", "source_event_key"], as_dict=True,
    )
    return bool(stored and (
        cint(stored.get("automatic_putaway")) or stored.get("source_event_key")
    ))


def validate_automatic_putaway(putaway):
    _assert_operation("create", putaway)
    _require_schema()
    if (
        not putaway.get("warehouse")
        or not putaway.get("source_voucher_no")
        or not putaway.get("posting_datetime")
    ):
        frappe.throw("Automatic Putaway requires a source and Warehouse.")
    if putaway.get("source_voucher_type") not in SOURCE_DOCTYPES:
        frappe.throw("Automatic Putaway source type is invalid.")
    if not putaway.get("items"):
        frappe.throw("Automatic Putaway requires source item rows.")

    requested = {}
    seen = set()
    for row in putaway.get("items"):
        item_code = row.get("item_code")
        source_row = row.get("source_voucher_row")
        stock = flt(row.get("stock_qty"), 6)
        allocated = flt(row.get("allocated_qty"), 6)
        unallocated = flt(row.get("unallocated_qty"), 6)
        conversion = flt(row.get("conversion_factor"), 9)
        if not item_code or not source_row or stock <= 0 or conversion <= 0:
            frappe.throw("Automatic Putaway source item metadata is invalid.")
        key = (source_row, item_code, row.get("batch_no") or "")
        if key in seen:
            frappe.throw("Automatic Putaway contains a duplicated source item slice.")
        seen.add(key)
        if allocated < 0 or unallocated < 0:
            frappe.throw("Automatic Putaway allocations cannot be negative.")
        if not _same_qty(stock, allocated + unallocated):
            frappe.throw("Automatic Putaway allocated and unallocated quantities do not balance.")
        if not _same_qty(row.get("qty"), allocated):
            frappe.throw("Automatic Putaway movement quantity differs from its allocation.")
        if not _same_qty(row.get("source_qty"), flt(stock / conversion, 9)):
            frappe.throw("Automatic Putaway source UOM quantity is inconsistent.")
        if row.get("allocation_status") != _status(allocated, unallocated):
            frappe.throw("Automatic Putaway allocation status is inconsistent.")
        if allocated > 0:
            validate_location(row.get("to_location"), putaway.get("warehouse"))
            balance_key = (item_code, row.get("batch_no") or "")
            requested[balance_key] = flt(requested.get(balance_key, 0) + allocated, 6)
        elif row.get("to_location"):
            frappe.throw("An unallocated receipt row cannot claim a destination location.")
    for (item_code, batch_no), quantity in requested.items():
        if quantity > get_unallocated_qty(
            item_code, putaway.get("warehouse"), batch_no or None
        ) + EPSILON:
            frappe.throw("Automatic Putaway exceeds currently unallocated official stock.")


def post_automatic_putaway(putaway):
    _assert_operation("create", putaway)
    for row in putaway.get("items") or []:
        quantity = flt(row.get("qty"), 6)
        if quantity > 0:
            post_movement(
                movement_type="Putaway",
                warehouse=putaway.get("warehouse"),
                item_code=row.get("item_code"),
                batch_no=row.get("batch_no"),
                qty=quantity,
                to_location=row.get("to_location"),
                reference_doctype=PUTAWAY_DOCTYPE,
                reference_name=putaway.name,
                reference_row=row.name,
                dedupe_key=_movement_key(putaway, row),
                remarks=putaway.get("remarks"),
            )


def before_cancel_automatic_putaway(putaway):
    _assert_operation("cancel", putaway)
    required = {}
    required_free = {}
    for row in putaway.get("items") or []:
        quantity = flt(row.get("qty"), 6)
        balance_key = (row.get("item_code"), row.get("batch_no") or "")
        required_free[balance_key] = flt(
            required_free.get(balance_key, 0) + flt(row.get("unallocated_qty"), 6), 6
        )
        if quantity <= 0:
            continue
        original = frappe.db.get_value(
            "Pharmacy Location Movement",
            {"dedupe_key": _movement_key(putaway, row)},
            [
                "name", "warehouse", "item_code", "batch_no", "qty",
                "from_location", "to_location",
                "reference_doctype", "reference_name", "reference_row",
            ],
            as_dict=True,
        )
        expected = {
            "warehouse": putaway.get("warehouse"),
            "item_code": row.get("item_code"),
            "batch_no": row.get("batch_no") or "",
            "from_location": "",
            "to_location": row.get("to_location"),
            "reference_doctype": PUTAWAY_DOCTYPE,
            "reference_name": putaway.name,
            "reference_row": row.name,
        }
        if not original or not _same_qty(original.get("qty"), quantity):
            frappe.throw("Automatic Putaway original movement is missing or inconsistent.")
        if any((original.get(key) or "") != value for key, value in expected.items()):
            frappe.throw("Automatic Putaway original movement linkage is inconsistent.")
        key = (row.get("item_code"), row.get("batch_no") or "", row.get("to_location"))
        required[key] = flt(required.get(key, 0) + quantity, 6)

    for (item_code, batch_no, location), quantity in required.items():
        available = get_allocated_qty(
            item_code, putaway.get("warehouse"), batch_no or None, location
        )
        if quantity > available + EPSILON:
            frappe.throw(
                "Cannot cancel the source receipt: its automatically allocated "
                "location stock has been consumed or transferred. "
                "Restore the required location balance before cancelling."
            )
    for (item_code, batch_no), quantity in required_free.items():
        available = get_unallocated_qty(
            item_code, putaway.get("warehouse"), batch_no or None
        )
        if quantity > available + EPSILON:
            frappe.throw(
                "Cannot cancel the source receipt: its originally unallocated "
                "quantity no longer has enough free official stock. "
                "Review subsequent location allocations and stock usage first."
            )


def reverse_automatic_putaway(putaway):
    _assert_operation("cancel", putaway)
    for row in putaway.get("items") or []:
        quantity = flt(row.get("qty"), 6)
        if quantity > 0:
            post_movement(
                movement_type="Putaway Cancel",
                warehouse=putaway.get("warehouse"),
                item_code=row.get("item_code"),
                batch_no=row.get("batch_no"),
                qty=quantity,
                from_location=row.get("to_location"),
                reference_doctype=PUTAWAY_DOCTYPE,
                reference_name=putaway.name,
                reference_row=row.name,
                dedupe_key=_movement_key(putaway, row, reversal=True),
                remarks=putaway.get("remarks"),
            )


def protect_automatic_putaway(putaway):
    frappe.throw(
        "Automatic Putaway records must be retained unchanged for the source audit trail."
    )


def _create_putaway(doc, warehouse, rows):
    _require_schema()
    plan = {
        "doctype": PUTAWAY_DOCTYPE,
        "posting_datetime": now_datetime(),
        "warehouse": warehouse,
        "source_voucher_type": doc.doctype,
        "source_voucher_no": doc.name,
        "automatic_putaway": 1,
        "source_event_key": _event_key(doc.doctype, doc.name, warehouse),
        "items": _plan_items(doc, warehouse, rows),
        "remarks": f"Automatic Putaway after Stock-in: {doc.doctype} {doc.name}",
    }
    putaway = frappe.get_doc(plan)
    if not getattr(putaway, "supports_automatic_putaway", False):
        frappe.throw("Automatic Putaway controller integration is not installed.")
    putaway.flags.ignore_permissions = True
    # Automatic rows can have qty=0 and no destination. The trusted-context
    # validator above enforces every source and allocation invariant instead.
    # The existing mandatory fields and manual Putaway path remain unchanged.
    putaway.flags.ignore_mandatory = True
    with _operation("create", putaway):
        putaway.insert(ignore_permissions=True)
        putaway.submit()
    return putaway.name


def _submit(doc):
    if not _eligible(doc):
        return {"status": "SKIPPED", "reason": "feature_off_or_source_excluded"}
    _require_schema()
    source = _source_lock(doc)
    if cint(source.get("docstatus")) != 1 or cint(source.get("is_return")):
        frappe.throw("Automatic Putaway requires a submitted non-return source.")
    if doc.doctype == "Purchase Invoice" and not cint(source.get("update_stock")):
        frappe.throw("Automatic Putaway requires a stock-updating Purchase Invoice.")

    existing = _existing_putaways(doc)
    if existing:
        for row in existing:
            expected = _event_key(doc.doctype, doc.name, row.get("warehouse"))
            if row.get("source_event_key") != expected or cint(row.get("docstatus")) != 1:
                frappe.throw("Existing Automatic Putaway requires review before retry.")
        return {
            "status": "SKIPPED", "reason": "already_processed",
            "putaways": [row.get("name") for row in existing],
        }
    if getattr(doc, "_action", None) != "submit":
        frappe.throw(
            "Automatic Putaway starts only during original source submission. "
            "Historical stock is not backfilled."
        )

    source_rows = _stock_rows(doc)
    if not source_rows:
        return {"status": "SKIPPED", "reason": "no_accepted_stock_in"}
    _lock_inventory(source_rows)
    by_warehouse = defaultdict(list)
    for row in source_rows:
        by_warehouse[row["warehouse"]].append(row)
    created = [
        _create_putaway(doc, warehouse, rows)
        for warehouse, rows in sorted(by_warehouse.items())
    ]
    return {"status": "PASS", "created": created}


def _cancel(doc):
    if doc.doctype not in SOURCE_DOCTYPES:
        return {"status": "SKIPPED", "reason": "source_excluded"}
    if not frappe.get_meta(PUTAWAY_DOCTYPE).has_field("automatic_putaway"):
        return {"status": "SKIPPED", "reason": "schema_not_installed"}
    _require_schema()
    source = _source_lock(doc)
    existing = _existing_putaways(doc)
    if any(cint(row.get("docstatus")) == 0 for row in existing):
        frappe.throw("An incomplete Automatic Putaway requires review before cancellation.")
    active = [row for row in existing if cint(row.get("docstatus")) == 1]
    if not active:
        return {"status": "SKIPPED", "reason": "no_active_automatic_putaway"}
    if cint(source.get("docstatus")) != 1 or cint(source.get("is_return")):
        frappe.throw("The Automatic Putaway source must still be submitted before cancellation.")
    if doc.doctype == "Purchase Invoice" and not cint(source.get("update_stock")):
        frappe.throw("The Automatic Putaway source stock flag is inconsistent.")
    if getattr(doc, "_action", None) != "cancel":
        frappe.throw("Cancel Automatic Putaway through the source document cancellation.")
    cancelled = []
    for row in active:
        putaway = frappe.get_doc(PUTAWAY_DOCTYPE, row.get("name"))
        if putaway.get("source_event_key") != _event_key(
            doc.doctype, doc.name, putaway.get("warehouse")
        ):
            frappe.throw("Automatic Putaway source linkage is inconsistent.")
        stock_rows = [
            {"warehouse": putaway.get("warehouse"), "item_code": item.get("item_code")}
            for item in putaway.get("items") or []
        ]
        _lock_inventory(stock_rows)
        putaway.flags.ignore_permissions = True
        with _operation("cancel", putaway):
            putaway.cancel()
        cancelled.append(putaway.name)
    return {"status": "PASS", "cancelled": cancelled}


def on_submit_purchase_receipt(doc, method=None):
    return _submit(doc)


def on_submit_purchase_invoice(doc, method=None):
    return _submit(doc)


def before_cancel_purchase_receipt(doc, method=None):
    return _cancel(doc)


def before_cancel_purchase_invoice(doc, method=None):
    return _cancel(doc)

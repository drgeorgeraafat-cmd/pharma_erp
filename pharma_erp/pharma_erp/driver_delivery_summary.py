"""Internal read-only delivery facts and summaries on the installed schema."""

from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
import json
import re
from zoneinfo import ZoneInfo

from pharma_erp.pharma_erp.driver_delivery_entitlement import (
    CURRENCY, REASONS, _rate as _tariff_amount, _revision, decode_context, storage_ready,
)
from pharma_erp.pharma_erp.driver_delivery_summary_access import authorize, can_read

TIMEZONE = ZoneInfo("Africa/Cairo")
OUTCOMES = {"dispatch", "success", "return", "failure", "cancellation"}
FAILURE_REASONS = {
    "Customer Not Answering", "Customer Refused Order", "Wrong Address",
    "Payment Problem", "Delivery Failed",
}
RETURN_REASONS = FAILURE_REASONS | {
    "Returned for Add-on", "Customer Requested Additional Items", "Customer Cancelled Order",
    "Cancelled", "Other",
}
RETURN_OUTCOMES = {"Returned for Add-on", "Customer Cancelled Order", "Cancelled"}
OPEN_STATES = {"Draft", "Ready for Delivery", "Out for Delivery", "Returning to Pharmacy", "Returned to Pharmacy"}
REVIEW_STATES = {
    "Awaiting Manager Review", "Credit Note Draft", "Return Completed",
    "Partial Return Awaiting Review", "Partial Credit Note Draft", "Partial Return Completed",
}


@dataclass(frozen=True)
class Filters:
    company: str
    branch: str
    warehouse: str | None
    driver: str | None
    zone: str | None
    shift: str | None
    outcome: str | None
    from_date: date
    to_date: date

    @property
    def start(self):
        return datetime.combine(self.from_date, datetime.min.time())

    @property
    def end(self):
        return datetime.combine(self.to_date + timedelta(days=1), datetime.min.time())

    def contains(self, at):
        return at is not None and self.start <= at < self.end


def _name(value, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or len(value) > 140 or any(ord(char) < 32 for char in value):
        raise ValueError("Invalid delivery filter identifier.")
    value = value.strip()
    if not value and required:
        raise ValueError("Company and Branch are required.")
    return value or None


def _iso_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Use YYYY-MM-DD delivery dates.")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("Invalid delivery date.") from None


def normalize_filters(values, today):
    if not isinstance(values, dict) or set(values) - Filters.__dataclass_fields__.keys():
        raise ValueError("Unknown delivery summary filter.")
    last = _iso_date(values["to_date"]) if "to_date" in values else today
    if "from_date" not in values and last.toordinal() <= 6:
        raise ValueError("Invalid default delivery period.")
    first = _iso_date(values["from_date"]) if "from_date" in values else last - timedelta(days=6)
    if first > last or (last - first).days >= 92 or last == date.max:
        raise ValueError("Choose a delivery period from 1 to 92 inclusive days.")
    outcome = _name(values.get("outcome"))
    if outcome and outcome not in OUTCOMES:
        raise ValueError("Invalid delivery outcome.")
    return Filters(
        _name(values.get("company"), True), _name(values.get("branch"), True),
        *(_name(values.get(key)) for key in ("warehouse", "driver", "zone", "shift")),
        outcome, first, last,
    )


def _timestamp(value):
    if isinstance(value, datetime):
        # MariaDB values are site-local, without a UTC offset.
        return value if value.tzinfo is None else value.astimezone(TIMEZONE).replace(tzinfo=None)
    if isinstance(value, str) and (" " in value or "T" in value):
        try:
            return _timestamp(datetime.fromisoformat(value))
        except ValueError:
            pass
    return None


def _batches(values):
    values = sorted(set(filter(None, values)))
    for start in range(0, len(values), 250):
        yield tuple(values[start:start + 250])


# These statements only discover candidate roots. Every event is independently
# dated and authorized below. Include undated terminal evidence for Exceptions.
ROOT_CANDIDATES = """
    SELECT i.name
    FROM `tabSales Invoice` i
    WHERE i.company = %(company)s AND i.custom_order_type = 'Home Delivery'
      AND i.docstatus IN (1, 2) AND i.is_return = 0
      AND (i.custom_pharmacy_branch = %(branch)s OR COALESCE(i.custom_pharmacy_branch, '') = '')
      AND (
        (i.custom_delivery_time >= %(start)s AND i.custom_delivery_time < %(end)s)
        OR (i.custom_departure_time >= %(start)s AND i.custom_departure_time < %(end)s)
        OR (i.custom_delivery_return_reviewed_at >= %(start)s AND i.custom_delivery_return_reviewed_at < %(end)s)
        OR (i.docstatus = 1 AND i.custom_delivery_status IN %(open_states)s)
        OR (i.custom_delivery_status = 'Delivered' AND i.custom_delivery_time IS NULL)
        OR (i.custom_delivery_status = 'Cancelled' AND i.custom_delivery_return_reviewed_at IS NULL)
      )
"""
ATTEMPT_CANDIDATES = """
    SELECT DISTINCT a.parent_delivery_invoice AS name
    FROM `tabDelivery Attempt` a
    JOIN `tabSales Invoice` i ON i.name = a.parent_delivery_invoice
    WHERE i.company = %(company)s AND i.custom_order_type = 'Home Delivery'
      AND i.docstatus IN (1, 2)
      AND (i.custom_pharmacy_branch = %(branch)s OR COALESCE(i.custom_pharmacy_branch, '') = '')
      AND (
        (a.departure_time >= %(start)s AND a.departure_time < %(end)s)
        OR (a.delivered_at >= %(start)s AND a.delivered_at < %(end)s)
        OR (a.returned_to_pharmacy_at >= %(start)s AND a.returned_to_pharmacy_at < %(end)s)
        OR (a.closed_at >= %(start)s AND a.closed_at < %(end)s)
        OR (a.attempt_status = 'Delivered' AND a.delivered_at IS NULL)
        OR (a.attempt_status IN ('Returned to Pharmacy', 'Failed', 'Cancelled')
            AND a.returned_to_pharmacy_at IS NULL AND a.closed_at IS NULL)
      )
"""
RETURN_CANDIDATES = """
    SELECT DISTINCT r.sales_invoice AS name
    FROM `tabDelivery Return Request` r
    JOIN `tabSales Invoice` i ON i.name = r.sales_invoice
    WHERE i.company = %(company)s AND r.company = %(company)s AND i.custom_order_type = 'Home Delivery'
      AND i.docstatus IN (1, 2)
      AND (i.custom_pharmacy_branch = %(branch)s OR COALESCE(i.custom_pharmacy_branch, '') = '')
      AND r.return_type = 'Full Order Cancellation' AND r.status = 'Full Return Completed'
      AND r.completed_at >= %(start)s AND r.completed_at < %(end)s
"""
INVOICES = """
    SELECT name, company, creation, docstatus, is_return, custom_order_type AS order_type,
           custom_add_on_delivery_invoice AS addon, custom_parent_delivery_invoice AS parent,
           custom_pharmacy_branch AS branch, set_warehouse AS warehouse, custom_delivery_shift AS shift,
           custom_original_delivery_shift AS original_shift, custom_pharmacy_shift AS sales_shift,
           custom_delivery_boy AS driver, custom_delivery_zone AS zone, custom_departure_time AS departed,
           custom_delivery_time AS delivered, custom_delivery_status AS status,
           custom_delivery_return_status AS return_status, custom_delivery_return_reviewed_at AS reviewed,
           custom_delivery_return_credit_note AS credit,
           custom_last_delivery_return_request AS last_request,
           custom_current_delivery_attempt AS current_attempt
    FROM `tabSales Invoice`
"""
ATTEMPTS = """
    SELECT name, parent_delivery_invoice AS root, company, delivery_boy AS driver, delivery_zone AS zone,
           attempt_number AS number, attempt_status AS status, attempt_outcome AS outcome,
           attempt_type AS kind, previous_attempt AS previous,
           delivery_issue AS reason, departure_time AS departed, delivered_at AS delivered,
           returned_to_pharmacy_at AS returned, return_started_at AS return_started, closed_at AS closed,
           add_on_invoice AS addon, delivery_trip AS trip, delivery_trip_stop_row AS stop
    """
ATTEMPT_FROM = "FROM `tabDelivery Attempt` WHERE parent_delivery_invoice IN %(names)s"
STOPS = """
    SELECT s.name, s.parent AS trip, s.custom_parent_delivery_invoice AS root, t.company,
           t.employee AS driver, t.custom_shift_reference AS shift, t.departure_time AS departed,
           s.custom_delivered_at AS delivered
    FROM `tabDelivery Stop` s JOIN `tabDelivery Trip` t ON t.name = s.parent
    WHERE s.parenttype = 'Delivery Trip' AND s.parentfield = 'delivery_stops' AND s.name IN %(names)s
"""
RETURNS = """
    SELECT name, sales_invoice AS root, company, return_type, status, reason, delivery_boy AS driver,
           delivery_shift AS shift, completed_at AS completed, credit_note AS credit
    FROM `tabDelivery Return Request` WHERE sales_invoice IN %(names)s
"""
TRANSFERS = """
    SELECT name, sales_invoice AS root, from_delivery_shift AS from_shift,
           to_delivery_shift AS to_shift, transferred_at AS at
    FROM `tabDelivery Shift Transfer` WHERE docstatus = 1 AND sales_invoice IN %(names)s
"""
ONLINE = """
    SELECT sales_invoice AS root, company, branch, warehouse, delivery_attempt AS attempt,
           delivery_boy AS driver, delivery_departure_at AS departed, delivery_delivered_at AS delivered
    FROM `tabOnline Order` WHERE fulfilment_method = 'Home Delivery' AND sales_invoice IN %(names)s
"""
SHIFTS = """
    SELECT name, company, branch, start_time AS started, end_time AS ended
    FROM `tabPharmacy Shift Closing` WHERE name IN %(names)s
"""
VERSIONS = """
    SELECT docname AS root, creation AS at, data
    FROM `tabVersion` WHERE ref_doctype = 'Sales Invoice' AND docname IN %(names)s
"""
SETTLEMENTS = """
    SELECT d.name, s.invoice_number AS root, d.delivery_boy AS driver,
           d.branch, d.shift_reference AS shift
    FROM `tabDelivery Settlement Item` s JOIN `tabDelivery Settlement` d ON d.name = s.parent
    WHERE s.parenttype = 'Delivery Settlement' AND s.parentfield = 'invoices'
      AND d.docstatus != 2 AND d.settlement_status != 'Cancelled' AND s.invoice_number IN %(names)s
"""


def _group(rows, by):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row[by]].append(row)
    return grouped


@dataclass
class Evidence:
    roots: list
    attempts: list
    addons: list
    stops: list
    returns: list
    transfers: list
    online: list
    shifts: list
    versions: list
    settlements: list
    employees: list


def _read_evidence(db, filters, scope):
    query_args = dict(company=scope.company, branch=scope.branch, start=filters.start,
                      end=filters.end, open_states=tuple(sorted(OPEN_STATES)))

    def related(query, keys):
        return [
            row for batch in _batches(keys)
            for row in db.sql(query, {"names": batch}, as_dict=True)
        ]

    candidates = {
        r["name"] for query in (ROOT_CANDIDATES, ATTEMPT_CANDIDATES, RETURN_CANDIDATES)
        for r in db.sql(query, query_args, as_dict=True)
    }
    roots = related(INVOICES + " WHERE name IN %(names)s", candidates)
    extra_parents = {r["parent"] for r in roots if r["parent"]} - candidates
    roots.extend(related(INVOICES + " WHERE name IN %(names)s", extra_parents))
    originals = [r["name"] for r in roots if _is_original(r, scope.company)]
    attempt_fields = ATTEMPTS
    if storage_ready(db):
        attempt_fields += ", delivery_event_context "
        if scope.entitlement:
            attempt_fields += """
                , entitlement_root_invoice, entitlement_status,
                CAST(entitlement_rate AS CHAR) AS entitlement_rate, entitlement_currency,
                entitlement_tariff_revision, entitlement_unresolved_reason
            """
    attempts = related(attempt_fields + ATTEMPT_FROM, candidates)
    returns = related(RETURNS, originals)
    transfers = related(TRANSFERS, originals)
    stops = related(STOPS, (r["stop"] for r in attempts))
    shifts = {r[key] for r in roots for key in ("original_shift", "shift", "sales_shift")}
    shifts.update(r["shift"] for r in [*stops, *returns])
    shifts.update(r[key] for r in transfers for key in ("from_shift", "to_shift"))
    employees = {r["driver"] for r in [*roots, *attempts, *returns]}
    return Evidence(
        roots, attempts,
        related(INVOICES + " WHERE custom_parent_delivery_invoice IN %(names)s", originals),
        stops, returns, transfers, related(ONLINE, originals), related(SHIFTS, shifts),
        related(VERSIONS, originals), related(SETTLEMENTS, originals) if scope.entitlement else [],
        related("SELECT name, company, employee_name FROM `tabEmployee` WHERE name IN %(names)s", employees),
    )


def _is_original(row, company):
    return (
        row.get("company") == company and row.get("docstatus") in (1, 2)
        and row.get("order_type") == "Home Delivery" and not row.get("is_return")
        and not row.get("addon") and not row.get("parent")
    )


def _version_changes(rows):
    departures, redispatches, cancellations = set(), set(), set()
    for row in rows:
        try:
            data = json.loads(row["data"])
        except (ValueError, TypeError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("changed"), list):
            continue
        changes = {
            change[0]: change[1:] for change in data["changed"]
            if isinstance(change, list) and len(change) == 3 and isinstance(change[0], str)
        }
        status = changes.get("custom_delivery_status", [None, None])
        before, after = changes.get("custom_departure_time", [None, None])
        at = _version_departure_time(after)
        saved = _timestamp(row["at"])
        if at and saved and timedelta(0) <= saved - at < timedelta(minutes=1):
            if status == ["Ready for Delivery", "Out for Delivery"]:
                departures.add(at)
            elif status == [None, None] and before:
                redispatches.add(at)
        if status[0] != "Cancelled" and status[1] == "Cancelled":
            at = _timestamp(row["at"])
            if at:
                cancellations.add(at)
    return departures, redispatches, cancellations


def _version_departure_time(value):
    at = _timestamp(value)
    if at or not isinstance(value, str):
        return at
    try:
        # Version stores formatted site-local timestamps at second precision.
        return datetime.strptime(value, "%d-%m-%Y %H:%M:%S")
    except ValueError:
        return None


def _shift_covers(shift, company, at):
    if not shift or not at or shift.get("company") != company or not shift.get("branch"):
        return False
    started, ended = _timestamp(shift.get("started")), _timestamp(shift.get("ended"))
    return started is not None and started <= at and (not ended or at <= ended)


def _shift_chain(root, transfers, at):
    """Recover the delivery shift from an exact, continuous transfer history."""
    original = root.get("original_shift")
    current = root.get("shift")
    if not transfers:
        # A current pointer alone is mutable and does not prove historical shift.
        return (original if original and original == current else None), bool(original and current and original != current)
    links = [(r.get("from_shift"), r.get("to_shift"), _timestamp(r.get("at"))) for r in transfers]
    if any(not all(link) for link in links):
        return None, True
    ordered = sorted(links, key=lambda link: link[2])
    sequence = [ordered[0][0], *(target for _, target, _ in ordered)]
    if (
        (original and sequence[0] != original) or (current and sequence[-1] != current)
        or any(source != sequence[i] for i, (source, _, _) in enumerate(ordered))
        or len({when for _, _, when in ordered}) != len(ordered)
    ):
        return None, True
    last_transfer = sum(when <= at for _, _, when in ordered) if at else 0
    return sequence[last_transfer], False


@dataclass(frozen=True)
class Entitlement:
    status: str
    amount: Decimal | None = None
    currency: str | None = None
    reason: str | None = None
    revision: str | None = None


@dataclass(frozen=True)
class Event:
    kind: str
    at: datetime
    root: str
    company: str
    branch: str
    driver: str | None
    zone: str | None
    shift: str | None
    attempt: str | None = None
    number: int | None = None
    trip: str | None = None
    stop: str | None = None
    source: str | None = None
    reason: str | None = None
    sealed_money: Entitlement | None = None


@dataclass(frozen=True)
class ExceptionFact:
    root: str
    code: str
    at: datetime | None
    branch: str | None
    driver: str | None = None
    zone: str | None = None
    shift: str | None = None
    attempt: str | None = None


@dataclass
class Projection:
    events: list
    terminal_attempts: list
    exceptions: list
    outstanding: set


def _stop_for(root, attempt, stops):
    stop = stops.get(attempt.get("stop"))
    if stop and (
        stop["trip"], stop["root"], stop["company"], stop["driver"]
    ) == (attempt.get("trip"), root["name"], root["company"], attempt.get("driver")):
        return stop
    return None


def _event_scope(root, at, shifts, transfers, *, stop=None, online=(), requested_shift=None):
    shift_name, conflict = _shift_chain(root, transfers, at)
    sources = {s for s in (shift_name, requested_shift, stop and stop["shift"]) if s}
    valid_shifts = {s for s in sources if _shift_covers(shifts.get(s), root["company"], at)}
    branches = {shifts[s]["branch"] for s in valid_shifts}
    branches.update(row["branch"] for row in online if row.get("branch"))
    if root.get("branch"):
        branches.add(root["branch"])
    if len(branches) > 1:
        return None, None, True
    conflict = conflict or len(valid_shifts) > 1 or bool((requested_shift or stop) and sources - valid_shifts)
    return next(iter(branches), None), next(iter(valid_shifts), None) if not conflict else None, conflict


def _success_indication(attempt):
    return bool(
        attempt.get("delivered") or attempt.get("status") == "Delivered"
        or attempt.get("outcome") == "Delivered"
    )


def _verified_departure(attempt, departed, stop, departures, redispatches, all_attempts):
    if not departed:
        return False
    captured = decode_context(attempt.get("delivery_event_context"))
    if captured:
        return captured["origin"] == "Dispatch"
    if stop and _timestamp(stop.get("departed")):
        return _timestamp(stop["departed"]) <= departed
    # A compatibility Attempt can receive a timestamp without the order
    # actually transitioning through dispatch. Match durable transition history.
    second = departed.replace(microsecond=0)
    if sum(
        (_timestamp(row.get("departed")) or datetime.min).replace(microsecond=0) == second
        for row in all_attempts.values()
    ) != 1:
        return False
    if departed in departures or second in departures:
        return True
    previous = all_attempts.get(attempt.get("previous"))
    return bool(
        previous and attempt.get("kind") == "Redelivery After Add-on"
        and previous.get("outcome") == "Returned for Add-on"
        and _timestamp(previous.get("returned")) and _timestamp(previous["returned"]) <= departed
        and (departed in redispatches or second in redispatches)
    )


def _attempt_facts(root, attempt, evidence, all_attempts):
    events, issues = [], []
    departed, delivered, returned, closed, returning = (
        _timestamp(attempt.get(key)) for key in ("departed", "delivered", "returned", "closed", "return_started")
    )
    captured = decode_context(attempt.get("delivery_event_context"))
    if captured and captured["origin"] == "Compatibility":
        captured = None  # Compatibility does not prove historical dispatch identity.
    driver, zone = (
        (captured["employee"], captured["zone"]) if captured
        else (attempt.get("driver") or None, attempt.get("zone") or None)
    )
    stop = _stop_for(root, attempt, evidence["stops"])
    anchor = delivered or returned or closed or departed

    def scope_at(at):
        if captured and captured["branch"]:
            consistent = (
                captured["company"] == root["company"]
                and root.get("branch") in (None, "", captured["branch"])
            )
            return (captured["branch"], captured["delivery_shift"], False) if consistent else (None, None, True)
        online = [
            row for row in evidence["online"]
            if row["company"] == root["company"] and row["attempt"] == attempt["name"]
            and row.get("driver") == driver and row.get("warehouse") == evidence["warehouse"]
            and at is not None and at in (_timestamp(row.get("departed")), _timestamp(row.get("delivered")))
        ]
        return _event_scope(root, at, evidence["shifts"], evidence["transfers"], stop=stop, online=online)

    def issue(code, at=anchor):
        branch, shift, _ = scope_at(at)
        issues.append(ExceptionFact(root["name"], code, at, branch, driver, zone, shift, attempt["name"]))

    def event(kind, at, reason=None):
        branch, shift, conflict = scope_at(at)
        if conflict:
            issue("conflicting_scope", at)
        if not branch:
            issue("missing_branch", at)
        if not shift:
            issue("missing_shift", at)
        if at and driver and branch and not conflict:
            fact = Event(
                kind, at, root["name"], root["company"], branch, driver, zone, shift,
                attempt["name"], attempt.get("number"), stop and stop["trip"], stop and stop["name"],
                reason=reason,
            )
            if kind == "success" and evidence.get("read_entitlement", True):
                money = _read_seal(attempt, fact)
                if money and money.reason == "invalid_sealed_evidence":
                    issue(money.reason, at)
                fact = replace(fact, sealed_money=money)
            events.append(fact)
            return fact
        return None

    if attempt.get("company") != root["company"]:
        return [], None, [ExceptionFact(root["name"], "invalid_root", anchor, root.get("branch"))]
    if not driver:
        issue("missing_driver")
    if not zone:
        issue("missing_zone")
    if not scope_at(anchor)[0]:
        issue("missing_branch")
    if attempt.get("trip") or attempt.get("stop"):
        if not stop:
            issue("invalid_trip_stop")
            return [], None, issues

    indicated = _success_indication(attempt)
    points = [at for at in (delivered, returned, returning, closed) if at is not None]
    if (
        any(at < departed for at in points if departed)
        or (closed and any(at > closed for at in (delivered, returned) if at))
        or (returned and returning and returned < returning)
    ):
        issue("invalid_chronology")
        return [], None, issues
    if indicated and (
        attempt.get("status") != "Delivered" or attempt.get("outcome") != "Delivered"
        or returned or (stop and _timestamp(stop.get("delivered")) not in (None, delivered))
        or (root.get("status") == "Delivered" and _timestamp(root.get("delivered")) not in (None, delivered))
    ):
        issue("conflicting_success")
        return [], None, issues

    has_departure = _verified_departure(
        attempt, departed, stop, evidence["departures"], evidence["redispatches"], all_attempts,
    )
    dispatch = event("dispatch", departed) if has_departure else None
    if not has_departure:
        issue("unverified_departure" if departed else "missing_timestamp", departed)

    terminal = None
    if indicated:
        if delivered:
            terminal = event("success", delivered)
        else:
            issue("missing_timestamp", None)
    else:
        outcome, issue_reason, status = attempt.get("outcome"), attempt.get("reason"), attempt.get("status")
        reason = outcome if outcome in RETURN_REASONS else issue_reason if issue_reason in RETURN_REASONS else None
        terminal_status = status in {"Failed", "Returned to Pharmacy", "Cancelled"}
        arrival = event("return", returned, reason) if returned and terminal_status else None
        # Legacy Pending becomes a known failure only after the documented,
        # closed physical return and an approved explicit failure cause.
        if (
            terminal_status and (
                (outcome in FAILURE_REASONS and (closed or returned))
                or (outcome == "Pending" and returned and closed and issue_reason in FAILURE_REASONS)
            )
        ):
            failure = event("failure", closed or returned, reason)
            terminal = min(filter(None, (arrival, failure)), key=lambda fact: fact.at, default=None)
        elif returned and outcome in RETURN_OUTCOMES:
            terminal = arrival
        elif returned or status in {"Returned to Pharmacy", "Failed", "Cancelled"} or closed:
            if not returned and not closed:
                issue("missing_timestamp", None)
            issue("unresolved_terminal_outcome")

    # The success KPI can include a verified delivery with an unverified dispatch.
    # Only a distinct, attributable and verified dispatch+terminal pair earns
    # a place in the terminal-attempt rate population.
    if not dispatch or not terminal or dispatch.driver != terminal.driver or dispatch.branch != terminal.branch:
        terminal = None
    return events, terminal, issues


def _cancellation(root, attempts, returns, versions, evidence):
    if root.get("status") != "Cancelled" or any(_success_indication(row) for row in attempts):
        return None, None
    matching = [
        row for row in returns if row.get("company") == root["company"]
        and row.get("return_type") == "Full Order Cancellation" and row.get("status") == "Full Return Completed"
        and row.get("credit") and row["credit"] == root.get("credit")
        and (not root.get("last_request") or row["name"] == root["last_request"])
    ]
    request = matching[0] if len(matching) == 1 else None
    at = _timestamp(request.get("completed")) if request else None
    # Legacy root workflow requires review plus exact timestamp corroboration
    # from the recorded transition and a linked credit.
    review = _timestamp(root.get("reviewed"))
    if not at and not matching and root.get("credit") and review:
        if any(timedelta(0) <= version - review < timedelta(minutes=1) for version in versions):
            at = review
    driver = request and request.get("driver")
    branch, shift, conflict = _event_scope(
        root, at, evidence["shifts"], evidence["transfers"], requested_shift=request and request.get("shift"),
    )
    if not at or not branch or conflict:
        code = "conflicting_scope" if conflict else "missing_timestamp" if not at else "missing_branch"
        return None, ExceptionFact(root["name"], code, at, branch, driver, shift=shift)
    # The current invoice zone is not historical cancellation-zone evidence.
    earlier = [
        row for row in attempts if driver and row.get("driver") == driver
        and _timestamp(row.get("returned")) and _timestamp(row["returned"]) <= at
    ]
    zone = earlier[0].get("zone") if len(earlier) == 1 else None
    return Event(
        "cancellation", at, root["name"], root["company"], branch, driver, zone, shift,
        source=request and request["name"],
        reason=request.get("reason") if request and request.get("reason") in RETURN_REASONS else None,
    ), None


def _visible(filters, scope, branch, driver, zone, shift):
    # Unknown branch/warehouse evidence has no authorized queue in Step 3.
    return (
        branch == scope.branch and scope.allows_employee(driver)
        and (not filters.driver or filters.driver == driver) and (not filters.zone or filters.zone == zone)
        and (not filters.shift or filters.shift == shift)
    )


def _project(data, filters, scope):
    attempts, returns, transfers, online, versions = (
        _group(rows, "root") for rows in (data.attempts, data.returns, data.transfers, data.online, data.versions)
    )
    children = _group(data.addons, "parent")
    stops, shifts = ({r["name"]: r for r in rows} for rows in (data.stops, data.shifts))
    result = Projection([], [], [], set())
    invoices = {r["name"]: r for r in data.roots}
    for root in data.roots:
        key = root["name"]
        # An existing explicit warehouse conflict cannot be resolved by the
        # user's selected current branch or by a missing historical witness.
        if root.get("warehouse") not in (None, "", scope.warehouse):
            continue
        if not _is_original(root, scope.company):
            if not root.get("is_return") and root.get("company") == scope.company:
                parent = invoices.get(root.get("parent"))
                if root.get("addon") or root.get("parent"):
                    if (
                        not parent or not _is_original(parent, scope.company)
                        or not _valid_child(parent, root, scope.warehouse)
                    ):
                        result.exceptions.append(ExceptionFact(
                            key, "invalid_addon", _timestamp(root.get("delivered")), root.get("branch"),
                        ))
                if attempts[key]:
                    result.exceptions.append(ExceptionFact(key, "invalid_root", None, root.get("branch")))
            continue
        candidates = {row["name"]: row for row in attempts[key]}
        successes = [row for row in candidates.values() if _success_indication(row)]
        if len(successes) > 1:
            for row in successes:
                result.exceptions.append(ExceptionFact(
                    key, "conflicting_success", _timestamp(row.get("delivered")), root.get("branch"),
                    row.get("driver"), row.get("zone"), attempt=row["name"],
                ))
            continue
        departures, redispatches, cancellations = _version_changes(versions[key])
        evidence = dict(
            stops=stops, shifts=shifts, transfers=transfers[key], online=online[key],
            warehouse=scope.warehouse, departures=departures, redispatches=redispatches,
            read_entitlement=not scope.operational_only,
        )
        if root.get("status") == "Delivered" and not successes:
            result.exceptions.append(ExceptionFact(key, "missing_attempt", _timestamp(root.get("delivered")),
                                                   root.get("branch")))
            if not _timestamp(root.get("delivered")):
                result.exceptions.append(ExceptionFact(key, "missing_timestamp", None, root.get("branch")))
        root_events, root_terminal, root_issues = [], [], []
        successful = successes[0] if successes else None
        successful_at = successful and _timestamp(successful.get("delivered"))
        for row in candidates.values():
            started = _timestamp(row.get("departed"))
            if successful_at and row is not successful and started and started >= successful_at:
                root_issues.append(ExceptionFact(
                    key, "unresolved_post_success_attempt", started, root.get("branch"),
                    row.get("driver"), row.get("zone"), attempt=row["name"],
                ))
                continue
            events, terminal, issues = _attempt_facts(root, row, evidence, candidates)
            root_events.extend(events)
            root_issues.extend(issues)
            if terminal:
                root_terminal.append(terminal)
        result.exceptions.extend(root_issues)
        if any(item.code == "conflicting_success" for item in root_issues):
            continue
        for child in children[key]:
            if not child.get("is_return") and not _valid_child(root, child, scope.warehouse):
                result.exceptions.append(ExceptionFact(key, "invalid_addon", _timestamp(child.get("delivered")),
                                                       root.get("branch")))
        cancellation, issue = _cancellation(root, list(candidates.values()), returns[key], cancellations, evidence)
        if cancellation:
            root_events.append(cancellation)
            if not cancellation.shift:
                result.exceptions.append(ExceptionFact(key, "missing_shift", cancellation.at, cancellation.branch,
                                                       cancellation.driver, cancellation.zone))
        if issue:
            result.exceptions.append(issue)
        result.events.extend(root_events)
        result.terminal_attempts.extend(root_terminal)
        if (
            root["docstatus"] == 1 and root.get("status") in OPEN_STATES and not successes
            and root.get("return_status") not in REVIEW_STATES
            and _visible(filters, scope, root.get("branch"), root.get("driver"), root.get("zone"),
                         root.get("shift") or root.get("sales_shift"))
        ):
            result.outstanding.add((scope.company, key))
    return result


def _valid_child(root, child, warehouse):
    # Blank legacy child branch is supported only through the exact root and
    # completion evidence; an explicit conflicting branch is never inherited.
    return (
        child.get("addon") and child.get("parent") == root["name"] and not child.get("is_return")
        and child.get("company") == root["company"] and child.get("order_type") == "Home Delivery"
        and child.get("branch") in (None, "", root.get("branch"))
        and child.get("warehouse") in (None, "", warehouse)
    )


def _read_seal(attempt, event):
    status, claim = attempt.get("entitlement_status"), attempt.get("entitlement_root_invoice")
    if not status and not claim:
        return None
    invalid = Entitlement("unresolved", reason="invalid_sealed_evidence")
    if claim != event.root:
        return invalid
    currency, revision = attempt.get("entitlement_currency"), attempt.get("entitlement_tariff_revision")
    reason = attempt.get("entitlement_unresolved_reason")
    try:
        amount = _tariff_amount(attempt.get("entitlement_rate"))
    except ValueError:
        return invalid
    if status == "Unresolved" and reason in REASONS and not amount:
        if (not currency or currency == CURRENCY) and (not revision or _revision(revision)):
            return Entitlement("unresolved", reason=reason, revision=revision or None)
        return invalid
    context = decode_context(attempt.get("delivery_event_context"))
    departed = _timestamp(attempt.get("departed"))
    if (
        status != "Confirmed" or reason or currency != CURRENCY or not _revision(revision)
        or not departed or departed >= event.at or _timestamp(attempt.get("closed")) != event.at
        or not context or context["origin"] != "Dispatch" or not event.zone or not event.shift
        or (context["company"], context["employee"], context["zone"], context["branch"], context["delivery_shift"])
        != (event.company, event.driver, event.zone, event.branch, event.shift)
    ):
        return invalid
    return Entitlement("confirmed", amount, currency, revision=revision)


def _entitlement(event):
    if event.kind == "success":
        return event.sealed_money or Entitlement("unresolved", reason="missing_historical_tariff")
    return Entitlement("not_applicable")


def _monetary_detail(event):
    evidence = _entitlement(event)
    values = asdict(evidence)
    values["amount"] = format(evidence.amount, ".2f") if evidence.amount is not None else None
    return values


def _money(values):
    known = defaultdict(lambda: Decimal("0.00"))
    known_count, unresolved = 0, 0
    for evidence in values:
        if evidence.status == "confirmed":
            known[evidence.currency] += evidence.amount
            known_count += 1
        elif evidence.status == "unresolved":
            unresolved += 1
    return {
        "state": "partial" if known_count and unresolved else "confirmed" if known_count
        else "unavailable" if unresolved else "not_applicable",
        "known_subtotals": {currency: format(total, ".2f") for currency, total in sorted(known.items())},
        "known_coverage_count": known_count,
        "unresolved_count": unresolved,
    }


def _rate(terminal):
    denominator = {event.attempt: event.kind for event in terminal}
    numerator = sum(kind == "success" for kind in denominator.values())
    return {
        "numerator": numerator,
        "denominator": len(denominator),
        "percent": format(Decimal(numerator) * 100 / len(denominator), ".2f") if denominator else None,
        "outcome_filter_applies": False,
    }


def _counts(events):
    return {
        "unique_orders_with_activity": len({(e.company, e.root) for e in events}),
        "unique_dispatched_operations": len({(e.company, e.root) for e in events if e.kind == "dispatch"}),
        "dispatch_attempts": sum(e.kind == "dispatch" for e in events),
        "successful_deliveries": sum(e.kind == "success" for e in events),
        "physical_returns": sum(e.kind == "return" for e in events),
        "failed_deliveries": sum(e.kind == "failure" for e in events),
        "cancellations": sum(e.kind == "cancellation" for e in events),
    }


def _employee_labels(data, company):
    return {row["name"]: row["employee_name"] for row in data.employees if row["company"] == company}


def _driver_and_zone(events, terminal, scope, labels, readable):
    by_driver, terminal_by_driver, by_zone = defaultdict(list), defaultdict(list), defaultdict(list)
    for event in events:
        by_driver[event.driver].append(event)
        if event.kind == "success":
            money = _entitlement(event) if scope.entitlement else None
            band = (money.currency, money.amount, money.revision) if money else (None, None, None)
            zone = event.zone if readable("Delivery Zone", event.zone) else None
            by_zone[event.driver, zone, *band].append(event)
    for event in terminal:
        terminal_by_driver[event.driver].append(event)

    drivers = []
    for driver in sorted(by_driver.keys() | terminal_by_driver.keys(), key=lambda value: value or ""):
        driver_events = by_driver[driver]
        row = {
            "driver": driver, "driver_name": labels.get(driver),
            **_counts(driver_events), "success_rate": _rate(terminal_by_driver[driver]),
        }
        if scope.entitlement:
            row["entitlement"] = _money(map(_entitlement, driver_events))
        drivers.append(row)
    zones = []
    for (driver, zone, currency, rate, revision), successes in sorted(
        by_zone.items(), key=lambda item: tuple(str(value or "") for value in item[0]),
    ):
        row = {"driver": driver, "driver_name": labels.get(driver), "zone": zone, "successful_deliveries": len(successes)}
        if scope.entitlement:
            row.update(currency=currency, rate=format(rate, ".2f") if rate is not None else None,
                       revision=revision, entitlement=_money(map(_entitlement, successes)))
        zones.append(row)
    return drivers, zones


def _document(doctype, name, readable):
    return {"doctype": doctype, "name": name} if name and readable(doctype, name) else None


def _detail(event, root, attempts, children, settlements, readable, scope):
    source = _document("Sales Invoice", event.root, readable)
    if not source:
        return None
    attempt_doc = _document("Delivery Attempt", event.attempt, readable)
    attempt = attempts.get(event.attempt, {})
    trip = _document("Delivery Trip", event.trip, readable)
    addons = []
    for child in children:
        if not _valid_child(root, child, scope.warehouse):
            continue
        if child.get("docstatus") not in (1, 2):
            continue
        created = _timestamp(child.get("creation"))
        if (child["name"] == attempt.get("addon") and created and created <= event.at) or (
            event.kind == "success" and _timestamp(child.get("delivered")) == event.at
        ):
            ref = _document("Sales Invoice", child["name"], readable)
            if ref:
                addons.append(ref)
    row = {
        "event": event.kind, "at": event.at, "original_invoice": source, "addons": sorted(addons, key=lambda r: r["name"]),
        "driver": event.driver,
        "zone": event.zone if readable("Delivery Zone", event.zone) else None,
        "shift": event.shift if readable("Pharmacy Shift Closing", event.shift) else None,
        "reason": event.reason,
        "attempt": attempt_doc, "attempt_number": event.number if attempt_doc else None,
        "departure_at": _timestamp(attempt.get("departed")) if attempt_doc else None,
        "delivery_at": _timestamp(attempt.get("delivered")) if attempt_doc else None,
        "return_at": _timestamp(attempt.get("returned")) if attempt_doc else None,
        "trip": trip, "stop": event.stop if trip else None,
        "return_request": _document("Delivery Return Request", event.source, readable),
    }
    if scope.entitlement:
        row["entitlement"] = _monetary_detail(event)
        refs = {
            s["name"] for s in settlements
            if event.driver and event.shift and (s.get("driver"), s.get("branch"), s.get("shift"))
            == (event.driver, scope.branch, event.shift)
        }
        row["settlements"] = [
            ref for name in sorted(refs) if (ref := _document("Delivery Settlement", name, readable))
        ]
    return row


def _exceptions(projection, events, filters, scope, readable):
    if not scope.exceptions:
        return []
    issues = {
        item for item in projection.exceptions
        if (item.at is None or filters.contains(item.at))
        and _visible(filters, scope, item.branch, item.driver, item.zone, item.shift)
    }
    if scope.entitlement:
        issues.update(
            ExceptionFact(e.root, _entitlement(e).reason, e.at, e.branch, e.driver, e.zone, e.shift, e.attempt)
            for e in events if e.kind == "success" and _entitlement(e).status == "unresolved"
        )
    return [
        {
            "code": item.code, "at": item.at,
            "original_invoice": _document("Sales Invoice", item.root, readable),
            "attempt": _document("Delivery Attempt", item.attempt, readable)
            if readable("Sales Invoice", item.root) else None,
        }
        for item in sorted(issues, key=lambda i: (i.at or datetime.max, i.code, i.root, i.attempt or ""))
    ]


def _visible_event(event, filters, scope):
    return filters.contains(event.at) and _visible(
        filters, scope, event.branch, event.driver, event.zone, event.shift,
    )


def _calculate(data, filters, scope, readable, now):
    projection = _project(data, filters, scope)
    selected = sorted(
        (e for e in projection.events if _visible_event(e, filters, scope)
         and (not filters.outcome or filters.outcome == e.kind)),
        key=lambda e: (e.at, e.kind, e.attempt or "", e.root),
    )
    terminal = [e for e in projection.terminal_attempts if _visible_event(e, filters, scope)]
    labels = _employee_labels(data, scope.company)
    drivers, zones = _driver_and_zone(selected, terminal, scope, labels, readable)
    invoices, attempts = ({row["name"]: row for row in rows} for rows in (data.roots, data.attempts))
    children, settlements = _group(data.addons, "parent"), _group(data.settlements, "root")
    details = [
        item for event in selected
        if (item := _detail(event, invoices[event.root], attempts, children[event.root],
                            settlements[event.root], readable, scope)) is not None
    ]
    exceptions = _exceptions(projection, selected, filters, scope, readable)
    counts = _counts(selected)
    if scope.entitlement:
        counts["entitlement"] = _money(map(_entitlement, selected))
    # No public token is issued here. Bind the digest to this viewer, filters,
    # scope, applied permissions and the projected content before page slicing.
    capabilities = {"exceptions": scope.exceptions, "export": scope.export}
    if not scope.operational_only:
        capabilities.update(entitlement=scope.entitlement, print=scope.print_summary)
    content = {
        "filters": {**asdict(filters), "warehouse": scope.warehouse, "time_zone": TIMEZONE.key},
        "capabilities": capabilities,
        "kpis": counts,
        "success_rate": _rate(terminal),
        "driver_summary": drivers, "zone_summary": zones,
        "details": details, "exceptions": exceptions,
        "outstanding": {
            "count": len(projection.outstanding),
            "scope": {**{key: getattr(scope, key) for key in ("company", "branch", "warehouse")},
                      **{key: getattr(filters, key) for key in ("driver", "zone", "shift")}},
            "historical_filters_apply": False,
        },
    }
    context = (
        scope.user, scope.profile, None if scope.employees is None else sorted(scope.employees),
        sorted(projection.outstanding), sorted(e.attempt for e in terminal), content,
    )
    content["fingerprint"] = sha256(json.dumps(context, default=str, sort_keys=True).encode()).hexdigest()
    content["outstanding"]["as_of"] = now.isoformat()
    return content


def _page(result, offset, size, fingerprint, section):
    if type(offset) is not int or offset < 0 or type(size) is not int or not 1 <= size <= 100:
        raise ValueError("Choose a valid page offset and a page size of 1 to 100.")
    if section not in {"details", "exceptions"}:
        raise ValueError("Invalid delivery page section.")
    if (offset or fingerprint is not None) and fingerprint != result["fingerprint"]:
        raise ValueError("Delivery results changed. Refresh before continuing.")
    for key in ("details", "exceptions"):
        rows = result[key]
        start = offset if section == key else 0
        page_rows = rows[start:start + size]
        result[key] = {
            "rows": page_rows, "total": len(rows),
            "next_offset": start + len(page_rows) if start + len(page_rows) < len(rows) else None,
        }
    return result


def summary_snapshot(values, *, operational_only=False, require_export=False):
    """Build an authorized projection in the caller's read transaction."""
    import frappe
    import frappe.permissions

    from pharma_erp.pharma_erp.branch_operational_integration import resolve_role_context

    now = datetime.now(TIMEZONE)
    filters = normalize_filters(values, now.date())
    scope = authorize(frappe, filters, resolve_role_context, operational_only=operational_only)
    if require_export and not scope.export:
        from pharma_erp.pharma_erp.driver_delivery_summary_access import SummaryAccessError

        raise SummaryAccessError("Excel export is unavailable for this account.")

    # This memo is request-local. Each named source still gets its native
    # document-level read check, including ACL hooks and User Permissions.
    @lru_cache(maxsize=None)
    def readable(doctype, name):
        return can_read(frappe, scope.user, doctype, name)

    evidence = _read_evidence(frappe.db, filters, scope)
    return _calculate(evidence, filters, scope, readable, now)


def get_summary(values, *, offset=0, size=50, fingerprint=None, section="details", operational_only=False):
    result = summary_snapshot(values, operational_only=operational_only)
    return _page(result, offset, size, fingerprint, section)

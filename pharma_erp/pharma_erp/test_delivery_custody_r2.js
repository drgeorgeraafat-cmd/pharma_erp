"use strict";

// Isolated UI logic tests. No browser connection or application requests.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const translate = value => value;
const escape = value => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;");

function loadUI() {
    const messages = [];
    const context = vm.createContext({
        window: {},
        frappe: {
            pages: { "my-deliveries": {} },
            utils: { escape_html: escape },
            throw: message => { throw new Error(message); },
            msgprint: message => messages.push(message),
        },
        __: translate,
        flt: value => Number(value || 0),
        format_currency: (value, currency = "EGP") => `${currency} ${Number(value).toFixed(2)}`,
        PharmacyPOS: { state: { customer: { name: "Fixture" }, settings: {} } },
    });
    const board = fs.readFileSync(path.join(__dirname, "page/my_deliveries/my_deliveries.js"), "utf8");
    const returns = fs.readFileSync(path.join(__dirname, "../public/js/pharmacy_pos/returns.js"), "utf8");
    const Board = vm.runInContext(`${board}\nMyDeliveriesPage`, context);
    vm.runInContext(returns, context);
    return { context, Board, returns: context.window.ReturnsManager, messages };
}

function returnDialog({ apply, full = false, refundAmount = 0, credit = false }) {
    const details = {
        name: "ORIGINAL",
        apply_to_original_invoice: apply,
        include_delivery_fee: full,
        delivery_return_request: full ? "" : "REQ",
        items: [
            { source_item: "ITEM", source_invoice: "ORIGINAL", rate: 50, returnable_qty: 1, pack_size: 1 },
            ...(full ? [{ source_item: "FEE", source_invoice: "ORIGINAL", rate: 12, returnable_qty: 1,
                pack_size: 1, is_delivery_fee: true }] : []),
        ],
    };
    const rows = details.items.map(item => ({
        dataset: { sourceItem: item.source_item },
        querySelector: field => ({ value: field === ".return-boxes" && !item.is_delivery_fee ? 1 : 0 }),
    }));
    const refund = { querySelector: selector => ({ value: selector === ".refund-mode" ? "Cash" : refundAmount }) };
    const settlement = {
        querySelector: selector => selector === ".keep-return-credit" ? { checked: credit } : null,
        querySelectorAll: () => [refund],
    };
    const estimate = {};
    const root = {
        querySelector: () => ({ querySelector: () => settlement }),
        querySelectorAll: selector => selector === ".return-item-row" ? rows : [estimate],
    };
    return {
        estimate,
        dialog: { __returnInvoice: details, __returnMode: "against_invoice", get_field: () => ({ $wrapper: [root] }) },
    };
}

test("cancelled open custody is grouped separately and the card is inert", () => {
    const { Board } = loadUI();
    const board = Object.create(Board.prototype);
    board.escape = escape;
    const order = { name: "<INV>", custom_delivery_status: "Cancelled", delivery_trip_active: true };
    assert.equal(board.get_group(order), "cancelled");
    assert.match(board.order_card(order), /&lt;INV>/);
    assert.doesNotMatch(board.order_card(order), /button|href|collection|md-return|md-start/);
    assert.match(board.board_section("cancelled", "تم إلغاء الأوردر — العهدة مفتوحة"), /تم إلغاء الأوردر — العهدة مفتوحة/);
    assert.match(board.board_section("cancelled", ""), /\bhidden\b/);
    assert.equal(board.get_group({ custom_delivery_status: "Delivered" }), "delivered");
});

test("cancelled section is hidden when final approval removes its rows", () => {
    const { Board } = loadUI();
    const board = Object.create(Board.prototype);
    const states = [];
    const column = { closest: () => ({ prop: (property, value) => states.push([property, value]) }), html() {} };
    board.$main = { find: selector => selector.startsWith(".md-orders") ? column : { text() {} } };
    board.escape = escape;
    board.render_column("cancelled", [{ name: "ORIGINAL", custom_delivery_status: "Cancelled" }]);
    board.render_column("cancelled", []);
    assert.deepEqual(states, [["hidden", false], ["hidden", true]]);
});

test("the linked partial COD dialog uses a receivables application and no refund controls", () => {
    const { returns } = loadUI();
    const { dialog, estimate } = returnDialog({ apply: true, refundAmount: 62, credit: true });
    assert.match(returns.settlementHtml(true), /Apply to original invoice/);
    assert.doesNotMatch(returns.settlementHtml(true), /Refund Methods|Customer Credit|keep-return-credit/);
    returns.updateReturnTotal(dialog);
    assert.equal(estimate.textContent, "EGP 50.00");
    const payload = returns.collect(dialog);
    assert.equal(payload.apply_to_original_invoice, 1);
    assert.equal(payload.keep_as_credit, 0);
    assert.equal(payload.payments.length, 0);
    assert.equal(payload.delivery_return_request, "REQ");
});

test("full linked COD estimated application includes the automatically reversed fee once", () => {
    const { returns } = loadUI();
    const { dialog, estimate } = returnDialog({ apply: true, full: true });
    returns.updateReturnTotal(dialog);
    assert.equal(estimate.textContent, "EGP 62.00");
    assert.equal(returns.collect(dialog).items.length, 1);
});

test("paid returns still accept the ordinary Cash and Customer Credit payloads", () => {
    const { returns } = loadUI();
    assert.match(returns.settlementHtml(), /Refund Methods/);
    assert.match(returns.settlementHtml(), /Keep refund as Customer Credit/);
    const cash = returns.collect(returnDialog({ apply: false, refundAmount: 50 }).dialog);
    assert.equal(cash.apply_to_original_invoice, undefined);
    assert.equal(cash.payments[0].mode_of_payment, "Cash");
    assert.equal(cash.payments[0].amount, 50);
    const credit = returns.collect(returnDialog({ apply: false, credit: true }).dialog);
    assert.equal(credit.keep_as_credit, 1);
    assert.equal(credit.payments.length, 0);
    assert.throws(() => returns.collect(returnDialog({ apply: false }).dialog), /Add a refund method/);
});

test("mixed or unresolved linked returns require Finance review and cannot submit a refund", () => {
    const { returns } = loadUI();
    const { dialog } = returnDialog({ apply: false, refundAmount: 50 });
    dialog.__returnInvoice.delivery_return_review_required = true;
    const section = returns.settlementHtml(false, true);
    assert.match(section, /Finance review required/);
    assert.doesNotMatch(section, /Refund Methods|Customer Credit|Apply to original invoice/);
    assert.throws(() => returns.collect(dialog), /Finance must review/);
});

test("submitted application confirmation uses the returned ledger amount and residuals", async () => {
    const { context, returns, messages } = loadUI();
    context.frappe.call = async request => {
        assert.equal(request.type, "GET");
        assert.equal(request.args.credit_note, "NOTE");
        return { message: { confirmed: true, original_invoice: "ORIGINAL", currency: "EGP",
            amount_applied: 50, original_outstanding: 60, credit_note_outstanding: 0 } };
    };
    await returns.showApplicationResult({ name: "NOTE", docstatus: 1, delivery_return_complete: true, grand_total: -110 });
    assert.equal(messages[0].title, "Applied to original invoice");
    assert.match(messages[0].message, /Amount applied: EGP 50.00/);
    assert.match(messages[0].message, /Original invoice outstanding: EGP 60.00/);
    assert.doesNotMatch(messages[0].message, /110.00/);
});

test("missing ledger confirmation and draft notes give separate non-success messages", async () => {
    const { context, returns, messages } = loadUI();
    context.frappe.call = async () => { throw new Error("Unavailable"); };
    await returns.showApplicationResult({ name: "NOTE", docstatus: 1, delivery_return_complete: true });
    assert.equal(messages[0].indicator, "orange");
    assert.doesNotMatch(messages[0].message, /Payment Ledger confirms/);
    await returns.showApplicationResult({ name: "NOTE", docstatus: 0 });
    assert.equal(messages[1].title, "Credit Note Draft");
});

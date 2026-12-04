const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function element(tag) {
    const classes = new Set();
    return {
        tag, children: [], attributes: {}, handlers: {},
        append(...nodes) { this.children.push(...nodes); },
        prepend(node) { this.children.unshift(node); },
        setAttribute(key, value) { this.attributes[key] = value; },
        addEventListener(name, callback) { this.handlers[name] = callback; },
        querySelector() { return null; },
        createTHead() { return this.addTableElement("thead"); },
        createTBody() { return this.addTableElement("tbody"); },
        insertRow() { return this.addTableElement("tr"); },
        insertCell() { return this.addTableElement("td"); },
        addTableElement(name) {
            const node = element(name);
            this.append(node);
            return node;
        },
        classList: {
            contains(name) { return classes.has(name); },
            toggle(name, force = !classes.has(name)) {
                if (force) classes.add(name);
                else classes.delete(name);
                return force;
            },
        },
    };
}

const name = "Warehouse Sellable Availability";
const wrapper = element("div");
const filters = { branch: "Main Branch", item_code: "000001", catalog_page: 2 };
const controls = {
    catalog_page: {
        get_value: () => filters.catalog_page,
        set_value: (value) => { filters.catalog_page = value; },
    },
    item_code: { $input: { cache: { old: true } } },
};
let refreshes = 0;
const queryReport = {
    report_name: name, $report: [wrapper],
    raw_data: { columns: [
        { fieldname: "item_code", label: "Item", fieldtype: "Data" },
        { fieldname: "physical_qty", label: "Physical Stock", fieldtype: "Float" },
    ] },
    data: [{ item_code: "000001", physical_qty: 65.5 }],
    get_filter: (field) => controls[field],
    get_filter_value: (field) => filters[field],
    refresh: () => { refreshes += 1; },
};
const frappe = { query_reports: {}, query_report: queryReport, boot: { sysdefaults: {} } };
const file = path.join(__dirname, "warehouse_sellable_availability.js");
vm.runInNewContext(fs.readFileSync(file, "utf8"), {
    document: { createElement: element }, frappe,
    __: (text) => text, format_number: String,
});

const settings = frappe.query_reports[name];
const item = settings.filters.find((filter) => filter.fieldname === "item_code");
const status = settings.filters.find((filter) => filter.fieldname === "stock_status");
assert.equal(item.reqd, undefined);
assert.equal(item.only_select, 1);
assert.match(item.get_query().query, /warehouse_sellable_availability\.search_items$/);
assert.equal(item.get_query().filters.branch, "Main Branch");
assert.equal(Array.from(status.options, (option) => option.value).join(","), [
    "all", "out_of_stock", "no_sellable_stock", "no_available_to_promise",
].join(","));

for (const branchView of [false, true]) {
    filters.item_code = branchView ? "" : "000001";
    settings.after_datatable_render();
    const panel = wrapper.children[0];
    const button = panel.children.find((child) => child.tag === "button");
    assert.equal(panel.classList.contains("show-table"), branchView);
    assert.equal(button.attributes["aria-pressed"], String(branchView));
    assert.equal(panel.children.filter((child) => child.tag === "article").length, 1);
    assert.equal(panel.children.filter((child) => child.tag === "table").length, 1);
    button.handlers.click();
    assert.equal(panel.classList.contains("show-table"), !branchView);
    assert.equal(button.attributes["aria-pressed"], String(!branchView));
}

status.on_change(queryReport);
assert.equal(filters.catalog_page, 1);
assert.equal(refreshes, 0);
status.on_change(queryReport);
assert.equal(refreshes, 1);
settings.filters.find((filter) => filter.fieldname === "branch").on_change(queryReport);
assert.equal(Object.keys(controls.item_code.$input.cache).length, 0);
assert.equal(refreshes, 2);
console.log("PASS: report filters, shared item lookup binding, paging reset, and both view toggles");

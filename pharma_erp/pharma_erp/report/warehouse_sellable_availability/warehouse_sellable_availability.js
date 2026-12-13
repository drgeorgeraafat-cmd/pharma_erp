(() => {
    const name = "Warehouse Sellable Availability";
    const query = "pharma_erp.pharma_erp.report.warehouse_sellable_availability.warehouse_sellable_availability.search_items";
    const panelClass = "pharma-warehouse-availability";
    const operator = frappe.user.has_role("Pharmacy Stock Operator");
    const primary = ["physical_qty", "committed_qty", "available_to_promise"];
    const context = operator ? ["item_code", "item_name", "warehouse", "stock_uom"] : ["item_code", "warehouse", "stock_uom"];

    const css = `
        .pharma-warehouse-availability ~ * { display: none !important; }
        .pharma-warehouse-availability {
            container-type: inline-size; width: 100%; max-width: 100%; min-width: 0; color: var(--text-color);
        }
        .pharma-warehouse-availability .stock-table {
            display: none; width: 100%; table-layout: fixed; border-collapse: collapse;
        }
        .pharma-warehouse-availability.show-table .stock-table { display: table; }
        .pharma-warehouse-availability .stock-table :is(th, td) {
            padding: .5rem; border: 1px solid var(--border-color); text-align: start;
            white-space: normal; overflow-wrap: anywhere; vertical-align: top;
        }
        .pharma-warehouse-availability .stock-table th { background: var(--subtle-fg); }
        .pharma-warehouse-availability .stock-table td { font-variant-numeric: tabular-nums; }
        .pharma-warehouse-availability .stock-cell-label { display: none; }
        @container (max-width: 60rem) {
            .pharma-warehouse-availability.show-table .stock-table,
            .pharma-warehouse-availability .stock-table :is(tbody, tr) { display: block; }
            .pharma-warehouse-availability .stock-table thead {
                position: absolute; width: 1px; height: 1px; clip-path: inset(50%); overflow: hidden;
            }
            .pharma-warehouse-availability .stock-table td {
                display: grid; grid-template-columns: minmax(0, 3fr) minmax(0, 2fr);
                gap: .5rem; border-width: 0 0 1px;
            }
            .pharma-warehouse-availability .stock-cell-label { display: inline; font-weight: 600; }
        }
        .pharma-warehouse-availability.show-table article { display: none; }
        .pharma-warehouse-availability article { padding: clamp(8px, 2vw, 20px); }
        .pharma-warehouse-availability dl {
            display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 9rem), 1fr));
            gap: 12px; margin: 0; padding: 12px 0;
        }
        .pharma-warehouse-availability .stock-primary {
            grid-template-columns: repeat(3, minmax(0, 1fr));
        }
        .pharma-warehouse-availability dl > div { min-width: 0; overflow-wrap: anywhere; }
        .pharma-warehouse-availability dt { font-size: .85rem; color: var(--text-muted); font-weight: 500; }
        .pharma-warehouse-availability dd { margin: 4px 0 0; font-variant-numeric: tabular-nums; }
        .pharma-warehouse-availability .stock-primary > div {
            padding: clamp(6px, 1vw, 14px); border-radius: 8px; background: var(--subtle-fg);
        }
        .pharma-warehouse-availability .stock-primary dd { font-weight: 650; font-size: 1.25rem; }
        .pharma-warehouse-availability .stock-detail { border-top: 1px solid var(--border-color); }
    `;

    function displayValue(col, row) {
        const raw = row[col.fieldname];
        if (raw == null) return "—";
        if (col.fieldtype === "Float") {
            return format_number(raw, null, col.precision ?? frappe.boot.sysdefaults.float_precision ?? 3);
        }
        return String(raw);
    }

    function buildTable(columns, rows) {
        const table = document.createElement("table");
        table.className = "stock-table";
        table.setAttribute("aria-label", __(name));
        const header = table.createTHead().insertRow();
        for (const col of columns) {
            const th = document.createElement("th");
            th.scope = "col";
            th.textContent = col.label;
            header.append(th);
        }
        const body = table.createTBody();
        for (const row of rows) {
            const tr = body.insertRow();
            for (const col of columns) {
                const td = tr.insertCell();
                const label = document.createElement("span");
                label.className = "stock-cell-label";
                label.setAttribute("aria-hidden", "true");
                label.textContent = col.label;
                const value = document.createElement("span");
                value.textContent = displayValue(col, row);
                td.append(label, value);
            }
        }
        return table;
    }

    function fieldGroup(columns, row, className) {
        const group = document.createElement("dl");
        group.className = className;
        for (const col of columns) {
            const cell = document.createElement("div");
            const label = document.createElement("dt");
            label.textContent = col.label;
            const value = document.createElement("dd");
            value.textContent = displayValue(col, row);
            cell.append(label, value);
            group.append(cell);
        }
        return group;
    }

    function render() {
        const report = frappe.query_report;
        if (report.report_name !== name) return;
        const wrapper = report.$report[0];
        wrapper.querySelector("." + panelClass)?.remove();
        const panel = document.createElement("section");
        panel.className = panelClass;
        panel.setAttribute("aria-label", __(name));
        const branchView = !report.get_filter_value("item_code");
        panel.classList.toggle("show-table", branchView);
        const sheet = document.createElement("style");
        sheet.textContent = css;
        panel.append(sheet);
        const columns = report.raw_data.columns.filter(col => !col.hidden);
        const byKey = new Map(columns.map(col => [col.fieldname, col]));
        const select = keys => keys.map(key => byKey.get(key)).filter(Boolean);
        const details = columns.filter(col => !primary.includes(col.fieldname) && !context.includes(col.fieldname));
        for (const row of report.data) {
            const article = document.createElement("article");
            article.append(fieldGroup(select(context), row, "stock-context"),
                fieldGroup(select(primary), row, "stock-primary"), fieldGroup(details, row, "stock-detail"));
            panel.append(article);
        }
        const toggle = document.createElement("button");
        toggle.type = "button";
        toggle.className = "btn btn-default btn-xs";
        toggle.textContent = branchView ? __("Compact view") : __("Table view");
        toggle.addEventListener("click", () => {
            const table = panel.classList.toggle("show-table");
            toggle.textContent = table ? __("Compact view") : __("Table view");
            toggle.setAttribute("aria-pressed", String(table));
        });
        toggle.setAttribute("aria-pressed", String(branchView));
        panel.append(toggle);
        if (operator) {
            [["csv", __("Download CSV")], ["xlsx", __("Download XLSX")]].forEach(([format, label]) => {
                const download = document.createElement("button");
                download.type = "button";
                download.className = "btn btn-default btn-xs";
                download.textContent = label;
                download.addEventListener("click", () => {
                    const params = new URLSearchParams({
                        view: "wsa", format, filters: JSON.stringify(report.get_filter_values()),
                    });
                    window.location.assign("/api/method/pharma_erp.pharma_erp.stock_operator_reports.export?" + params);
                });
                panel.append(download);
            });
        }
        panel.append(buildTable(columns, report.data));
        wrapper.prepend(panel);
    }

    function firstCatalogPage(report) {
        if (report._no_refresh) return;
        const page = report.get_filter("catalog_page");
        if (!report.get_filter_value("item_code") && Number(page.get_value()) > 1) {
            return page.set_value(1);
        }
        return report.refresh(true);
    }

    frappe.query_reports[name] = {
        filters: [
            {fieldname: "branch", label: __("Branch"), fieldtype: operator ? "Select" : "Link",
                options: operator ? "Main Branch" : "Branch", default: operator ? "Main Branch" : undefined, reqd: 1,
                on_change(report) {
                    const input = report.get_filter("item_code", false)?.$input;
                    if (input) input.cache = {};
                    return firstCatalogPage(report);
                }},
            {fieldname: "item_code", label: __("Item"), fieldtype: "Link", options: "Item",
                only_select: 1,
                // The scoped lookup and report validate the selected Item server-side.
                ignore_link_validation: operator,
                get_query() {
                    return {query, filters: {branch: frappe.query_report.get_filter_value("branch")}};
                }},
            {
                fieldname: "stock_status", label: __("Stock Status"), fieldtype: "Select",
                options: [
                    {value: "all", label: __("All Items")},
                    {value: "out_of_stock", label: __("Out of Stock")},
                    {value: "no_sellable_stock", label: __("No Sellable Stock")},
                    {value: "no_available_to_promise", label: __("No Available to Promise")},
                ],
                default: "all",
                depends_on: "eval:!doc.item_code",
                on_change: firstCatalogPage,
            },
            {
                fieldname: "catalog_page", label: __("Catalog Page"), fieldtype: "Int", min: 1,
                default: 1,
                depends_on: "eval:!doc.item_code",
            },
        ],
        onload(report) {
            // Query reports share a single Desk wrapper across route changes.
            if (!report._warehouseAvailabilityRouteCleanup) {
                report._warehouseAvailabilityRouteCleanup = () => {
                    const route = frappe.get_route();
                    if (route[0] === "query-report" && route[1] !== name) {
                        report.$report[0].querySelector("." + panelClass)?.remove();
                    }
                };
                frappe.router.on("change", report._warehouseAvailabilityRouteCleanup);
            }
        },
        after_datatable_render: render,
    };
})();

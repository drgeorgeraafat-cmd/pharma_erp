(() => {
    const endpoint = "/api/method/pharma_erp.pharma_erp.page.driver_delivery_summary.driver_delivery_summary.";
    const metrics = {
        unique_orders_with_activity: "Original orders with verified activity",
        unique_dispatched_operations: "Original orders dispatched",
        dispatch_attempts: "Actual dispatch attempts",
        successful_deliveries: "Verified successful deliveries",
        physical_returns: "Verified Attempt returns to pharmacy",
        failed_deliveries: "Failed deliveries",
        cancellations: "Cancellations",
    };
    const labels = {
        company: "Company", branch: "Branch", from_date: "From date", to_date: "To date",
        driver: "Driver", zone: "Delivery Zone", shift: "Delivery Shift",
    };
    const events = {
        dispatch: "Dispatch", success: "Successful delivery", return: "Returned to pharmacy",
        failure: "Failed delivery", cancellation: "Cancellation",
    };
    const nativeLinks = new Set(["Sales Invoice", "Delivery Attempt", "Delivery Trip",
        "Delivery Zone", "Pharmacy Shift Closing", "Delivery Return Request"]);
    const display = (value) => value === null || value === undefined || value === "" ? "—" : String(value);
    const node = (tag, value) => $("<" + tag + ">").text(display(value));

    async function request(method, params = {}, download = false) {
        const query = new URLSearchParams(params);
        const response = await fetch(endpoint + method + "?" + query, {
            credentials: "same-origin",
            cache: "no-store",
        });
        if (!response.ok) {
            const error = await response.json().catch(() => ({}));
            throw new Error(error.error || __("The delivery report request failed."));
        }
        return download ? response.blob() : response.json();
    }

    function documentLink(ref) {
        if (!ref || !ref.name || !nativeLinks.has(ref.doctype)) return "—";
        return $("<a>", {href: "#"}).text(ref.name).on("click", (event) => {
            event.preventDefault();
            frappe.set_route("Form", ref.doctype, ref.name);
        });
    }

    function appendTable(parent, headings, rows) {
        const container = $("<div>", {class: "table-responsive"}).appendTo(parent);
        const table = $("<table>", {class: "table table-bordered table-sm"}).appendTo(container);
        const header = $("<tr>").appendTo($("<thead>").appendTo(table));
        headings.forEach((heading) => node("th", heading).attr("scope", "col").appendTo(header));
        const body = $("<tbody>").appendTo(table);
        for (const values of rows) {
            const row = $("<tr>").appendTo(body);
            values.forEach((value) => {
                const cell = $("<td>").appendTo(row);
                if (value && value.jquery) cell.append(value);
                else cell.text(display(value));
            });
        }
        if (!rows.length) {
            $("<td>", {colspan: headings.length}).text(__("No matching rows.")).appendTo($("<tr>").appendTo(body));
        }
    }

    frappe.pages["driver-delivery-summary"].on_page_load = async (wrapper) => {
        const page = frappe.ui.make_app_page({parent: wrapper, title: __("Driver Delivery Summary"), single_column: true});
        const bar = $("<div>", {class: "d-flex flex-wrap my-3"}).appendTo(page.main);
        $("<p>", {class: "text-muted"}).text(__(
            "Dates use Africa/Cairo. Events can overlap. Dispatch does not confirm customer arrival. Counts do not calculate driver earnings."
        )).appendTo(page.main);
        const status = $("<div>", {role: "status", "aria-live": "polite"}).appendTo(page.main);
        const summary = $("<div>").appendTo(page.main);
        const results = $("<div>").appendTo(page.main);
        const pager = $("<div>", {class: "d-flex flex-wrap align-items-center my-3"}).appendTo(page.main);
        const controls = {};
        const lists = {};
        const optionSequence = {};
        let scopes = [];
        let sequence = 0;
        let offset = 0;
        let fingerprint = "";
        let section = "details";

        for (const [name, label] of Object.entries(labels)) {
            const id = "driver-summary-" + name;
            const box = $("<div>", {class: "form-group mr-3 mb-2"}).css("min-width", "10rem").appendTo(bar);
            $("<label>", {for: id}).text(__(label)).appendTo(box);
            controls[name] = name === "company" || name === "branch"
                ? $("<select>", {id, class: "form-control"}).appendTo(box)
                : $("<input>", {id, class: "form-control", type: name.endsWith("_date") ? "date" : "text"}).appendTo(box);
            if (["driver", "zone", "shift"].includes(name)) {
                lists[name] = $("<datalist>", {id: id + "-options"}).appendTo(box);
                controls[name].attr({list: id + "-options", autocomplete: "off", maxlength: 140});
            }
        }

        const download = $("<button>", {type: "button", class: "btn btn-default btn-sm my-2"})
            .text(__("Export Excel")).insertAfter(status).on("click", () => exportRows());
        const refresh = page.set_primary_action(__("Refresh"), () => refreshReport());
        const previous = $("<button>", {type: "button", class: "btn btn-default btn-sm mr-2"})
            .text(__("Previous")).appendTo(pager);
        const next = $("<button>", {type: "button", class: "btn btn-default btn-sm mr-2"})
            .text(__("Next")).appendTo(pager);
        const pageLabel = $("<span>", {class: "mr-3"}).appendTo(pager);
        const toggle = $("<button>", {type: "button", class: "btn btn-default btn-sm"}).appendTo(pager);
        download.hide();
        pager.hide();

        function filters() {
            return Object.fromEntries(Object.entries(controls)
                .map(([key, field]) => [key, String(field.val() || "").trim()]).filter(([, value]) => value));
        }

        function setChoices(control, values) {
            control.empty();
            values.forEach((value) => $("<option>", {value}).text(value).appendTo(control));
        }

        function resetBranches() {
            const company = controls.company.val();
            setChoices(controls.branch, scopes.filter((scope) => scope.company === company).map((scope) => scope.branch));
            clearOptionValues();
        }

        function clearOptionValues() {
            for (const name of Object.keys(lists)) {
                controls[name].val("");
                lists[name].empty();
                optionSequence[name] = (optionSequence[name] || 0) + 1;
            }
        }

        async function loadOptions(name) {
            const {company, branch, [name]: text = ""} = filters();
            if (!company || !branch) return;
            const id = optionSequence[name] = (optionSequence[name] || 0) + 1;
            lists[name].empty();
            try {
                const values = await request("get_options", {field: name, company, branch, text});
                if (id !== optionSequence[name]) return;
                values.forEach((item) => $("<option>", {value: item.value}).text(item.label).appendTo(lists[name]));
            } catch (error) {
                if (id === optionSequence[name]) status.text(error.message);
            }
        }

        function invalidate() {
            sequence++;
            fingerprint = "";
            offset = 0;
            section = "details";
            summary.empty();
            results.empty();
            pager.hide();
            download.hide();
            refresh.prop("disabled", false);
            status.text(__("Refresh to apply the filters."));
        }

        async function refreshReport(start = 0, selectedSection = "details", continuation = "") {
            const input = filters();
            if (!input.company || !input.branch) return;
            const id = ++sequence;
            status.text(__("Loading delivery report…"));
            refresh.prop("disabled", true);
            download.hide();
            pager.hide();
            try {
                const params = {filters: JSON.stringify(input), offset: start, section: selectedSection};
                if (continuation) params.fingerprint = continuation;
                const result = await request("screen", params);
                if (id !== sequence) return;
                for (const name of ["from_date", "to_date"]) controls[name].val(result.filters[name]);
                fingerprint = result.fingerprint;
                offset = start;
                section = selectedSection;
                render(result);
                status.text("");
            } catch (error) {
                if (id !== sequence) return;
                summary.empty();
                results.empty();
                fingerprint = "";
                status.text(error.message);
            } finally {
                if (id === sequence) refresh.prop("disabled", false);
            }
        }

        function render(result) {
            summary.empty();
            results.empty();
            const metricsRow = $("<div>", {class: "d-flex flex-wrap"}).appendTo(summary);
            for (const [key, label] of Object.entries(metrics)) {
                const card = $("<div>", {class: "border rounded p-3 mr-2 mb-2"}).appendTo(metricsRow);
                node("div", __(label)).appendTo(card);
                node("strong", result.kpis[key]).appendTo(card);
            }
            const rate = result.success_rate;
            node("p", __("Current pending workload") + ": " + display(result.outstanding.count)
                + " · " + __("As of") + " " + display(result.outstanding.as_of)
                + " · " + __("Independent of the historical date range")).appendTo(summary);
            node("p", __("Dispatch-based success rate") + ": " + (
                rate.percent === null ? "—" : rate.percent + "% (" + rate.numerator + "/" + rate.denominator + ")"
            )).appendTo(summary);
            node("h4", __("Driver summary")).appendTo(summary);
            appendTable(summary, [__("Driver"), ...Object.values(metrics).map((label) => __(label))],
                result.driver_summary.map((row) => [
                    row.driver_name || row.driver, ...Object.keys(metrics).map((key) => row[key]),
                ]));

            const current = result[section];
            if (section === "details") {
                node("h4", __("Authorized event details")).appendTo(results);
                node("p", __("Historical evidence and source access can limit the details shown. Only verified Attempt returns to the pharmacy are counted.")).appendTo(results);
                appendTable(results, ["Event", "Time (Cairo)", "Original invoice", "Add-ons", "Driver",
                    "Zone", "Shift", "Attempt", "Trip", "Stop", "Return request", "Outcome reason"].map((label) => __(label)),
                current.rows.map((row) => [
                    __(events[row.event] || row.event), row.at, documentLink(row.original_invoice),
                    row.addons.length ? $("<span>").append(row.addons.map((ref) =>
                        $("<span>", {class: "d-block"}).append(documentLink(ref)))) : "—",
                    row.driver, documentLink({doctype: "Delivery Zone", name: row.zone}),
                    documentLink({doctype: "Pharmacy Shift Closing", name: row.shift}),
                    documentLink(row.attempt), documentLink(row.trip),
                    row.stop, documentLink(row.return_request), row.reason,
                ]));
            } else {
                node("h4", __("Evidence exceptions")).appendTo(results);
                appendTable(results, ["Issue", "Time (Cairo)", "Original invoice", "Attempt"].map((label) => __(label)),
                    current.rows.map((row) => [
                        __(row.code.replace(/_/g, " ")), row.at, documentLink(row.original_invoice), documentLink(row.attempt),
                    ]));
            }
            pageLabel.text(current.total ? (offset + 1) + "–" + (offset + current.rows.length) + " / " + current.total : "0");
            previous.prop("disabled", !offset).off("click").on("click", () =>
                refreshReport(Math.max(0, offset - 50), section, fingerprint));
            next.prop("disabled", current.next_offset === null).off("click").on("click", () =>
                refreshReport(current.next_offset, section, fingerprint));
            toggle.toggle(Boolean(result.capabilities.exceptions)).text(section === "details"
                ? __("Evidence exceptions") + " (" + result.exceptions.total + ")" : __("Event details"))
                .off("click").on("click", () =>
                    refreshReport(0, section === "details" ? "exceptions" : "details", fingerprint));
            pager.show();
            download.toggle(Boolean(result.capabilities.export));
        }

        async function exportRows() {
            if (!fingerprint || download.prop("disabled")) return;
            const id = sequence;
            download.prop("disabled", true);
            try {
                const blob = await request("export_xlsx", {filters: JSON.stringify(filters()), fingerprint}, true);
                if (id !== sequence) return;
                const href = URL.createObjectURL(blob);
                const link = $("<a>", {href, download: "driver-delivery-summary.xlsx"}).appendTo(document.body);
                link[0].click();
                link.remove();
                setTimeout(() => URL.revokeObjectURL(href), 1000);
            } catch (error) {
                if (id === sequence) status.text(error.message);
            } finally {
                download.prop("disabled", false);
            }
        }

        controls.company.on("change", () => { resetBranches(); invalidate(); });
        controls.branch.on("change", () => { clearOptionValues(); invalidate(); });
        for (const name of ["from_date", "to_date"]) controls[name].on("change", invalidate);
        for (const name of Object.keys(lists)) {
            let timer;
            controls[name].on("focus input", (event) => {
                if (event.type === "input") invalidate();
                optionSequence[name] = (optionSequence[name] || 0) + 1;
                clearTimeout(timer);
                timer = setTimeout(() => loadOptions(name), 180);
            });
        }

        try {
            scopes = await request("get_scopes");
            setChoices(controls.company, [...new Set(scopes.map((scope) => scope.company))]);
            resetBranches();
            if (scopes.length) await refreshReport();
            else status.text(__("No authorized company and branch scope is available."));
        } catch (error) {
            status.text(error.message);
        }
    };
})();

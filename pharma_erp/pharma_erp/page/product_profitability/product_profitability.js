frappe.pages["product-profitability"].on_page_load = (wrapper) => {
    const page = frappe.ui.make_app_page({ parent: wrapper, title: "تقرير الأرباح", single_column: true });
    $(wrapper).addClass("t4-profit-page").find(".page-body").addClass("full-width");
    const main = $(page.main).get(0);
    const method = "/api/method/pharma_erp.pharma_erp.page.product_profitability.product_profitability.";
    const number = new Intl.NumberFormat("en-GB", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const quantityNumber = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 6 });
    const statusLabels = {
        complete: "مطابق",
        incomplete: "النتائج غير مكتملة",
        empty: "لا توجد نتائج في النطاق المحدد",
    };
    const today = frappe.datetime.get_today();
    const controls = {};
    const lookups = {};
    const sortable = new Set(["sales", "gross_profit", "margin"]);
    let sorting;
    let activeRequest;
    let lastFilters;

    function tag(name, text, className) {
        const node = document.createElement(name);
        if (text != null) node.textContent = text;
        if (className) node.className = className;
        return node;
    }

    function display(value, kind) {
        if (value == null) return "—";
        if (kind === "text") return value;
        if (kind === "quantity") return quantityNumber.format(Number(value));
        return number.format(Number(value)) + (kind === "percent" ? "%" : " EGP");
    }

    function url(name, filters) {
        return method + name + "?" + new URLSearchParams({ filters: JSON.stringify(filters) });
    }

    const root = tag("section", null, "t4-profit");
    root.dir = "rtl";
    root.lang = "ar";
    const form = tag("form", null, "t4-profit-filters");
    root.append(form);
    main.append(root);

    function field(name, label, type = "text", value = "", placeholder = "") {
        const container = tag("div", null, "t4-profit-field");
        const caption = tag("label", label);
        const input = tag("input", null, "form-control");
        input.id = "t4-profit-" + name;
        caption.htmlFor = input.id;
        input.type = type;
        input.value = value;
        input.placeholder = placeholder;
        input.maxLength = 140;
        input.dir = "auto";
        container.append(caption, input);
        form.append(container);
        controls[name] = input;
        return input;
    }

    function dateScope() {
        return Object.fromEntries(["company", "branch", "from_date", "to_date"].map(key => [key, controls[key].value]));
    }

    async function filterOptions(name, text) {
        const query = new URLSearchParams({
            field: name === "search" ? "item" : name,
            text,
            company: controls.company.value,
            branch: controls.branch.value,
        });
        const response = await fetch(method + "suggest_filters?" + query, { cache: "no-store" });
        if (!response.ok) throw new Error("Filter options unavailable");
        return response.json();
    }

    function lookup(name, label, placeholder) {
        const input = field(name, label, "search", "", placeholder);
        const container = input.parentElement;
        const menu = tag("div", null, "t4-profit-options");
        menu.id = "t4-profit-options-" + name;
        menu.hidden = true;
        menu.setAttribute("role", "listbox");
        container.append(menu);
        input.autocomplete = "off";
        input.setAttribute("role", "combobox");
        input.setAttribute("aria-controls", menu.id);
        input.setAttribute("aria-expanded", "false");
        input.setAttribute("aria-autocomplete", "list");
        let selected = null;
        let choices = [];
        let active = -1;
        let pending;
        let version = 0;

        function close() {
            version++;
            clearTimeout(pending);
            menu.hidden = true;
            input.setAttribute("aria-expanded", "false");
            input.removeAttribute("aria-activedescendant");
            choices = [];
            active = -1;
        }

        function select(item) {
            selected = item;
            input.value = name === "search" && item.name !== item.value ? `${item.name} · ${item.value}` : item.value;
            close();
            invalidateResults();
        }

        function highlight() {
            [...menu.children].forEach((choice, index) => choice.setAttribute("aria-selected", index === active));
            if (active >= 0) {
                const item = menu.children[active];
                input.setAttribute("aria-activedescendant", item.id);
                item.scrollIntoView({ block: "nearest" });
            }
        }

        function notice(text) {
            menu.replaceChildren(tag("p", text));
            menu.hidden = false;
            input.setAttribute("aria-expanded", "true");
        }

        async function suggest() {
            const request = ++version;
            const term = selected ? (name === "search" ? selected.value : "") : input.value.trim();
            if (name === "search" && !term) return;
            try {
                const list = await filterOptions(name, term);
                if (request !== version || document.activeElement !== input) return;
                choices = list;
                active = -1;
                input.removeAttribute("aria-activedescendant");
                if (!choices.length) {
                    notice(term ? "لا توجد نتائج مطابقة." : "لا توجد خيارات متاحة لهذا النطاق أو لصلاحياتك.");
                    return;
                }
                const nodes = choices.map((row, index) => {
                    const option = tag("button", null, "t4-profit-option");
                    option.type = "button";
                    option.id = menu.id + "-" + index;
                    option.setAttribute("role", "option");
                    option.setAttribute("aria-selected", "false");
                    option.tabIndex = -1;
                    option.append(tag("strong", row.name));
                    if (name === "search") option.append(tag("small", [row.name_ar, row.value].filter(Boolean).join(" · ")));
                    option.addEventListener("mousedown", event => event.preventDefault());
                    option.addEventListener("click", () => select(row));
                    return option;
                });
                menu.replaceChildren(...nodes);
                menu.hidden = false;
                input.setAttribute("aria-expanded", "true");
            } catch (_) {
                if (request === version && document.activeElement === input) notice("تعذر تحميل الخيارات لهذا النطاق.");
            }
        }

        input.addEventListener("focus", suggest);
        input.addEventListener("input", () => {
            selected = null;
            close();
            pending = setTimeout(suggest, 180);
        });
        input.addEventListener("blur", close);
        input.addEventListener("keydown", event => {
            if (event.key === "Escape") close();
            if (event.key === "Enter" && active >= 0) {
                event.preventDefault();
                select(choices[active]);
            }
            if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                event.preventDefault();
                if (menu.hidden) { suggest(); return; }
                if (!choices.length) return;
                if (active < 0) active = event.key === "ArrowDown" ? 0 : choices.length - 1;
                else active = (active + (event.key === "ArrowDown" ? 1 : -1) + choices.length) % choices.length;
                highlight();
            }
        });
        lookups[name] = {
            selected: () => selected?.value,
            reset: () => { selected = null; input.value = ""; close(); },
        };
    }

    field("company", "الشركة", "text", "Cure").readOnly = true;
    field("branch", "الفرع", "text", "Main Branch").readOnly = true;
    field("from_date", "من تاريخ", "date", today.slice(0, 7) + "-01").required = true;
    field("to_date", "إلى تاريخ", "date", today).required = true;
    lookup("warehouse", "المخزن", "ابحث واختر مخزناً");
    lookup("item_group", "مجموعة الأصناف", "ابحث واختر مجموعة");
    lookup("search", "البحث عن صنف", "الاسم أو الكود أو الباركود");

    const actions = tag("div", null, "t4-profit-actions");
    const refresh = tag("button", "تحديث", "btn btn-primary");
    refresh.type = "submit";
    const print = tag("button", "طباعة", "btn btn-default");
    const excel = tag("button", "تصدير XLSX", "btn btn-default");
    const reset = tag("button", "مسح الفلاتر", "btn btn-default");
    print.type = excel.type = reset.type = "button";
    print.disabled = excel.disabled = true;
    actions.append(refresh, reset, print, excel);
    form.append(actions);
    const status = tag("p", "اختر الفترة واضغط تحديث.", "t4-profit-status");
    status.setAttribute("role", "status");
    const results = tag("div", null, "t4-profit-results");
    root.append(status, results);

    function clear() {
        activeRequest?.abort();
        lastFilters = null;
        print.disabled = excel.disabled = true;
        results.replaceChildren();
    }

    function invalidateResults() {
        clear();
        status.textContent = "تغيّرت الفلاتر. اضغط تحديث.";
    }

    function cards(report) {
        const labels = Object.fromEntries(report.metrics.map(([key, label, kind]) => [key, { label, kind }]));
        const board = tag("div", null, "t4-profit-cards");
        for (const key of ["gross_profit", "fee_income", "combined"]) {
            const card = tag("div", null, "t4-profit-card t4-profit-" + key);
            if (key === "gross_profit" && Number(report.summary[key]) < 0) card.classList.add("t4-profit-loss");
            card.append(tag("span", labels[key].label), tag("bdi", display(report.summary[key], labels[key].kind)));
            board.append(card);
        }
        const indicators = tag("dl", null, "t4-profit-indicators");
        for (const [key, label, kind] of report.metrics) {
            if (["gross_profit", "fee_income", "combined"].includes(key)) continue;
            const item = tag("div");
            const amount = tag("dd");
            amount.append(tag("bdi", display(report.summary[key], kind)));
            item.append(tag("dt", label), amount);
            indicators.append(item);
        }
        results.append(board, indicators);
    }

    function details(report) {
        results.append(tag("h2", "تفاصيل المنتجات"));
        if (!report.details.length) {
            results.append(tag("p", "لا توجد تفاصيل منتجات في النطاق المحدد."));
            return;
        }
        const overflow = tag("div", null, "t4-profit-table-wrap");
        overflow.tabIndex = 0;
        overflow.setAttribute("aria-label", "تفاصيل المنتجات");
        const table = tag("table", null, "t4-profit-table");
        const header = table.createTHead().insertRow();
        const sortHeaders = new Map();
        for (const [key, label] of report.columns) {
            const th = tag("th", sortable.has(key) ? null : label);
            th.scope = "col";
            if (sortable.has(key)) {
                const button = tag("button", label, "t4-profit-sort");
                button.type = "button";
                button.addEventListener("click", () => {
                    sorting = { key, direction: sorting?.key === key ? -sorting.direction : -1 };
                    renderRows();
                });
                th.append(button);
                sortHeaders.set(key, { th, button, label });
            }
            header.append(th);
        }
        const body = table.createTBody();
        function renderRows() {
            const ordered = [...report.details];
            if (sorting) ordered.sort((a, b) => {
                const x = a[sorting.key], y = b[sorting.key];
                if (x == null && y == null) return 0;
                if (x == null) return 1;
                if (y == null) return -1;
                return (Number(x) - Number(y)) * sorting.direction;
            });
            for (const [key, { th, button, label }] of sortHeaders) {
                const active = sorting?.key === key;
                th.setAttribute("aria-sort", active ? (sorting.direction > 0 ? "ascending" : "descending") : "none");
                button.textContent = label + (active ? (sorting.direction > 0 ? " ↑" : " ↓") : " ↕");
            }
            body.replaceChildren();
            for (const row of ordered) {
                const line = body.insertRow();
                if (Number(row.gross_profit) < 0) line.classList.add("t4-profit-loss");
                for (const [key, , kind] of report.columns) {
                    const cell = line.insertCell();
                    if (kind !== "text") cell.classList.add("t4-profit-number");
                    if (["gross_profit", "margin"].includes(key) && Number(row[key]) < 0) cell.classList.add("t4-profit-negative");
                    cell.append(tag("bdi", display(row[key], kind)));
                }
            }
        }
        renderRows();
        overflow.append(table);
        results.append(overflow);
    }

    form.addEventListener("input", invalidateResults);
    reset.addEventListener("click", () => {
        controls.from_date.value = today.slice(0, 7) + "-01";
        controls.to_date.value = today;
        Object.values(lookups).forEach(control => control.reset());
        sorting = null;
        form.requestSubmit();
    });

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        clear();
        const filters = dateScope();
        for (const name of ["warehouse", "item_group"]) {
            const value = lookups[name].selected();
            if (value) filters[name] = value;
            else if (controls[name].value.trim()) {
                status.textContent = "اختر المخزن أو مجموعة الأصناف من قائمة الخيارات المتاحة.";
                controls[name].focus();
                return;
            }
        }
        const selectedItem = lookups.search.selected();
        if (selectedItem) filters.item = selectedItem;
        else if (controls.search.value.trim()) filters.search = controls.search.value.trim();
        const request = new AbortController();
        activeRequest = request;
        status.textContent = "جارٍ تجهيز التقرير…";
        try {
            const response = await fetch(url("screen", filters), { cache: "no-store", signal: request.signal });
            if (!response.ok) throw new Error("تعذر فتح التقرير. تحقق من الصلاحيات والفلاتر ونطاق التاريخ.");
            const report = await response.json();
            if (request.signal.aborted) return;
            cards(report);
            for (const note of report.notes) results.append(tag("p", note, "t4-profit-note"));
            details(report);
            const unavailable = report.outputs.print && report.outputs.export ? "" : " · بعض خيارات الإخراج تتطلب صلاحية إضافية";
            status.textContent = statusLabels[report.status] + " · " + report.currency + unavailable;
            lastFilters = report.filters;
            print.disabled = !report.outputs.print;
            excel.disabled = !report.outputs.export;
        } catch (error) {
            if (!request.signal.aborted) {
                clear();
                status.textContent = "تعذر فتح التقرير. تحقق من الصلاحيات والفلاتر ونطاق التاريخ.";
            }
        }
    });

    print.addEventListener("click", () => {
        if (lastFilters) window.open(url("print_view", lastFilters), "_blank", "noopener,noreferrer");
    });

    excel.addEventListener("click", async () => {
        if (!lastFilters) return;
        const filters = lastFilters;
        excel.disabled = true;
        try {
            const response = await fetch(url("export_xlsx", filters), { cache: "no-store" });
            if (!response.ok || !response.headers.get("Content-Type")?.includes("spreadsheetml.sheet")) {
                throw new Error("Export unavailable");
            }
            const file = await response.blob();
            if (lastFilters !== filters) return;
            const href = URL.createObjectURL(file);
            const link = tag("a");
            link.href = href;
            link.download = "product-profitability-egp.xlsx";
            link.click();
            setTimeout(() => URL.revokeObjectURL(href), 3000);
        } catch (error) {
            if (lastFilters === filters) status.textContent = "تعذر التصدير. تحقق من صلاحية التصدير ونطاق البيانات.";
        } finally {
            if (lastFilters === filters) excel.disabled = false;
        }
    });
};

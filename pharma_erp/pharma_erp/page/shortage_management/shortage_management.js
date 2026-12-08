(() => {
    {% include "pharma_erp/public/js/shortage_core_filter_layout.js" %}
    {% include "pharma_erp/public/js/shortage_core_quantity_filters.js" %}
    {% include "pharma_erp/public/js/shortage_manual_quantity.js" %}
    const api = "pharma_erp.pharma_erp.page.shortage_management.shortage_management.";
    const labels = {
        company: "Company", branch: "Branch", warehouse: "Warehouse", item_group: "Item Group",
        search: "Item Search", physical: "Physical Stock", sellable: "Sellable Stock",
        atp: "Available to Promise (ATP)", reorder: "Manual Reorder", unmet: "Unmet Requests",
        incoming: "Confirmed Incoming", record: "Shortage Record",
    };
    const states = {
        physical: [["positive","In stock"],["zero","Out of stock"]],
        sellable: [["positive","Sellable"],["zero","No sellable stock"],["blocked","Has blocked stock"]],
        atp: [["positive","Available"],["zero","No ATP"]],
        reorder: [["configured","Configured"],["unconfigured","Unconfigured"],["low","At or below point"],["above","Above point"]],
        unmet: [["yes","Has unmet requests"],["no","No unmet requests"]],
        incoming: [["yes","Has incoming supply"],["no","No incoming supply"]],
        record: [["active","Active"],["open","Open"],["reviewed","Reviewed"],["closed","Closed"],["none","No record"]],
    };
    const select = (name, values, extra={}) => ({
        fieldname:name, label:__(labels[name] || name), fieldtype:"Select",
        options:[{value:"", label:__("All")}, ...values.map(([value,label]) => ({value,label:__(label)}))], ...extra,
    });
    const field = (name, type, extra={}) => ({
        fieldname:name, label:__(labels[name] || name), fieldtype:type, ...extra,
    });
    const num = (value) => value == null ? "—" : format_number(value,null,6).replace(/(\.\d*?)0+$/,"$1").replace(/\.$/,"");
    const request = (method, args={}, type="GET") => frappe.call({method:api+method,args,type}).then((r) => r.message);
    const text = (tag, value) => $("<"+tag+">").text(value ?? "");
    const link = (doctype, name) => $("<a>",{href:"#"}).text(name).on("click",(e) => {
        e.preventDefault();
        frappe.set_route("Form",doctype,name);
    });
    const has = (...roles) => frappe.session.user==="Administrator" || roles.some((role) => frappe.user.has_role(role));

    frappe.pages["shortage-management"].on_page_load = async (wrapper) => {
        const page=frappe.ui.make_app_page({parent:wrapper,title:__("Shortage Management"),single_column:true});
        const tableHost=$("<div class='table-responsive'>").appendTo(page.main);
        const status=$("<div class='text-muted my-2' role='status'>").prependTo(page.main);
        const pager=$("<div class='d-flex align-items-center my-2'>").appendTo(page.main);
        const controls={};
        const quantityFields=quantityFilterFields();
        let cursor=0, trail=[], sequence=0, settingScope=false, clearingFilters=false, isSynthetic=false;
        let searchTimeout;
        const picked=new Set();
        const filters=() => Object.fromEntries(Object.entries(controls).map(([key,ctl])=>[key,ctl.get_value()]));
        const scope=() => JSON.stringify(filters());
        const reset=() => {
            clearTimeout(searchTimeout);
            if (settingScope || clearingFilters) return;
            cursor=0; trail=[]; picked.clear();
            return load();
        };
        function add(df) {
            const control=page.add_field(df);
            labelFilter(control, "shortage-management-filter");
            controls[df.fieldname]=control;
        }
        function scheduleSearch() {
            if (settingScope || clearingFilters) return;
            clearTimeout(searchTimeout);
            searchTimeout=setTimeout(reset, 300);
        }
        async function clearFilters() {
            if (settingScope || clearingFilters) return;
            clearingFilters=true;
            clearTimeout(searchTimeout);
            sequence++;
            next.prop("disabled", true);
            back.prop("disabled", true);
            picked.clear();
            try {
                for (const name of ["item_group", "search", ...Object.keys(states)]) {
                    await controls[name].set_value("");
                }
                for (const field of quantityFields) {
                    await controls[field.fieldname].set_value(field.default || "");
                }
            } finally {
                clearingFilters=false;
            }
            return reset();
        }
        async function scopeChanged(setBranch) {
            if (settingScope) return;
            settingScope=true;
            try {
                const company=controls.company.get_value();
                if (setBranch) await controls.branch.set_value("");
                let branch=controls.branch.get_value();
                let info=await request("get_options",{company,branch});
                if (company && !branch && info.branches?.length===1) {
                    branch=info.branches[0];
                    await controls.branch.set_value(branch);
                    info=await request("get_options",{company,branch});
                }
                await controls.warehouse.set_value(info.warehouse || "");
                isSynthetic=info.synthetic;
            } finally {
                settingScope=false;
            }
            return reset();
        }
        add(field("company","Link",{options:"Company",reqd:1,change:()=>scopeChanged(true)}));
        add(field("branch","Link",{options:"Branch",reqd:1,change:()=>scopeChanged(false)}));
        add(field("warehouse","Link",{options:"Warehouse",read_only:1}));
        add(field("item_group","Link",{options:"Item Group",change:reset}));
        add(field("search","Data",{placeholder:__("Name, code or barcode"),change:scheduleSearch}));
        quantityFields.forEach((definition)=>add({...definition, change:reset}));
        Object.entries(states).forEach(([key,values])=>add(select(key,values,{change:reset})));
        updateQuantityInputs((name)=>controls[name]);

        const next=$("<button class='btn btn-default btn-sm ml-2'>").text(__("Continue")).appendTo(pager);
        const back=$("<button class='btn btn-default btn-sm ml-2'>").text(__("Previous")).appendTo(pager);
        back.on("click",()=>{ if(trail.length) {cursor=trail.pop(); load();} });
        page.add_inner_button(__("Clear Filters"), clearFilters);
        if (has("Purchase User","Purchase Manager")) {
            page.add_inner_button(__("Prepare purchase draft"),()=>prepareDraft());
        }
        page.add_inner_button(__("Average Item Movement"),()=>{
            const f=filters();
            const {company,branch,warehouse,item_group,search}=f;
            frappe.route_options={company,branch,warehouse,item_group,search};
            if (!missingQuantityMessage(f)) {
                for (const {fieldname} of quantityFields) frappe.route_options[fieldname]=f[fieldname];
            }
            frappe.set_route("query-report","Average Item Movement");
        });
        const initial=await request("get_options");
        const route=frappe.route_options || {};
        const company=route.company || frappe.defaults.get_user_default("Company") ||
            (initial.companies?.length===1 ? initial.companies[0] : "");
        settingScope=true;
        if (company) await controls.company.set_value(company);
        if (route.branch) await controls.branch.set_value(route.branch);
        settingScope=false;
        await scopeChanged(false);

        async function load() {
            const version=++sequence;
            const f=filters();
            updateQuantityInputs((name)=>controls[name]);
            next.prop("disabled",true);
            back.prop("disabled",!trail.length);
            tableHost.empty();
            if (!f.company || !f.branch || !f.warehouse) {
                status.text(__("Choose a company and branch."));
                return;
            }
            const missing=missingQuantityMessage(f);
            if (missing) {
                status.text(missing);
                return;
            }
            status.text(__("Checking eligible items…"));
            let result;
            try {
                result=await request("get_catalog",{filters:JSON.stringify(f),cursor});
            } catch (_) {
                if (version===sequence) status.text(__("Unable to load the selected scope."));
                return;
            }
            if (version!==sequence) return;
            const more=result.next_cursor!=null;
            const message=more
                ? __("Showing {0} matches. Continue to check more eligible items.",[result.rows.length])
                : __("Showing {0} matches. End of the catalog for these filters.",[result.rows.length]);
            status.text(result.quantity_notice ? message+" "+result.quantity_notice : message);
            next.off("click").prop("disabled",!more).on("click",()=>{
                if (!more) return;
                trail.push(cursor);
                cursor=result.next_cursor;
                load();
            });
            if (!result.rows.length) return;
            const table=$("<table class='table table-sm table-hover'>").appendTo(tableHost);
            const tr=$("<tr>").appendTo($("<thead>").appendTo(table));
            ["Select","Item","Stock UOM","Physical","Sellable","ATP","Reorder Point","Unmet","Incoming","Record"]
                .forEach((heading)=>tr.append(text("th",__(heading))));
            const body=$("<tbody>").appendTo(table);
            for (const row of result.rows) {
                const tr=$("<tr>").appendTo(body);
                const selection=$("<td>").appendTo(tr);
                if (row.record_status==="Reviewed") {
                    const box=$("<input type='checkbox'>").attr("aria-label",__("Select {0}",[row.item_name]))
                        .prop("checked",picked.has(row.shortage_record)).appendTo(selection);
                    box.on("change",()=>box.prop("checked") ? picked.add(row.shortage_record) : picked.delete(row.shortage_record));
                }
                const button=$("<button class='btn btn-link p-0 text-left'>").text(row.item_name+" · "+row.item_code);
                button.on("click",()=>showDetails(row.item_code));
                $("<td>").append(button).appendTo(tr);
                [row.stock_uom,num(row.physical_qty),num(row.item_sellable_qty),num(row.available_to_promise),
                 row.reorder_point==null ? __("Unconfigured") : num(row.reorder_point),
                 num(row.unmet_qty),num(row.incoming_qty),row.record_status || (row.shortage_candidate ? __("Candidate") : "—")]
                    .forEach((value)=>tr.append(text("td",value)));
            }
        }

        async function showDetails(code) {
            const scopeArgs=scope();
            const data=await request("get_item_details",{filters:scopeArgs,item_code:code});
            const stock=data.stock;
            const dialog=new frappe.ui.Dialog({
                title:stock.item_name+" · "+code,size:"large",fields:[field("details","HTML")],
            });
            const visible=dialog.fields_dict.details.$wrapper;
            const controls=$("<div class='d-flex flex-wrap mb-3'>").appendTo(visible);
            const lines=$("<dl class='row'>").appendTo(visible);
            function fact(label,value) {
                lines.append(text("dt",__(label)).addClass("col-6"),text("dd",value).addClass("col-6"));
            }
            function action(label,handler) {
                $("<button class='btn btn-default btn-sm mr-2 mb-2'>").text(__(label)).on("click",handler).appendTo(controls);
            }
            const base={filters:scopeArgs,item_code:code};
            const reason=()=>field("reason","Small Text",{label:__("Reason"),reqd:1});
            async function save(method, params, editor) {
                const result=await request(method,{...base,...params},"POST");
                if (result?.failed) frappe.msgprint(__("Movement refresh failed. The prior snapshot is marked stale."));
                editor?.hide();
                dialog.hide();
                await load();
                await showDetails(code);
            }
            function write(label,fields,method,params) {
                frappe.prompt(fields,(values)=>save(method,params(values)),__(label),__("Save"));
            }
            const active=data.cases.find((record)=>["Open","Reviewed"].includes(record.status));
            const displayedCase=active || data.cases[0];
            if (!active && has("Stock User","Stock Manager","System Manager")) {
                const sources=(stock.shortage_candidate ? ["Candidate","Manual"] : ["Manual"]).join("\n");
                const links=[{value:"",label:__("No linked request")},
                    ...(data.requests || []).map((row)=>({value:row.request_line,label:row.document}))];
                action("Open shortage",()=>manualQuantityDialog(__("Open shortage"),stock.stock_uom,null,[
                    field("source","Select",{label:__("Source"),options:sources,reqd:1}),reason(),
                    field("request_line","Select",{label:__("Linked Request"),options:links}),
                ],(values,editor)=>save("open_shortage",values,editor)));
            }
            if (active && active.stock_uom===stock.stock_uom && has("Stock User","Stock Manager","System Manager")) {
                action("Correct manual quantity",()=>manualQuantityDialog(__("Correct manual quantity"),active.stock_uom,active,[
                    field("reason","Small Text",{label:__("Correction reason"),reqd:1}),
                ],(values,editor)=>save("correct_manual_quantity",{
                    ...values,shortage:active.name,expected_modified:active.modified,
                },editor)));
            }
            if (has("Stock Manager","System Manager")) {
                action("Edit reorder point",()=>write("Edit reorder point",[
                    field("unconfigured","Check",{label:__("Clear threshold"),default:stock.reorder_point==null ? 1 : 0}),
                    field("value","Float",{label:__("Manual Reorder Point"),default:stock.reorder_point ?? 0}),reason(),
                ],"edit_reorder_point",(v)=>({value:v.unconfigured ? "" : v.value ?? 0,reason:v.reason})));
            }
            if (active && has("Stock Manager")) {
                action("Record pharmacist review",()=>write("Record pharmacist review",[
                    field("decision","Select",{label:__("Decision"),reqd:1,
                        options:"Use requested item\nApprove alternative\nReject alternative"}),
                    field("alternative","Link",{label:__("Alternative Item"),options:"Item",
                        get_query:()=>({query:api+"search_alternative",filters:JSON.parse(scopeArgs)})}),reason(),
                ],"review_shortage",(v)=>({...v,shortage:active.name})));
            }
            if (active && has("Stock User","Stock Manager","System Manager")) {
                action("Close shortage",()=>write("Close shortage",[reason()],"close_shortage",
                    (v)=>({reason:v.reason,shortage:active.name})));
            }
            if (has("Stock Manager","System Manager")) action("Refresh movement",()=>{
                const fields=[field("end_date","Date",{label:__("Completed End Date")})];
                if (isSynthetic) fields.push(field("synthetic_start","Date",{label:__("Synthetic Coverage Start"),reqd:1}));
                write("Refresh movement",fields,"refresh_movement",(v)=>({...v,item_codes:JSON.stringify([code])}));
            });
            fact("Scope",[stock.company,stock.branch,stock.warehouse].join(" / "));
            fact("Stock Unit",stock.stock_uom);
            fact("Shortage status",displayedCase ? __(displayedCase.status) : __("No active shortage"));
            fact("Review decision",displayedCase?.review_decision ? __(displayedCase.review_decision) : __("Not recorded"));
            fact("Recorded Manual Quantity",recordedQuantity(
                displayedCase?.has_manual_qty ? displayedCase.manual_qty : null,displayedCase?.stock_uom,num));
            const pending=data.pending_procurement;
            const pendingLabel=pending.item_code && pending.item_code!==code ?
                __("Pending Procurement for {0}",[pending.item_code]) : __("Pending Procurement");
            fact(pendingLabel,pending.quantity==null ? __("Source access unavailable.") :
                recordedQuantity(pending.quantity,pending.stock_uom,num));
            for (const [title,key] of [["Physical","physical_qty"],["Sellable","item_sellable_qty"],["Blocked","blocked_qty"],
                ["Open Orders","open_order_qty"],["Reservations","item_reserved_qty"],["Overlap","overlap_qty"],
                ["After Commitments","item_after_reservation_qty"],["Safety Floor","safety_floor"],["ATP","available_to_promise"],
                ["Unmet Requests","unmet_qty"],["Confirmed Incoming","incoming_qty"]]) fact(title,num(stock[key]));
            fact("Manual Reorder Point",stock.reorder_point==null ? __("Unconfigured") : num(stock.reorder_point));
            if (data.manual_point) fact("Threshold Audit",[data.manual_point.changed_by,data.manual_point.changed_at,data.manual_point.change_reason].join(" · "));
            function section(title,rows,render,unavailable=false) {
                visible.append(text("h5",__(title)));
                if (!rows?.length) visible.append(text("p",__(unavailable ? "Source access unavailable." : "No records.")));
                else rows.forEach((row)=>visible.append(render(row)));
            }
            section("Average Item Movement",data.movement,(r)=>text("p",[
                r.window_days+" "+__("days"),r.history_status,r.coverage_days+" "+__("covered days"),r.period_end,
                __("Sales {0}, returns {1}, net {2}, daily {3}, 30-day equivalent {4}",
                    [num(r.gross_qty),num(r.return_qty),num(r.net_qty),num(r.daily_rate),num(r.monthly_rate)]),
                r.last_sale_date ? __("Last sale {0}",[r.last_sale_date]) : "",
                r.last_purchase_date ? __("Last actual purchase {0}",[r.last_purchase_date]) : "",
                r.stockout_observed ? __("Recorded physical stockout") : "",
                r.attribution_exceptions ? __("Attribution exceptions {0}",[r.attribution_exceptions]) : "",
                r.coverage_days && !r.gross_qty && !r.return_qty ? __("No sales posted") : "",
                r.return_qty && !r.net_qty ? __("Returns offset sales") : "",
                r.stale ? __("Stale snapshot") : "",r.provenance,
            ].filter(Boolean).join(" · ")));
            if (!data.movement.length) visible.append(text("p",__("Insufficient history for movement averages.")));
            section("Customer Requests",data.requests,(r)=>$("<p>").append(
                link("Customer Product Request",r.document),text("span"," · "+num(r.qty))),data.requests==null);
            section("Confirmed Incoming",data.incoming,(r)=>$("<p>").append(
                link("Purchase Order",r.document),text("span"," · "+[num(r.qty),r.schedule_date,r.overdue ? __("Overdue") : ""].filter(Boolean).join(" · "))),data.incoming==null);
            section("Shortage History",data.cases,(r)=>text("p",[
                r.name,__(r.status),r.owner,r.creation,r.opening_reason,
                recordedQuantity(r.has_manual_qty ? r.manual_qty : null,r.stock_uom,num),
                r.review_decision,r.alternative_item,r.reviewed_by,r.review_note,r.close_reason,
            ].filter(Boolean).join(" · ")));
            section("Manual Quantity Correction History",data.manual_quantity_history,(r)=>text("p",[
                r.timestamp,r.user,
                __("{0} → {1}",[
                    recordedQuantity(r.old.recorded ? r.old.quantity : null,r.stock_uom,num),
                    recordedQuantity(r.new.recorded ? r.new.quantity : null,r.stock_uom,num),
                ]),r.reason,
            ].join(" · ")));
            section("Threshold History",data.point_history,(r)=>text("p",[
                r.owner,r.creation,...r.changes.map(([key,before,after])=>key.replaceAll("_"," ")+
                    " "+(before ?? "—")+" → "+(after ?? "—")),
            ].join(" · ")));
            section("Purchase Request History",data.procurement,(r)=>{
                const entry=$("<p>");
                if (r.status==="Deleted") {
                    entry.append(text("span",r.material_request));
                } else {
                    const name=encodeURIComponent(r.material_request);
                    entry.append(
                        $("<a>",{href:"/app/purchase-invoice-management?purchase_request="+name}).text(r.material_request),
                        $("<a class='ml-2'>",{href:"/app/material-request/"+name}).text(__("Open in ERPNext")),
                    );
                }
                return entry.append(text("span"," · "+[r.request_line,__(r.status || ""),num(r.original_qty),
                    __("Pending {0}",[num(r.pending_qty)]),r.reason].filter(Boolean).join(" · ")));
            });
            section("Linked Orders and Receipts",data.purchase_trace,(r)=>{
                const line=$("<p>").append(link("Purchase Order",r.order_name),
                    text("span"," · "+__("Received {0} of {1} {2}",
                        [num(r.received_stock_qty),num(r.ordered_stock_qty),r.stock_uom])));
                for (const receipt of r.receipts) line.append(text("span"," · "),link(receipt.doctype,receipt.document),
                    text("span"," "+num(receipt.stock_qty)));
                return line;
            });
            dialog.show();
        }

        async function prepareDraft() {
            if (!picked.size) {
                frappe.msgprint(__("Select reviewed shortage records first."));
                return;
            }
            const scopeArgs=scope();
            const preview=await request("purchase_preview",{filters:scopeArgs,shortages:JSON.stringify([...picked])});
            const actionToken=Array.from(crypto.getRandomValues(new Uint32Array(4)),(n)=>n.toString(16)).join("-");
            const dialog=new frappe.ui.Dialog({
                title:__("Prepare Purchase Material Request"),size:"large",
                fields:[field("required_date","Date",{label:__("Required Date"),reqd:1}),field("lines","HTML")],
                primary_action_label:__("Save draft"),
                async primary_action(values) {
                    dialog.get_primary_btn().prop("disabled",true);
                    try {
                        const lines=preview.map((line,i)=>({
                            ...line,
                            quantity:entries[i].qty.val(),
                            reason:entries[i].reason?.val() ?? "",
                        }));
                        const result=await request("prepare_purchase_draft",{filters:scopeArgs,required_date:values.required_date,
                            request_token:actionToken,lines:JSON.stringify(lines)},"POST");
                        picked.clear();
                        dialog.hide();
                        await load();
                        frappe.route_options={purchase_request:result.material_request};
                        frappe.set_route("purchase-invoice-management");
                    } finally {
                        dialog.get_primary_btn().prop("disabled",false);
                    }
                },
            });
            $(dialog.wrapper).addClass("modal-dialog-scrollable");
            const host=dialog.fields_dict.lines.$wrapper;
            const summary=$("<dl class='row rounded mx-0 mb-3 p-3'>")
                .css({backgroundColor:"var(--subtle-fg)"}).appendTo(host);
            const selected=$("<div class='col-12 col-sm-4 px-0'>").appendTo(summary);
            selected.append(text("dt",__("Selected Items")),text("dd",preview.length).addClass("mb-2 mb-sm-0"));
            const summaryQuantity=$("<div class='col-12 col-sm-8 px-0'>").appendTo(summary);
            const totals=$("<dd class='mb-0 font-weight-bold text-break' role='status'>");
            summaryQuantity.append(text("dt",__("Total New Purchase Quantity")),totals);

            function purchaseFact(group, label, value, column) {
                $("<div>").addClass(column).append(
                    text("dt",__(label)).addClass("text-muted font-weight-normal"),
                    text("dd",value).addClass("mb-2 font-weight-bold text-break")
                ).appendTo(group);
            }
            const entries=preview.map((line,index)=>{
                const section=$("<section class='rounded mb-3 p-3'>")
                    .css({border:"1px solid var(--dark-border-color)"}).appendTo(host);
                const titleId="purchase-item-"+actionToken+"-"+index;
                section.attr("aria-labelledby",titleId).append(
                    text("h5",line.item_name).attr("id",titleId).addClass("font-weight-bold text-break mb-1"),
                    text("p",line.item_code).addClass("font-weight-bold text-break mb-2")
                );
                const stock=$("<dl class='row mb-1'>").appendTo(section);
                purchaseFact(stock,"Physical Stock",recordedQuantity(line.physical_qty,line.stock_uom,num),"col-12 col-sm-4");
                purchaseFact(stock,"Sellable Stock",recordedQuantity(line.sellable_qty,line.stock_uom,num),"col-12 col-sm-4");
                purchaseFact(stock,"Available to Promise (ATP)",recordedQuantity(line.atp,line.stock_uom,num),"col-12 col-sm-4");
                const procurement=$("<dl class='row pt-2 mb-1'>").css({borderTop:"1px solid var(--border-color)"}).appendTo(section);
                purchaseFact(procurement,"Recorded Manual Quantity",
                    recordedQuantity(line.recorded_manual_qty,line.recorded_stock_uom,num),"col-12 col-sm-6");
                purchaseFact(procurement,"Pending Procurement",
                    recordedQuantity(line.expected_pending,line.stock_uom,num),"col-12 col-sm-6");
                if (line.requested_item!==line.item_code) {
                    section.append(text("p",__("Approved alternative for {0}. Review the quantity and Stock UOM.",[line.requested_item])));
                }
                const qtyId="purchase-quantity-"+actionToken+"-"+index;
                section.append(text("label",__("New Purchase Quantity ({0})",[line.stock_uom]))
                    .attr("for",qtyId).addClass("font-weight-bold"));
                const qty=$("<input class='form-control' type='number' min='0' step='any' inputmode='decimal'>")
                    .attr("id",qtyId).val(line.proposed_quantity ?? "").appendTo(section);
                let reason;
                if (Number(line.expected_pending)>0) {
                    const reasonId="purchase-reason-"+actionToken+"-"+index;
                    section.append(text("label",__("Supplement Reason (required)")).attr("for",reasonId).addClass("mt-3"));
                    reason=$("<input class='form-control' type='text' aria-required='true'>")
                        .attr("id",reasonId).appendTo(section);
                }
                return {qty,reason,uom:line.stock_uom};
            });
            function updateTotals() {
                const byUom=new Map();
                for (const {qty,uom} of entries) {
                    const entered=qty.val();
                    const subtotal=byUom.get(uom) ?? null;
                    const amount=Number(entered);
                    byUom.set(uom,entered && Number.isFinite(amount) ? (subtotal ?? 0)+amount : subtotal);
                }
                totals.text([...byUom].map(([uom,subtotal])=>
                    `${subtotal==null ? "—" : num(subtotal)} ${uom}`
                ).join(" · "));
            }
            entries.forEach(({qty})=>qty.on("input",updateTotals));
            updateTotals();
            dialog.show();
        }
    };
})();

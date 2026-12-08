(() => {
    {% include "pharma_erp/public/js/shortage_core_filter_layout.js" %}
    {% include "pharma_erp/public/js/shortage_core_quantity_filters.js" %}
    const api = "pharma_erp.pharma_erp.page.shortage_management.shortage_management.";
    const queryName = "Average Item Movement";
    const quantityFields = quantityFilterFields();
    const options = (pairs) => pairs.map(([value,label])=>({value,label:__(label)}));
    function refreshWithQuantityFilters(report) {
        if (report._no_refresh) return;
        updateQuantityInputs((name)=>report.get_filter(name));
        report.$status.empty();
        const missing = missingQuantityMessage(report.get_filter_values());
        if (missing) {
            report.last_ajax?.abort();
            report.hide_loading_screen();
            report.toggle_report(false);
            report.data = [];
            report.toggle_message(true, missing);
            return;
        }
        return report.refresh(true);
    }
    const first = (report) => {
        if (report._no_refresh) return;
        if (report.get_filter_value("start_at")) return report.get_filter("start_at").set_value("");
        return refreshWithQuantityFilters(report);
    };
    async function clearFilters(report) {
        if (report._no_refresh) return;
        report._no_refresh = true;
        try {
            for (const fieldname of ["item_group", "search", "window_days", "end_date", "movement_sort", "start_at",
                ...quantityFields.map((field)=>field.fieldname)]) {
                const control = report.get_filter(fieldname);
                await control.set_value(control.df.default || "");
            }
        } finally {
            report._no_refresh = false;
        }
        return refreshWithQuantityFilters(report);
    }
    frappe.query_reports[queryName] = {
        filters:[
            {fieldname:"company",label:__("Company"),fieldtype:"Link",options:"Company",reqd:1,
                default:frappe.defaults.get_user_default("Company")},
            {fieldname:"branch",label:__("Branch"),fieldtype:"Link",options:"Branch",reqd:1},
            {fieldname:"warehouse",label:__("Warehouse"),fieldtype:"Link",options:"Warehouse"},
            {fieldname:"item_group",label:__("Item Group"),fieldtype:"Link",options:"Item Group"},
            {fieldname:"search",label:__("Item Search"),placeholder:__("Name, code or barcode"),fieldtype:"Data"},
            ...quantityFields,
            {fieldname:"window_days",label:__("Window"),fieldtype:"Select",options:"30\n90\n180",default:"30"},
            {fieldname:"end_date",label:__("Completed End Date"),fieldtype:"Date"},
            {fieldname:"movement_sort",label:__("Sort"),fieldtype:"Select",default:"net_desc",options:options([
                ["net_desc","Highest net movement"],["net_asc","Lowest net movement"],["gross_desc","Highest gross sales"],
                ["return_desc","Most returns"],["item_code","Item code"],
            ])},
            {fieldname:"start_at",label:__("Continue From"),fieldtype:"Data"},
        ].map((field)=>({...field,on_change:field.fieldname==="start_at" ? refreshWithQuantityFilters : first})),
        onload(report) {
            report.filters.forEach((control)=>labelFilter(control, "average-item-movement-filter"));
            updateQuantityInputs((name)=>report.get_filter(name));
            report.page.add_inner_button(__("Clear Filters"),()=>clearFilters(report));
            report.page.add_inner_button(__("Continue"),()=>{
                const token=report.$status.text().match(/[A-Za-z0-9_-]{28,}/)?.[0];
                if (token) report.set_filter_value("start_at",token);
            });
            report.page.add_inner_button(__("Refresh visible movement"),async ()=>{
                const filters=report.get_filter_values();
                const codes=[...new Set((report.data || []).map((row)=>row.item_code).filter(Boolean))];
                if (!codes.length) {
                    frappe.msgprint(__("Load the items to refresh first."));
                    return;
                }
                const args={filters:JSON.stringify(filters),item_codes:JSON.stringify(codes),end_date:filters.end_date};
                const info=(await frappe.call({method:api+"get_options",type:"GET"})).message;
                const refresh=async (values={})=>{
                    const result=await frappe.call({method:api+"refresh_movement",type:"POST",args:{...args,...values}});
                    if (result.message?.failed) frappe.msgprint(__("Movement refresh failed. The prior snapshot is marked stale."));
                    await report.refresh();
                };
                if (info.synthetic) {
                    frappe.prompt({fieldname:"synthetic_start",fieldtype:"Date",label:__("Synthetic Coverage Start"),reqd:1},
                        refresh,__("Refresh movement"),__("Refresh"));
                } else {
                    await refresh();
                }
            });
        },
    };
})();

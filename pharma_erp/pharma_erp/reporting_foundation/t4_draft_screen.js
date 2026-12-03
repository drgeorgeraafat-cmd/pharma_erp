/* EC-R1 T4 Step 4H — OFFLINE draft renderer ONLY.
 * Not a Desk page, route, Frappe API, or authority to view financial data.
 * No network, callbacks, form submission, export or print. This file is NOT
 * registered or included in any Desk bundle in this step.
 */
(function (root, factory) {
    'use strict';
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else root.PharmacyT4DraftScreen = api;
})(typeof window !== 'undefined' ? window : {}, function () {
    'use strict';
    const KEYS = ['product_gross_profit', 'return_fee_income', 'combined_financial_impact'];
    const FILTERS = ['company', 'branch', 'from_date', 'to_date'];
    const ENGLISH_CARD_LABELS = Object.freeze(['Product Gross Profit', 'Return Fees', 'Combined Impact']);
    function escapeHTML(value) {
        return String(value).replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
    }
    function check(model) {
        if (!model || model.mode !== 'source-only-unregistered' ||
            model.report_registered !== false || model.final_acceptance !== false ||
            model.export_enabled !== false || model.print_enabled !== false ||
            model.refresh_enabled !== false) throw new Error('T4: restricted draft only');
        if (!Array.isArray(model.filters) || model.filters.length !== 4 ||
            !model.filters.every((f,i) => f && f.key === FILTERS[i] && f.editable === false && typeof f.value === 'string'))
            throw new Error('T4: invalid draft filters');
        if (model.filters[0].value !== 'Cure' || model.filters[1].value !== 'Main Branch')
            throw new Error('T4: invalid branch draft scope');
        if (!Array.isArray(model.cards) || model.cards.length !== 3 ||
            !model.cards.every((c,i) => c && c.key === KEYS[i] && typeof c.state === 'string' &&
                (c.value === null || typeof c.value === 'string')))
            throw new Error('T4: invalid measure cards');
        const goodStates = ['Verified Supplied Rows', 'Reconciled Supplied Rows', 'Verified Supplied Rows'];
        const badStates = ['Incomplete / Not reliable', 'Reconciliation / Coverage Pending', 'WITHHELD — Incomplete'];
        for (let i = 0; i < 3; i++) {
            const c = model.cards[i];
            if (![goodStates[i], badStates[i]].includes(c.state)) throw new Error('T4: invalid measure state');
            if (c.value === null && c.state !== badStates[i]) throw new Error('T4: verified amount missing');
            if (c.value !== null && c.state !== goodStates[i]) throw new Error('T4: unverified amount');
            if (c.value !== null && !/^-?(?:0|[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)\.\d{2}$/.test(c.value))
                throw new Error('T4: invalid amount');
        }
        if (model.cards[2].value !== null && (model.cards[0].value === null || model.cards[1].value === null))
            throw new Error('T4: incomplete combined measure');
        if (!Array.isArray(model.warnings) || !model.warnings.length || !Array.isArray(model.diagnostics))
            throw new Error('T4: missing status diagnostics');
    }
    function render(model) {
        check(model);
        const filters = model.filters.map(f =>
            '<label class="t4-filter"><span>' + escapeHTML(f.label) + '</span><input type="text" disabled aria-disabled="true" value="' + escapeHTML(f.value) + '"></label>'
        ).join('');
        const cards = model.cards.map((c, i) =>
            '<section class="t4-card" aria-label="' + escapeHTML(c.label) + '"><h3>' + escapeHTML(c.label) +
            ' <small>/ ' + escapeHTML(ENGLISH_CARD_LABELS[i]) + '</small></h3><div class="t4-value">' + (c.value === null ? '<span class="t4-withheld">WITHHELD — Incomplete</span>' : escapeHTML(c.value)) +
            '</div><p class="t4-status">' + escapeHTML(c.state) + '</p><p>' + escapeHTML(c.note) + '</p></section>'
        ).join('');
        const warnings = model.warnings.map(w => '<li>' + escapeHTML(w) + '</li>').join('');
        const diagnostic = model.diagnostics.map(d => '<tr><th scope="row">' + escapeHTML(d[0]) +
            '</th><td>' + escapeHTML(d[1]) + '</td></tr>').join('');
        const css = `<style>
.t4-draft{font-family:system-ui,Arial,sans-serif;max-width:1100px;margin:16px auto;color:#203044;line-height:1.5}
.t4-draft .t4-head{display:flex;align-items:start;justify-content:space-between;gap:16px;flex-wrap:wrap}
.t4-draft .t4-flag{font-size:12px;border:1px solid #d9a441;border-radius:20px;padding:5px 10px;background:#fff8eb}
.t4-draft .t4-filters{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin:22px 0}
.t4-draft .t4-filter{display:flex;flex-direction:column;font-size:13px;gap:5px}
.t4-draft input{border:1px solid #d8e0e8;border-radius:8px;padding:10px;background:#f6f8fa;color:#536273;opacity:1}
.t4-draft .t4-cards{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
.t4-draft .t4-cards>.t4-card:nth-child(3){grid-column:1/-1;background:#f7fafc;border-top:3px solid #1e688d}
@media (max-width:650px){.t4-draft .t4-cards{grid-template-columns:1fr}.t4-draft .t4-cards>.t4-card:nth-child(3){grid-column:auto}}
.t4-draft .t4-card{border:1px solid #d8e0e8;border-radius:12px;padding:16px;background:#fff}
.t4-draft .t4-card h3{font-size:16px;margin:0 0 12px}.t4-draft .t4-card h3 small{font-size:12px;color:#536273;font-weight:500}.t4-draft .t4-value{font-size:27px;font-weight:700;font-variant-numeric:tabular-nums}
.t4-draft .t4-withheld{font-size:17px;color:#a14c23}.t4-draft .t4-status{font-size:12px;font-weight:700}
.t4-draft .t4-banner{padding:12px;border-left:3px solid #d9a441;background:#fff9f0;margin:16px 0}
.t4-draft table{width:100%;border-collapse:collapse}.t4-draft th,.t4-draft td{text-align:left;border-bottom:1px solid #eee;padding:7px}
.t4-draft button{padding:9px 14px;margin-right:8px}.t4-draft button:disabled{opacity:.45;cursor:not-allowed}
</style>`;
        return css + '<main class="t4-draft" data-t4-source-only="true">' +
            '<header class="t4-head"><div><h2>' + escapeHTML(model.title) + '</h2><p>' + escapeHTML(model.coverage_status) +
            '</p></div><span class="t4-flag">NOT REGISTERED · SOURCE ONLY</span></header>' +
            '<div class="t4-filters">' + filters + '</div>' +
            '<div class="t4-cards">' + cards + '</div>' +
            '<aside class="t4-banner" role="status"><strong>Data quality / جودة البيانات</strong><ul>' + warnings + '</ul></aside>' +
            '<details><summary>Source Coverage Diagnostics</summary><table><tbody>' + diagnostic + '</tbody></table></details>' +
            '<p>' + escapeHTML(model.disclaimer) + '</p>' +
            '<nav aria-label="Disabled T4 output actions"><button type="button" disabled>Refresh</button>' +
            '<button type="button" disabled>Export</button><button type="button" disabled>Print</button></nav></main>';
    }
    return Object.freeze({renderDraftScreen: render});
});

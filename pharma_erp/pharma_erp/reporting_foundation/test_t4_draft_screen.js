'use strict';
/* Step 4H static draft renderer tests. No network or ERP site. */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const view=require('./t4_draft_screen.js');
const source=fs.readFileSync(path.join(__dirname,'t4_draft_screen.js'),'utf8');
const model={
    mode:'source-only-unregistered',report_registered:false,final_acceptance:false,
    export_enabled:false,print_enabled:false,refresh_enabled:false,
    title:'T4 Profitability Draft',coverage_status:'Incomplete / Not reliable',
    filters:[
      {key:'company',label:'Company / الشركة',value:'Cure',editable:false},
      {key:'branch',label:'Branch / الفرع',value:'Main Branch',editable:false},
      {key:'from_date',label:'From / من',value:'2026-11-01',editable:false},
      {key:'to_date',label:'To / إلى',value:'2026-11-28',editable:false},
    ],
    cards:[
      {key:'product_gross_profit',label:'Product Gross Profit',value:null,state:'Incomplete / Not reliable',note:'Unverified cost'},
      {key:'return_fee_income',label:'Return-Fee Income (Signed)',value:'-5.00',state:'Reconciled Supplied Rows',note:'Signed'},
      {key:'combined_financial_impact',label:'Combined Financial Impact',value:null,state:'WITHHELD — Incomplete',note:'Not net profit'},
    ],
    diagnostics:[['unverified_stock_line_count','9'],['source_sle_count','1']],
    warnings:['Source-only preview, NOT a registered or user-authorized financial report.'],
    disclaimer:'Combined impact is NOT pharmacy Net Profit.'
};
function copy(x){return JSON.parse(JSON.stringify(x))}
function expectReject(change){assert.throws(()=>view.renderDraftScreen(change(copy(model))),/T4:/)}
let count=0;
function test(name,fn){fn();count++;console.log('PASS',name)}

test('draft renders with explicit not-registered flag',()=>{
 const html=view.renderDraftScreen(copy(model));
 assert.match(html,/NOT REGISTERED/);
 assert.match(html,/source-only/);
});
test('four locked filters',()=>{
 const html=view.renderDraftScreen(copy(model));
 assert.equal((html.match(/aria-disabled="true"/g)||[]).length,4);
 assert.match(html,/Main Branch/);
});
test('three measure cards',()=>{
 const html=view.renderDraftScreen(copy(model));
 assert.equal((html.match(/class="t4-card"/g)||[]).length,3);
});
test('withheld not zero',()=>{
 const html=view.renderDraftScreen(copy(model));
 assert.match(html,/WITHHELD — Incomplete/);
 assert.ok(!html.includes('>0.00</div>'));
});
test('signed fees displayed',()=>assert.match(view.renderDraftScreen(copy(model)),/-5.00/));
test('export print refresh permanently disabled',()=>{
 const html=view.renderDraftScreen(copy(model));
 for(const action of ['Export','Print','Refresh'])assert.match(html,new RegExp('<button type="button" disabled>'+action+'</button>'));
});
test('script has no async network and Frappe calls',()=>{
 for(const forbidden of ['frappe.call','fetch(','XMLHttpRequest','window.open(','window.print(','localStorage','sessionStorage'])
  assert.equal(source.includes(forbidden),false,forbidden);
});
test('XSS in values escaped',()=>{
 const v=copy(model);v.warnings.push('<img src=x onerror=alert(1)>');
 v.filters[3].value='"><script>alert(1)</script>';
 const html=view.renderDraftScreen(v);
 assert.ok(!html.includes('<img src=x'));
 assert.ok(!html.includes('value=""><script>'));
 assert.match(html,/&lt;img/);
 assert.match(html,/&lt;script/);
});
test('reject registered report',()=>expectReject(x=>(x.report_registered=true,x)));
test('reject approved report',()=>expectReject(x=>(x.final_acceptance=true,x)));
test('reject enabled export',()=>expectReject(x=>(x.export_enabled=true,x)));
test('reject enabled print',()=>expectReject(x=>(x.print_enabled=true,x)));
test('reject enabled refresh',()=>expectReject(x=>(x.refresh_enabled=true,x)));
test('reject all branches',()=>expectReject(x=>(x.filters[1].value='All Branches',x)));
test('reject wrong company',()=>expectReject(x=>(x.filters[0].value='Other',x)));
test('reject editable filters',()=>expectReject(x=>(x.filters[2].editable=true,x)));
test('reject missing card',()=>expectReject(x=>(x.cards.pop(),x)));
test('reject combined without both components',()=>expectReject(x=>(x.cards[2].value='5.00',x)));
test('reject missing warnings',()=>expectReject(x=>(x.warnings=[],x)));
test('reject unknown mode',()=>expectReject(x=>(x.mode='desk',x)));
test('reject unverified product monetary value',()=>expectReject(x=>(x.cards[0].value='10.00',x)));
test('reject an invented measure state',()=>expectReject(x=>(x.cards[0].state='Approved',x)));
test('reject unverified fee monetary value',()=>expectReject(x=>(x.cards[1].state='Reconciliation / Coverage Pending',x)));
test('reject NaN amounts',()=>expectReject(x=>(x.cards[1].value='NaN',x)));
test('approved title and Arabic breakdown render without markup injection',()=>{
 const m=copy(model);
 m.title='تقرير الأرباح';
 m.cards[0].label='أرباح المنتجات';
 m.cards[1].label='رسوم المرتجعات';
 m.cards[2].label='إجمالي الأثر المالي';
 const html=view.renderDraftScreen(m);
 assert.match(html,/<h2>تقرير الأرباح<\/h2>/);
 assert.ok(html.includes('أرباح المنتجات <small>/ Product Gross Profit</small>'));
 assert.ok(html.includes('رسوم المرتجعات <small>/ Return Fees</small>'));
 assert.ok(html.includes('إجمالي الأثر المالي <small>/ Combined Impact</small>'));
 assert.ok(!html.includes('T4 — Product Profitability'));
});
test('approved two-above and combined-below layout',()=>{
 const html=view.renderDraftScreen(copy(model));
 assert.ok(html.includes('grid-template-columns:repeat(2,minmax(0,1fr))'));
 assert.ok(html.includes('.t4-cards>.t4-card:nth-child(3){grid-column:1/-1'));
});
test('approved labels never enable buttons or alter signed money',()=>{
 const m=copy(model);m.cards[1].label='رسوم المرتجعات';
 const html=view.renderDraftScreen(m);
 assert.ok(html.includes('-5.00'));
 assert.match(html,/WITHHELD — Incomplete/);
 for(const action of ['Export','Print','Refresh'])assert.match(html,new RegExp('<button type="button" disabled>'+action+'</button>'));
});
console.log('STEP4H_DRAFT_JS_TESTS',count,'PASS');

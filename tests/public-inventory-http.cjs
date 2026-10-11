// Runs the real page controller against an isolated backend created by
// tools/check_public_inventory_ui.py. No browser or model transport is used.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const root=path.resolve(__dirname,'..'),nodes={},fields={},writes=[];
const $=id=>nodes[id]??={events:{},textContent:'',innerHTML:'',disabled:false,addEventListener(n,f){this.events[n]=f;}};
$('#inventoryForm').elements={namedItem:k=>fields[k]??={value:''}};
const headers={'Content-Type':'application/json','Cookie':process.env.STOCK_TEST_COOKIE,'X-CSRF-Token':process.env.STOCK_TEST_CSRF};
async function api(url,opts={}){
  if(opts.method)writes.push({url,...opts});
  const response=await fetch(process.env.STOCK_TEST_URL+url,{headers,method:opts.method||'GET',body:opts.body?JSON.stringify(opts.body):undefined});
  const value=await response.json();if(!response.ok)throw Error(value.error||response.status);return value;
}
let initialized;const initial=new Promise(resolve=>initialized=resolve);
vm.runInNewContext(fs.readFileSync(path.join(root,'static/human-ai-inventory.js'),'utf8'),{
  URLSearchParams,location:{search:''},crypto:require('node:crypto').webcrypto,
  FormData:class{get(k){return fields[k]?.value??'';}},
  App:{mount:fn=>fn({$,api,signal:{aborted:false},header(){},sessionReady:Promise.resolve(),on:(n,e,f)=>n.addEventListener(e,f),poll:async f=>{await f();initialized();}})}
});
(async()=>{
  await initial;assert.equal($('#inventorySave').disabled,false);
  assert.match($('#inventoryPublic').innerHTML,/<dt>已生成<\/dt><dd>1<\/dd>/);
  $('#inventoryNew').events.click();
  for(const [k,v] of Object.entries({name:'真实HTTP前端计划',target_inventory:'24',max_pending:'2',window:'scheduled',start:'22:00',end:'06:00',utc_offset:'480',weekdays:'0,6'}))fields[k].value=v;
  await $('#inventoryForm').events.submit({preventDefault(){}});
  const create=writes[0];assert.equal(create.method,'POST');assert.equal('owners' in create.body,false);
  assert.equal(create.body.target_inventory,24);assert.equal(create.body.max_pending,2);
  assert.equal(create.body.schedule.start,'22:00');assert.equal(create.body.schedule.end,'06:00');
  assert.equal($('#inventorySave').textContent,'保存计划');assert.equal(fields.target_inventory.value,24);
  const saved=(await api('/api/admin/human-ai/plans')).plans.find(d=>d.plan.name==='真实HTTP前端计划');
  assert.ok(saved);assert.equal(saved.plan.model_snapshot.model,'synthetic');assert.equal(saved.plan.schedule.start,'22:00');
  fields.target_inventory.value='25';await $('#inventoryForm').events.submit({preventDefault(){}});
  assert.equal(writes[1].method,'PUT');assert.equal(writes[1].body.revision,saved.plan.revision);assert.equal(fields.target_inventory.value,25);
  const ctx={};vm.runInNewContext(fs.readFileSync(path.join(root,'static/workspace-inventory.js'),'utf8')+'\nglobalThis.testUI=WorkspaceInventory;',ctx);
  const dashboard=await api('/api/admin/workspace/inventory'),html=ctx.testUI.render(dashboard);
  assert.match(html,/1<\/strong> 场已生成公共内容/);assert.match(html,/<dt>可评测<\/dt><dd>待核验 场/);
  assert.equal(dashboard.human_ai.scope,'server_public');assert.equal(dashboard.long_form.scope,'server_public');
  console.log('PASS: real page controller + HTTP create/update/revision, target/concurrency, no owners, legal synthetic model/overnight schedule, actual dashboard render.');
})().catch(e=>{console.error(e);process.exitCode=1;});

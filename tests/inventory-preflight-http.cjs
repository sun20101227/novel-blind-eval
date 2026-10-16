// Real HTTP + real page controller; VM supplies only the DOM. No browser driver.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const root=path.resolve(__dirname,'..'),mode=process.env.PREFLIGHT_TEST_MODE,nodes={},fields={},writes=[];
const $=id=>nodes[id]??={events:{},textContent:'',innerHTML:'',disabled:false,setAttribute(){},focus(){},addEventListener(e,f){this.events[e]=f;}};
$('#inventoryForm').elements={namedItem:k=>fields[k]??={value:''}};
const headers={'Content-Type':'application/json',Cookie:process.env.STOCK_TEST_COOKIE,'X-CSRF-Token':process.env.STOCK_TEST_CSRF};
async function api(url,opts={}){
  if(opts.method)writes.push(JSON.parse(JSON.stringify({url,...opts})));
  const res=await fetch(process.env.STOCK_TEST_URL+url,{headers,method:opts.method||'GET',body:opts.body?JSON.stringify(opts.body):undefined});
  const value=await res.json();if(!res.ok)throw Object.assign(Error(value.error||res.status),{status:res.status});return value;
}
let initialized;const initial=new Promise(r=>initialized=r);
vm.runInNewContext(fs.readFileSync(path.join(root,'static/human-ai-inventory.js'),'utf8'),{
  URLSearchParams,location:{search:''},crypto:require('node:crypto').webcrypto,
  FormData:class{get(k){return fields[k]?.value??'';}},
  App:{mount:f=>f({$,api,signal:{aborted:false},header(){},sessionReady:Promise.resolve(),on:(n,e,f)=>n.addEventListener(e,f),poll:async f=>{await f();initialized();}})}
});
const submit=()=>$('#inventoryForm').events.submit({preventDefault(){}});
(async()=>{
  await initial;const previous=(await api('/api/admin/human-ai/plans/default')).plan;
  assert.equal($('#inventorySave').disabled,false);
  assert.equal($('#inventoryCheck').disabled,mode!=='preflight');
  fields.name.value='原有计划只改名字';$('#inventoryForm').events.input();await submit();
  const update=writes.find(w=>w.method==='PUT');assert.ok(update,$('#inventoryStatus').textContent);
  for(const key of ['owners','quotas','profile_id','extraction_profile_id'])assert.equal(key in update.body,false,key);
  assert.equal('target_inventory' in update.body,mode!=='legacy');
  const saved=(await api('/api/admin/human-ai/plans/default')).plan;
  assert.equal(saved.name,'原有计划只改名字');assert.equal(saved.revision,previous.revision+1);
  assert.deepEqual(saved.model_snapshot,previous.model_snapshot);assert.deepEqual(saved.extraction_snapshot,previous.extraction_snapshot);
  assert.deepEqual(saved.owners,previous.owners);assert.deepEqual(saved.quotas,previous.quotas);
  if(mode==='preflight'){
    assert.match(writes[0].url,/preflight$/);assert.equal(writes[0].body.draft.revision,previous.revision);
    assert.equal('request_key' in writes[0].body.draft,false);
    $('#inventoryQuotaAdd').events.click();
    for(const [field,value] of [['genre','悬疑'],['target','2']])$('#inventoryForm').events.input({target:{dataset:{quotaIndex:'0',quotaField:field},value}});
    await $('#inventoryCheck').events.click();assert.match($('#inventoryPreviewState').textContent,/可以保存/);
    assert.match($('#inventoryPreviewReport').innerHTML,/费用：无法估算/);
    assert.match($('#inventoryPreviewReport').innerHTML,/历史整书锁定 1/);
    await submit();assert.equal((await api('/api/admin/human-ai/plans/default')).plan.quotas[0].target,2);
    // A real constraint error leaves edits intact and sends no PUT.
    fields.target_inventory.value='1';$('#inventoryForm').events.input();const before=writes.filter(w=>w.method==='PUT').length;
    await submit();assert.match($('#inventoryPreviewState').textContent,/不能保存/);
    assert.equal(writes.filter(w=>w.method==='PUT').length,before);assert.equal(fields.target_inventory.value,'1');
    fields.target_inventory.value=String(saved.target_inventory);$('#inventoryForm').events.input();
    // A revision may change after preview; retain the local draft on actual HTTP conflict.
    const original=(await api('/api/admin/human-ai/plans/default')).plan;
    await api('/api/admin/human-ai/plans/default',{method:'PUT',body:{revision:original.revision,name:'另一管理员已修改'}});
    fields.name.value='尚未保存的本机草稿';$('#inventoryForm').events.input();const putCount=writes.filter(w=>w.method==='PUT').length;
    await submit();assert.equal(writes.filter(w=>w.method==='PUT').length,putCount);assert.equal(fields.name.value,'尚未保存的本机草稿');
    assert.match($('#inventoryPreviewState').textContent,/不能保存/);
    // Both independent drafts pass preflight; transactional enable permits only one.
    const pair=[];
    for(const genre of ['atomic-a','atomic-b'])pair.push((await api('/api/admin/human-ai/plans',{method:'POST',body:{name:genre,request_key:genre,enabled:false,target_inventory:20,quotas:[{genre,target:12}]}})).plan);
    for(const p of pair){const preview=await api('/api/admin/human-ai/plans/preflight',{method:'POST',body:{plan_id:p.id,draft:{revision:p.revision,enabled:true}}});assert.equal(preview.can_save,true);assert.equal(preview.cost,null);}
    const raced=await Promise.allSettled(pair.map(p=>api('/api/admin/human-ai/plans/'+p.id,{method:'PUT',body:{revision:p.revision,enabled:true}})));
    assert.equal(raced.filter(r=>r.status==='fulfilled').length,1);
    const loser=raced.find(r=>r.status==='rejected');assert.equal(loser.reason.status,409);
    const views=await api('/api/admin/human-ai/plans');assert.equal(views.plans.filter(v=>pair.some(p=>p.id===v.plan.id)&&v.plan.enabled).length,1);
    const winner=raced.find(r=>r.status==='fulfilled').value.plan;
    await api('/api/admin/human-ai/plans/'+winner.id,{method:'PUT',body:{revision:winner.revision,enabled:false}});
    console.log('PASS: new backend read-only warnings, unknown costs, legacy book lock, stale revision and atomic cross-plan quota conflict; emergency disable succeeds.');
  }else{
    assert.equal(writes.length,1);assert.equal($('#inventoryQuotaAdd').disabled,true);
  }
  console.log(`PASS: ${mode} real frontend/HTTP; exact legacy fields, model snapshots, owners, revision and quota/preflight behavior.`);
})().catch(e=>{console.error(e);process.exitCode=1;});

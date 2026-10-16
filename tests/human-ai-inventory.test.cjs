const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../static/human-ai-inventory.js'),'utf8');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function setup(api,{capabilities=null}={}){
  const nodes={},fields={};
  const $=id=>nodes[id]??={events:{},textContent:'',innerHTML:'',disabled:false,attributes:{},setAttribute(k,v){this.attributes[k]=v;},focus(){this.focused=true;},addEventListener(n,f){this.events[n]=f;}};
  $('#inventoryForm').elements={namedItem:k=>fields[k]??={value:''}};
  let refresh,key=0,leaveSignals=0,cleared=0;const signal={aborted:false},dialogs=[];
  $('#inventoryForm').dispatchEvent=e=>{leaveSignals++;$('#inventoryForm').events[e.type]?.(e);};
  const makeNode=()=>({events:{},setAttribute(){},remove(){},addEventListener(n,f){this.events[n]=f;}});
  $('#inventoryForm').parentNode={append:box=>dialogs.push(box)};
  const scopedApi=async(p,o)=>{
    if(p==='/api/admin/model-groups')return {profiles:[{id:'chosen',name:'<Model>',model:'gpt-6-astra',available:true},{id:'other',name:'Other',model:'other-model',available:true}]};
    if(p.endsWith('/capabilities')){if(capabilities)return capabilities;throw Object.assign(Error('not found'),{status:404});}
    const out=await api(p,o);return !o&&p==='/api/admin/human-ai/plans'&&!out.plans?{plans:[out],can_edit:out.can_edit,default_plan_id:out.plan.id}:out;
  };
  vm.runInNewContext(script,{Event,URLSearchParams,location:{search:''},crypto:{randomUUID:()=>`key-${++key}`},App:{saved:()=>cleared++,motion:{openDialog(){}},mount:f=>f({$,api:scopedApi,header(){},sessionReady:Promise.resolve(),signal,document:{createElement:makeNode},on:(node,event,fn)=>node.addEventListener(event,fn),poll:f=>{refresh=f;f();}})},FormData:class{
    get(k){return fields[k]?.value??'';}getAll(k){return k==='owner'?['selected-account']:[];}
  }});
  return {$,fields,refresh:()=>refresh(),signal,leaveSignals:()=>leaveSignals,cleared:()=>cleared,confirm:(accepted=true)=>{const box=dialogs.at(-1);box.returnValue=accepted?'confirm':'cancel';box.events.close();},dialogs};
}
const data={can_edit:true,scope:'server_public',target_mode:'global_shared',plan:{id:'default',name:'默认计划',revision:3,enabled:false,owners:['selected-account'],target_inventory:20,max_pending:3,interval_seconds:30,daily_calls:20,daily_tokens:100000,profile_id:null,schedule:null},accounts:[{participant_id:'selected-account',username:'<private>'}],usage:{calls:0,reserved_tokens:0},inventory:[],tasks:[]};
test('inventory saves global target separately from concurrency, without owners, and preserves profiles/window',async()=>{
  let saved;const f=setup(async(p,o)=>{if(o)saved={p,...o};return data;});await flush();
  assert.equal(f.fields.target_inventory.value,20);assert.equal(f.fields.max_pending.value,3);
  Object.assign(f.fields.enabled,{value:'yes'});
  f.fields.profile_id.value='chosen';f.fields.extraction_profile_id.value='other';
  for(const [k,value] of Object.entries({window:'scheduled',start:'17:00',end:'21:00',utc_offset:'480',weekdays:'0,6'}))f.fields[k].value=value;
  const pending=f.$('#inventoryForm').events.submit({preventDefault(){}});await flush();f.confirm();await pending;
  assert.equal(saved.method,'PUT');assert.equal(saved.body.enabled,true);
  assert.equal(saved.p,'/api/admin/human-ai/plans/default');assert.equal(saved.body.revision,3);
  assert.equal('owners' in saved.body,false);assert.equal(saved.body.target_inventory,20);assert.equal(saved.body.max_pending,3);
  assert.equal(saved.body.daily_calls,20);assert.equal(saved.body.schedule.utc_offset,480);
  assert.equal(JSON.stringify(saved.body.schedule.weekdays),'[0,6]');
  assert.equal(saved.body.schedule.start,'17:00');assert.equal(saved.body.schedule.end,'21:00');
  assert.equal(saved.body.profile_id,'chosen');assert.equal(saved.body.extraction_profile_id,'other');
  assert.doesNotMatch(f.fields.profile_id.innerHTML,/value="other" disabled/);
});
test('failed inventory save preserves edits and restores retry button',async()=>{
  const f=setup(async(p,o)=>{if(o)throw Error('网络中断');return data;});await flush();
  f.fields.daily_calls.value='12';
  await f.$('#inventoryForm').events.submit({preventDefault(){}});
  assert.equal(f.fields.daily_calls.value,'12');
  assert.equal(f.$('#inventorySave').disabled,false);
  assert.equal(f.$('#inventoryStatus').textContent,'网络中断');
});
test('polling updates stages and escaped errors without overwriting dirty configuration',async()=>{
  let latest=data;const f=setup(async()=>latest);await flush();
  assert.match(f.fields.profile_id.innerHTML,/&lt;Model&gt;/);
  f.fields.daily_calls.value='12';f.$('#inventoryForm').events.input();
  latest={...data,tasks:[{id:'test',owner:'selected-account',status:'uncertain',stage:'generating',generation_model:'frozen',error:'<private>',error_code:'safe-id'}]};
  await f.refresh();
  assert.equal(f.fields.daily_calls.value,'12');
  assert.match(f.$('#inventoryStatus').textContent,/尚未保存/);
  assert.match(f.$('#inventoryTasks').innerHTML,/结果未知/);
  assert.match(f.$('#inventoryTasks').innerHTML,/&lt;private&gt;/);
  assert.doesNotMatch(f.$('#inventoryTasks').innerHTML,/<private>/);
});
test('ordinary administrators can observe but cannot submit changes',async()=>{
  let writes=0;const f=setup(async(p,o)=>{if(o)writes++;return {...data,can_edit:false};});await flush();
  assert.equal(f.$('#inventoryFields').disabled,true);assert.equal(f.$('#inventorySave').disabled,true);
  await f.$('#inventoryForm').events.submit({preventDefault(){}});assert.equal(writes,0);
});
test('unrecognizable backend is read-only and never receives guessed public target fields',async()=>{
  let writes=0;const {target_inventory,...plan}=data.plan;
  const f=setup(async(p,o)=>{if(o)writes++;return {...data,plan};});await flush();
  assert.equal(f.$('#inventorySave').disabled,true);assert.equal(f.$('#inventoryNew').disabled,true);
  assert.match(f.$('#inventoryLegacy').textContent,/需升级/);
  await f.$('#inventoryForm').events.submit({preventDefault(){}});
  f.$('#inventoryNew').events.click();assert.equal(writes,0);
});
test('public target edits survive polling together with original revision and plan choice lock',async()=>{
  let latest=data,saved;const f=setup(async(p,o)=>{if(o)saved=o;return latest;});await flush();
  f.fields.target_inventory.value='250';f.fields.max_pending.value='2';f.$('#inventoryForm').events.input();
  latest={...data,plan:{...data.plan,target_inventory:30,max_pending:8,revision:6}};await f.refresh();
  assert.equal(f.fields.target_inventory.value,'250');assert.equal(f.fields.max_pending.value,'2');
  assert.equal(f.$('#inventoryPlan').disabled,true);assert.equal(f.$('#inventoryNew').disabled,true);
  await f.$('#inventoryForm').events.submit({preventDefault(){}});
  assert.equal(saved.body.target_inventory,250);assert.equal(saved.body.max_pending,2);assert.equal(saved.body.revision,3);
});
test('public inventory form has distinct target/concurrency controls and no audience selector',()=>{
  const html=fs.readFileSync(path.join(__dirname,'../static/human-ai-inventory.html'),'utf8');
  assert.match(html,/name="target_inventory"/);assert.match(html,/name="max_pending"/);
  assert.doesNotMatch(html,/inventoryAccounts|name="owner"|必须选择目标账号/);
  assert.match(html,/studio\.css/);assert.match(html,/max-width:700px/);
});
test('public counts, unknown billing and service stop reasons are independent of owner rows and recent tasks',async()=>{
  const base={...data,service_state:'source_wait',stop_reason:'没有新的合格公共书源 <safe>',retry_at:1791763200,public_inventory:{scope:'server_public',generated:7,available:null,pending_validation:7,generating:0,failed:3,uncertain:1,budget_wait:0,healthy_reserved:7},capacity:{plan_max:12,all_human_ai_max:24},inventory:[{owner:'legacy',status:'ready',count:999}]};
  let latest=base;const f=setup(async()=>latest);await flush();
  const html=f.$('#inventoryPublic').innerHTML;
  assert.match(html,/<dt>已生成<\/dt><dd>7<\/dd>/);assert.match(html,/<dt>可评测<\/dt><dd>待核验<\/dd>/);
  assert.match(html,/<dt>失败<\/dt><dd>3<\/dd>/);assert.match(html,/结果未知 1 份/);assert.doesNotMatch(html,/999/);
  assert.match(f.$('#inventoryService').textContent,/没有新的合格公共书源 <safe>/);
  assert.match(f.$('#inventoryService').textContent,/重试检查时间/);
  for(const [code,text] of Object.entries({target_reached:'目标已覆盖',schedule_wait:'等待运行时段',budget_wait:'等待每日预算',capacity_wait:'生成并发已满',failure_backoff:'失败',model_wait:'模型绑定',attempt_limit:'尝试上限'})){
    latest={...base,service_state:code,stop_reason:''};await f.refresh();assert.ok(f.$('#inventoryService').textContent.includes(text),code);
  }
  latest={...base,service_state:'future_wait',stop_reason:''};await f.refresh();assert.match(f.$('#inventoryService').textContent,/待核验：future_wait/);
});
test('a status response started before save cannot overwrite the saved configuration',async()=>{
  let resolveRead,reads=0;
  const f=setup(async(p,o)=>o?{...data,plan:{...data.plan,daily_calls:12}}:++reads===1?data:new Promise(resolve=>{resolveRead=resolve;}));await flush();
  const pending=f.refresh();await flush();
  f.fields.daily_calls.value='12';await f.$('#inventoryForm').events.submit({preventDefault(){}});
  resolveRead(data);await pending;
  assert.equal(f.fields.daily_calls.value,12);
});
test('new plans use POST with stable request key on uncertain save and independent model selectors',async()=>{
  const writes=[];let fail=true;
  const f=setup(async(p,o)=>{if(o){writes.push(o);if(fail){fail=false;throw Error('响应丢失');}return {...data,plan:{...data.plan,id:'second',name:o.body.name,revision:1}};}return data;});await flush();
  f.$('#inventoryNew').events.click();f.fields.name.value='独立计划';f.fields.profile_id.value='chosen';f.fields.extraction_profile_id.value='chosen';
  await f.$('#inventoryForm').events.submit({preventDefault(){}});
  await f.$('#inventoryForm').events.submit({preventDefault(){}});
  assert.equal(writes[0].method,'POST');assert.equal(writes[0].body.request_key,writes[1].body.request_key);
  assert.equal(writes[1].body.extraction_profile_id,'chosen');assert.equal(writes[1].body.revision,undefined);
  assert.equal(f.$('#inventoryPlan').value,'second');
});
test('cancelled confirmation sends no paid enable or unknown recovery request',async()=>{
  let writes=0;
  const view={...data,plan:{...data.plan,enabled:true},tasks:[{id:'unknown',owner:'selected-account',status:'uncertain',stage:'extracting',needs_ack:true}]};
  const f=setup(async(p,o)=>{if(o)writes++;return view;});await flush();
  assert.match(f.$('#inventoryTasks').innerHTML,/结果未知/);assert.match(f.$('#inventoryTasks').innerHTML,/核验后恢复/);
  const event={target:{closest:()=>({dataset:{task:'unknown',action:'retry'}})}};
  const cancelled=f.$('#inventoryTasks').events.click(event);await flush();f.confirm(false);await cancelled;assert.equal(writes,0);
  const accepted=f.$('#inventoryTasks').events.click(event);await flush();assert.match(f.dialogs.at(-1).innerHTML,/重复计费/);f.confirm();await accepted;assert.equal(writes,1);
});
test('unknown cancellation preserves budget and ledger without claiming account exclusivity',async()=>{
  let sent;
  const view={...data,plan:{...data.plan,enabled:true},tasks:[{id:'unknown',owner:'selected-account',status:'uncertain',stage:'cancelled',needs_ack:true}]};
  const f=setup(async(p,o)=>{if(o)sent={p,...o};return view;});await flush();
  const pending=f.$('#inventoryTasks').events.click({target:{closest:()=>({dataset:{task:'unknown',action:'cancel'}})}});await flush();
  for(const text of ['可能仍在执行并计费','预算不退','未知账本保留','不会自动重发','全站门禁'])assert.ok(f.dialogs.at(-1).innerHTML.includes(text));
  assert.doesNotMatch(f.dialogs.at(-1).innerHTML,/账号占用/);
  f.confirm();await pending;assert.equal(sent.body.acknowledge_uncertain,true);assert.match(sent.p,/\/tasks\/unknown\/cancel$/);
  assert.match(f.$('#inventoryTasks').innerHTML,/结果未知/);
});
test('polling retains edited revision and renders conflict owner without raw markup',async()=>{
  let latest=data,saved;
  const f=setup(async(p,o)=>{if(o){saved=o;return latest;}return latest;});await flush();
  f.fields.name.value='草稿';f.$('#inventoryForm').events.input();
  latest={...data,plan:{...data.plan,revision:4},conflicts:[{owner:'selected-account',plan_id:'another',plan_name:'<another>',task_id:'old',status:'failed',reason:'须显式取消或恢复'}]};
  await f.refresh();assert.match(f.$('#inventoryConflicts').innerHTML,/&lt;another&gt;/);
  assert.match(f.$('#inventoryConflicts').innerHTML,/plan=another/);
  await f.$('#inventoryForm').events.submit({preventDefault(){}});assert.equal(saved.body.revision,3);
});

const caps={version:1,quotas:true,preflight:true,fragments:true,max_quota_rows:16,unknown_genre:'__unknown__',quota_model:'plan_snapshot',genres:['悬疑','<unsafe>'],can_edit:true};
const report={version:1,can_save:true,can_run:false,plan_revision:3,draft_fingerprint:'a'.repeat(64),summary:{target:20,prepared:2,reserved:1,deficit:17,quota_mode:true},groups:[{group_key:'group',model_key:'fingerprint',model:'<same model>',plan_ids:['default'],genre:'悬疑',target:4,prepared:1,reserved:1,deficit:2}],sources:{available:null,known_candidates:5,legacy_book_lock:1,eligibility:'unknown',reason:'remote_not_scanned'},calls:{min:34,max:68,basis:'new_items_only',conditional:true},cost:null,next_run:{epoch:1792166400,utc_offset:480,window_start:null,window_end:null},issues:[{severity:'warning',code:'schedule_wait',message:'窗口外，稍后运行 <safe>',field:null,group_key:null}]};
const submit=f=>f.$('#inventoryForm').events.submit({preventDefault(){}});
const editQuota=(f,index,field,value)=>f.$('#inventoryForm').events.input({target:{dataset:{quotaIndex:String(index),quotaField:field},value}});

test('recognized owner-based backend saves its old fields and preserves owners/frozen bindings',async()=>{
  const {target_inventory,...plan}=data.plan;let saved;
  const old={...data,scope:'human_ai_inventory_only',plan_mode:'multiple',plan:{...plan,profile_id:'chosen',extraction_profile_id:'other'}};
  const f=setup(async(p,o)=>{if(o)saved=o;return old;});await flush();
  assert.equal(f.$('#inventorySave').disabled,false);assert.equal(f.$('#inventoryCheck').disabled,true);
  assert.equal(f.fields.target_inventory.disabled,true);assert.equal(f.$('#inventoryQuotaAdd').disabled,true);
  f.fields.name.value='只改名字';await submit(f);
  assert.equal(saved.method,'PUT');assert.equal(saved.body.name,'只改名字');assert.equal(saved.body.revision,3);
  for(const key of ['owners','target_inventory','quotas','profile_id','extraction_profile_id'])assert.equal(key in saved.body,false,key);
  assert.match(f.$('#inventoryLegacy').textContent,/原目标账号保持不变/);
});
test('public backend without capabilities can save existing fields, no preflight or quota payload',async()=>{
  const writes=[];const f=setup(async(p,o)=>{if(o)writes.push({p,...o});return {...data,plan:{...data.plan,quotas:[{genre:'悬疑',target:4}]}};});await flush();
  assert.equal(f.$('#inventorySave').disabled,false);assert.equal(f.$('#inventoryQuotaAdd').disabled,true);
  await submit(f);assert.equal(writes.length,1);assert.equal(writes[0].method,'PUT');assert.equal('quotas' in writes[0].body,false);
  assert.equal('profile_id' in writes[0].body,false);assert.equal('extraction_profile_id' in writes[0].body,false);
});
test('quota preview is read-only, uses exact draft, separates unknown costs and reports timezone',async()=>{
  const calls=[];const f=setup(async(p,o)=>{if(o){calls.push({p,...o});return report;}return data;},{capabilities:caps});await flush();
  f.$('#inventoryQuotaAdd').events.click();editQuota(f,0,'genre','悬疑');editQuota(f,0,'target','4');
  await f.$('#inventoryCheck').events.click();
  assert.equal(calls.length,1);assert.match(calls[0].p,/\/preflight$/);assert.equal(calls[0].body.plan_id,'default');
  assert.equal(JSON.stringify(calls[0].body.draft.quotas),'[{"genre":"悬疑","target":4}]');
  assert.equal(calls[0].body.draft.revision,3);assert.equal('request_key' in calls[0].body.draft,false);
  assert.equal('profile_id' in calls[0].body.draft,false);assert.equal('owners' in calls[0].body.draft,false);
  const html=f.$('#inventoryPreviewReport').innerHTML;
  for(const value of ['34～68 次','费用：无法估算','可用 待核验','本地候选 5','历史整书锁定 1','UTC+08:00','&lt;same model&gt;','&lt;safe&gt;'])assert.ok(html.includes(value),value);
  assert.doesNotMatch(html,/费用：0|<unsafe>|<same model>/);
  assert.match(f.$('#inventoryPreviewState').textContent,/可以保存.*不能运行/);
  await f.refresh();assert.equal(f.$('#inventoryPreviewReport').innerHTML,html);
  assert.equal(f.dialogs.length,0);assert.match(f.$('#inventoryGenres').innerHTML,/&lt;unsafe&gt;/);
});
test('temporary window/source/budget warnings allow saving, while quota or revision errors do not',async()=>{
  for(const [canSave,code] of [[true,'schedule_wait'],[true,'budget_wait'],[true,'source_wait'],[false,'quota_overflow'],[false,'revision_conflict']]){
    const writes=[];const f=setup(async(p,o)=>{if(o){writes.push({p,...o});if(p.endsWith('/preflight'))return {...report,can_save:canSave,issues:[{severity:canSave?'warning':'error',code,message:code}]};}return data;},{capabilities:caps});await flush();
    f.fields.daily_calls.value='3';f.$('#inventoryForm').events.input();await submit(f);
    assert.equal(writes.length,canSave?2:1,code);assert.match(writes[0].p,/preflight$/);
    if(canSave){assert.equal(writes[1].method,'PUT');assert.equal('quotas' in writes[1].body,false);}else{assert.equal(f.fields.daily_calls.value,'3');assert.match(f.$('#inventoryStatus').textContent,/尚未保存/);}
    assert.equal(f.dialogs.length,0);assert.equal(f.$('#inventorySave').disabled,false);
  }
});
test('explicit removal clears quotas but an untouched old plan never acquires them',async()=>{
  let saved;const f=setup(async(p,o)=>{if(p.endsWith('/preflight'))return report;if(o)saved=o;return {...data,plan:{...data.plan,quotas:[{genre:'悬疑',target:4}]}};},{capabilities:caps});await flush();
  f.$('#inventoryQuotaRows').events.click({target:{closest:()=>({dataset:{quotaRemove:'0'}})}});await submit(f);
  assert.equal(JSON.stringify(saved.body.quotas),'[]');assert.equal(f.$('#inventoryQuotaAdd').focused,true);
});
test('late preview is ignored after edits, another preview, plan change or leaving',async()=>{
  const resolve=[];const f=setup(async(p,o)=>o?new Promise(r=>resolve.push(r)):data,{capabilities:caps});await flush();
  const first=f.$('#inventoryCheck').events.click();await flush();
  f.fields.name.value='新草稿';f.$('#inventoryForm').events.input();
  const second=f.$('#inventoryCheck').events.click();await flush();
  resolve[1]({...report,issues:[{severity:'warning',message:'new-result'}]});await second;
  resolve[0]({...report,issues:[{severity:'warning',message:'stale-result'}]});await first;
  assert.match(f.$('#inventoryPreviewReport').innerHTML,/new-result/);assert.doesNotMatch(f.$('#inventoryPreviewReport').innerHTML,/stale-result/);
  const last=f.$('#inventoryCheck').events.click();await flush();f.signal.aborted=true;
  const before=f.$('#inventoryPreviewReport').innerHTML;resolve[2](report);await last;assert.equal(f.$('#inventoryPreviewReport').innerHTML,before);
});
test('preview failures and mismatched revisions preserve drafts and never fall through to PUT',async()=>{
  for(const response of [null,{...report,plan_revision:99},{...report,version:2}]){
    let writes=0;const f=setup(async(p,o)=>{if(o){writes++;if(response)return response;throw Error('预检暂时不可用');}return data;},{capabilities:caps});await flush();
    f.fields.name.value='保留我';f.$('#inventoryForm').events.input();await submit(f);
    assert.equal(writes,1);assert.equal(f.fields.name.value,'保留我');assert.equal(f.$('#inventorySave').disabled,false);
    assert.match(f.$('#inventoryPreviewState').textContent,/检查未完成/);
  }
});
test('single-flight saving includes preview and only one paid-enable confirmation',async()=>{
  let resolvePreview;const writes=[];
  const f=setup(async(p,o)=>{if(o){writes.push({p,...o});if(p.endsWith('/preflight'))return new Promise(r=>resolvePreview=r);}return data;},{capabilities:caps});await flush();
  f.fields.enabled.value='yes';const first=submit(f);await flush();await submit(f);assert.equal(writes.length,1);
  resolvePreview(report);await flush();assert.equal(f.dialogs.length,1);await submit(f);assert.equal(f.dialogs.length,1);
  f.confirm(false);await first;assert.equal(writes.length,1);assert.equal(f.$('#inventorySave').disabled,false);
});
test('save does a fresh preview even if earlier manual preview passed, preserves revision through polling',async()=>{
  let latest=data;const writes=[];const f=setup(async(p,o)=>{if(o){writes.push({p,...o});return p.endsWith('/preflight')?report:latest;}return latest;},{capabilities:caps});await flush();
  f.fields.name.value='原始草稿';f.$('#inventoryForm').events.input();await f.$('#inventoryCheck').events.click();
  latest={...data,plan:{...data.plan,revision:5}};await f.refresh();await submit(f);
  assert.equal(writes.length,3);assert.match(writes[1].p,/preflight$/);assert.equal(writes[1].body.draft.revision,3);assert.equal(writes[2].body.revision,3);
});
test('new plan retries use same request key; preflight never receives it',async()=>{
  let fail=true;const writes=[];const f=setup(async(p,o)=>{if(o){writes.push({p,...o});if(p.endsWith('/preflight'))return {...report,plan_revision:null};if(fail){fail=false;throw Error('响应丢失');}}return data;},{capabilities:caps});await flush();
  f.$('#inventoryNew').events.click();await submit(f);await submit(f);
  assert.equal(writes.length,4);assert.equal(writes[0].body.plan_id,null);assert.equal(writes[2].body.plan_id,null);
  for(const i of [0,2]){assert.equal('request_key' in writes[i].body.draft,false);assert.equal('revision' in writes[i].body.draft,false);}
  assert.equal(writes[1].body.request_key,writes[3].body.request_key);assert.ok(writes[1].body.request_key);
});
test('read-only admin cannot preview/add quotas, and stopped plans remain stoppable without preflight',async()=>{
  const writes=[];const f=setup(async(p,o)=>{if(o)writes.push({p,...o});return {...data,can_edit:false};},{capabilities:caps});await flush();
  f.$('#inventoryQuotaAdd').events.click();await f.$('#inventoryCheck').events.click();await submit(f);assert.equal(writes.length,0);
  const g=setup(async(p,o)=>{if(o)writes.push({p,...o});return {...data,plan:{...data.plan,enabled:true}};},{capabilities:caps});await flush();
  const pending=g.$('#inventoryToggle').events.click();await flush();g.confirm();await pending;
  assert.equal(writes.length,1);assert.equal(writes[0].body.enabled,false);assert.equal(writes[0].method,'PUT');
});
test('structural quota edits register leave protection; only success/discard clear it',async()=>{
  let reject=true;const f=setup(async(p,o)=>{if(p.endsWith('/preflight'))return report;if(o&&reject)throw Error('保存失败');return data;},{capabilities:caps});await flush();
  f.$('#inventoryQuotaAdd').events.click();assert.equal(f.leaveSignals(),1);await submit(f);assert.equal(f.cleared(),0);
  reject=false;await submit(f);assert.equal(f.cleared(),1);
  f.$('#inventoryQuotaAdd').events.click();f.$('#inventoryDiscard').events.click();assert.equal(f.cleared(),2);
  assert.match(fs.readFileSync(path.join(__dirname,'../static/human-ai-inventory.html'),'utf8'),/id="inventoryForm" data-unsaved/);
});
test('unsupported capability versions disable new fields, and quota row count is bounded',async()=>{
  let saved;const f=setup(async(p,o)=>{if(o)saved=o;return data;},{capabilities:{...caps,version:2}});await flush();
  assert.equal(f.$('#inventoryCheck').disabled,true);f.$('#inventoryQuotaAdd').events.click();await submit(f);
  assert.equal('quotas' in saved.body,false);assert.equal(saved.method,'PUT');
  let preview;const g=setup(async(p,o)=>{if(o){preview=o;return report;}return data;},{capabilities:caps});await flush();
  for(let i=0;i<18;i++)g.$('#inventoryQuotaAdd').events.click();await g.$('#inventoryCheck').events.click();
  assert.equal(preview.body.draft.quotas.length,16);assert.equal(g.$('#inventoryQuotaAdd').disabled,true);
});
test('unknown calls stay unknown and same display model names do not collapse separate groups',async()=>{
  const f=setup(async(p,o)=>o?{...report,calls:null,groups:[report.groups[0],{...report.groups[0],group_key:'different',genre:'都市',target:8,prepared:0,reserved:1,deficit:7}]}:data,{capabilities:caps});await flush();
  await f.$('#inventoryCheck').events.click();const html=f.$('#inventoryPreviewReport').innerHTML;
  assert.match(html,/预计新增成品调用：无法估算/);assert.match(html,/目标 8 · 已备 0 · 在途 1 · 缺口 7/);
  assert.match(html,/分组 different/);assert.equal((html.match(/class="preflight-group"/g)||[]).length,2);
});

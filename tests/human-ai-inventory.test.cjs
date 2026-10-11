const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../static/human-ai-inventory.js'),'utf8');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function setup(api){
  const nodes={},fields={};
  const $=id=>nodes[id]??={events:{},textContent:'',innerHTML:'',disabled:false,addEventListener(n,f){this.events[n]=f;}};
  $('#inventoryForm').elements={namedItem:k=>fields[k]??={value:''}};
  let refresh,key=0;const signal={aborted:false},dialogs=[];
  const makeNode=()=>({events:{},setAttribute(){},remove(){},addEventListener(n,f){this.events[n]=f;}});
  $('#inventoryForm').parentNode={append:box=>dialogs.push(box)};
  const scopedApi=async(p,o)=>{
    if(p==='/api/admin/model-groups')return {profiles:[{id:'chosen',name:'<Model>',model:'gpt-6-astra',available:true},{id:'other',name:'Other',model:'other-model',available:true}]};
    const out=await api(p,o);return !o&&p==='/api/admin/human-ai/plans'&&!out.plans?{plans:[out],can_edit:out.can_edit,default_plan_id:out.plan.id}:out;
  };
  vm.runInNewContext(script,{URLSearchParams,location:{search:''},crypto:{randomUUID:()=>`key-${++key}`},App:{motion:{openDialog(){}},mount:f=>f({$,api:scopedApi,header(){},sessionReady:Promise.resolve(),signal,document:{createElement:makeNode},on:(node,event,fn)=>node.addEventListener(event,fn),poll:f=>{refresh=f;f();}})},FormData:class{
    get(k){return fields[k]?.value??'';}getAll(k){return k==='owner'?['selected-account']:[];}
  }});
  return {$,fields,refresh:()=>refresh(),signal,confirm:(accepted=true)=>{const box=dialogs.at(-1);box.returnValue=accepted?'confirm':'cancel';box.events.close();},dialogs};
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
test('old backend is read-only and never receives guessed public target fields',async()=>{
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

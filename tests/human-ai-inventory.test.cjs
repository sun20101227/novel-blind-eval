const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../static/human-ai-inventory.js'),'utf8');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function setup(api){
  const nodes={},fields={};
  const $=id=>nodes[id]??={events:{},textContent:'',innerHTML:'',disabled:false,addEventListener(n,f){this.events[n]=f;}};
  $('#inventoryForm').elements={namedItem:k=>fields[k]??={value:''}};
  let refresh;const signal={aborted:false};
  const scopedApi=(p,o)=>p==='/api/admin/model-groups'?Promise.resolve({profiles:[{id:'chosen',name:'<Model>',available:true}]}):api(p,o);
  vm.runInNewContext(script,{App:{mount:f=>f({$,api:scopedApi,header(){},sessionReady:Promise.resolve(),signal,on:(node,event,fn)=>node.addEventListener(event,fn),poll:f=>{refresh=f;f();}})},FormData:class{
    get(k){return fields[k]?.value??'';}getAll(k){return k==='owner'?['selected-account']:[];}
  }});
  return {$,fields,refresh:()=>refresh(),signal};
}
const data={can_edit:true,plan:{enabled:false,owners:['selected-account'],max_pending:3,interval_seconds:30,daily_calls:20,daily_tokens:100000,profile_id:null,schedule:null},accounts:[{participant_id:'selected-account',username:'<private>'}],usage:{calls:0,reserved_tokens:0},inventory:[]};
test('inventory saves explicit audience, typed budgets and optional window',async()=>{
  let saved;const f=setup(async(p,o)=>{if(o)saved={p,...o};return data;});await flush();
  assert.match(f.$('#inventoryAccounts').innerHTML,/&lt;private&gt;/);
  Object.assign(f.fields.enabled,{value:'yes'});
  for(const [k,value] of Object.entries({window:'scheduled',start:'22:00',end:'06:00',utc_offset:'480',weekdays:'0,6'}))f.$('#inventoryForm').elements.namedItem(k).value=value;
  await f.$('#inventoryForm').events.submit({preventDefault(){}});
  assert.equal(saved.method,'PUT');assert.equal(saved.body.enabled,true);
  assert.equal(JSON.stringify(saved.body.owners),'["selected-account"]');
  assert.equal(saved.body.daily_calls,20);assert.equal(saved.body.schedule.utc_offset,480);
  assert.equal(JSON.stringify(saved.body.schedule.weekdays),'[0,6]');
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
test('a status response started before save cannot overwrite the saved configuration',async()=>{
  let resolveRead,reads=0;
  const f=setup(async(p,o)=>o?{...data,plan:{...data.plan,daily_calls:12}}:++reads===1?data:new Promise(resolve=>{resolveRead=resolve;}));await flush();
  const pending=f.refresh();await flush();
  f.fields.daily_calls.value='12';await f.$('#inventoryForm').events.submit({preventDefault(){}});
  resolveRead(data);await pending;
  assert.equal(f.fields.daily_calls.value,12);
});

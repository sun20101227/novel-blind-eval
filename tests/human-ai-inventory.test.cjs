const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../static/human-ai-inventory.js'),'utf8');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function setup(api){
  const nodes={},fields={};
  const $=id=>nodes[id]??={events:{},textContent:'',innerHTML:'',disabled:false,addEventListener(n,f){this.events[n]=f;}};
  $('#inventoryForm').elements={namedItem:k=>fields[k]??={value:''}};
  vm.runInNewContext(script,{App:{mount:f=>f({$,api,header(){},sessionReady:Promise.resolve()})},FormData:class{
    get(k){return fields[k]?.value??'';}getAll(k){return k==='owner'?['selected-account']:[];}
  }});
  return {$,fields};
}
const data={plan:{enabled:false,owners:['selected-account'],max_pending:3,interval_seconds:30,daily_calls:20,daily_tokens:100000,profile_id:null,schedule:null},accounts:[{participant_id:'selected-account',username:'<private>'}],usage:{calls:0,reserved_tokens:0},inventory:[]};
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

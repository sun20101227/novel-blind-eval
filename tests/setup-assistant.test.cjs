const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const script=fs.readFileSync(require('node:path').join(__dirname,'../static/setup-assistant.js'),'utf8');
const esc=t=>String(t??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function harness(responses){
  const nodes={};
  const node=name=>nodes[name]||(nodes[name]={innerHTML:'',hidden:true,value:'',textContent:'',disabled:false,focus(){},insertAdjacentHTML(_,html){this.innerHTML=html+this.innerHTML;},querySelector:s=>node(s)});
  const form=Object.assign(node('[data-quick-form]'),{querySelector:s=>node(s)});
  for(const [key,value] of Object.entries({base_url:'https://relay.example',api_key:'sk-synthetic',model:'',protocol:'openai'}))node(`[name=${key}]`).value=value;
  const root={innerHTML:'',querySelector:s=>s==='[data-quick-form]'?form:node(s)};
  const calls=[];
  const api=async(path,opts)=>{calls.push({path,body:opts&&opts.body});const r=responses.shift();if(r instanceof Error)throw r;return typeof r==='function'?r(opts):r;};
  const context={window:{},esc,FormData:class{constructor(){this.v=Object.fromEntries(['base_url','api_key','model','protocol'].map(k=>[k,node(`[name=${k}]`).value]));}[Symbol.iterator](){return Object.entries(this.v)[Symbol.iterator]();}},Object};
  vm.createContext(context);vm.runInContext(script,context);
  const assistant=new context.window.SetupAssistant(root,api,()=>{},new AbortController().signal,null);
  return {assistant,node,calls};
}
const readiness={features:[{feature:'human_ai',title:'人工 vs AI',ready:false,items:[{key:'library',ok:false,level:'error',message:'公共书库还没有小说<b>',fix:'/uploads'},{key:'model',ok:true,level:'ok',message:'模型测试通过'}]},
  {feature:'automatic',title:'自动生成任务',ready:true,items:[{key:'schedules',ok:true,level:'warning',message:'还没有普通供稿计划',fix:'/jobs'}]}]};
test('readiness lists what is missing with escaped text and fix links',async()=>{
  const h=harness([readiness]);
  await h.assistant.check(false);
  const html=h.node('[data-readiness]').innerHTML;
  assert.match(html,/人工 vs AI · 还不能用/);
  assert.match(html,/公共书库还没有小说&lt;b&gt;/);
  assert.match(html,/<a href="\/uploads">去处理<\/a>/);
  assert.match(html,/自动生成任务 · 可以使用，有提醒/);
  assert.doesNotMatch(html,/href="\/jobs"/,'ok items get no fix link');
});
test('two-stage quick setup reuses saved group and clears the confirmed key before model selection',async()=>{
  const h=harness([{ok:false,needs_model:true,group_id:'g1',catalog:['m1','m2'],steps:[{ok:true,message:'已保存分组'}]},readiness,
    {ok:true,group_id:'g1',profile_id:'p1',steps:[{ok:true,message:'测试通过'}]},readiness,
    {ok:true,group_id:'g1',profile_id:'p1',steps:[]},readiness]);
  await h.assistant.quick();
  assert.equal(h.calls[0].path,'/api/admin/setup/quick');
  assert.equal(h.calls[0].body.api_key,'sk-synthetic');
  assert.match(h.node('[data-quick-steps]').innerHTML,/已获取 2 个模型/);
  assert.match(h.node('#quickCatalog').innerHTML,/value="m2"/);
  assert.equal(h.assistant.groupId,'g1');
  assert.equal(h.node('[name=api_key]').value,'');
  h.node('[name=model]').value='m2';
  await h.assistant.quick();
  const second=h.calls.filter(c=>c.path==='/api/admin/setup/quick')[1].body;
  assert.equal(second.group_id,'g1');
  assert.equal(second.model,'m2');
  assert.equal(second.api_key,undefined);
  assert.equal(h.assistant.groupId,'g1','success does not lose the saved group for retries');
  await h.assistant.quick();
  assert.equal(h.calls.filter(c=>c.path==='/api/admin/setup/quick')[2].body.group_id,'g1');
});
test('second-stage key correction still supplies saved group identity',async()=>{
  const h=harness([{ok:false,group_id:'g1',steps:[{ok:false,message:'测试失败'}]},readiness,
    {ok:false,group_id:'g2',steps:[{ok:false,message:'测试失败'}]},readiness]);
  await h.assistant.quick();
  assert.equal(h.node('[name=api_key]').value,'');
  h.node('[name=api_key]').value='corrected-synthetic';h.node('[name=model]').value='m1';
  await h.assistant.quick();
  const second=h.calls.filter(c=>c.path==='/api/admin/setup/quick')[1].body;
  assert.equal(second.group_id,'g1');
  assert.equal(second.api_key,'corrected-synthetic');
  assert.equal(h.assistant.groupId,'g2','retain a staged replacement returned by the server');
  assert.equal(h.node('[name=api_key]').value,'');
});
test('key entered while awaiting a response is not erased and double submit is ignored',async()=>{
  let finish;const pending=new Promise(resolve=>finish=resolve);
  const h=harness([()=>pending,readiness]);
  const first=h.assistant.quick();
  h.node('[name=api_key]').value='new-draft-key';
  await h.assistant.quick();
  assert.equal(h.calls.length,1);
  finish({ok:true,group_id:'g1',steps:[]});await first;
  assert.equal(h.node('[name=api_key]').value,'new-draft-key');
  assert.equal(h.assistant.groupId,'g1');
  assert.equal(h.node('[data-quick-run]').disabled,false);
});
test('quick setup shows server errors as a failed step',async()=>{
  const h=harness([new Error('请填写 API Key'),readiness]);
  await h.assistant.quick();
  assert.match(h.node('[data-quick-steps]').innerHTML,/✗<\/span> 请填写 API Key/);
  assert.equal(h.node('[name=api_key]').value,'sk-synthetic','unconfirmed credentials remain editable');
});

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
  const root={innerHTML:'',querySelector:s=>s==='[data-quick-form]'?form:node(s)};
  const calls=[];
  const api=async(path,opts)=>{calls.push({path,body:opts&&opts.body});const r=responses.shift();if(r instanceof Error)throw r;return r;};
  const context={window:{},esc,FormData:class{constructor(){this.v={base_url:'https://relay.example',api_key:'sk-synthetic',model:'',protocol:'openai'};}[Symbol.iterator](){return Object.entries(this.v)[Symbol.iterator]();}},Object};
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
test('quick setup sends the key once, then asks for a model when the catalog needs a choice',async()=>{
  const h=harness([{ok:false,needs_model:true,group_id:'g1',catalog:['m1','m2'],steps:[{ok:true,message:'已保存分组'}]},readiness]);
  await h.assistant.quick();
  assert.equal(h.calls[0].path,'/api/admin/setup/quick');
  assert.equal(h.calls[0].body.api_key,'sk-synthetic');
  assert.match(h.node('[data-quick-steps]').innerHTML,/已获取 2 个模型/);
  assert.match(h.node('#quickCatalog').innerHTML,/value="m2"/);
  assert.equal(h.assistant.groupId,'g1');
});
test('quick setup shows server errors as a failed step',async()=>{
  const h=harness([new Error('请填写 API Key'),readiness]);
  await h.assistant.quick();
  assert.match(h.node('[data-quick-steps]').innerHTML,/✗<\/span> 请填写 API Key/);
});

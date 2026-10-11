// Independent two-stage audit. FormData reads node values, including script edits.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/setup-assistant.js'),'utf8');

function harness(){
  const nodes={};
  const node=s=>nodes[s] ||= {value:'',innerHTML:'',textContent:'',hidden:false,disabled:false,
    focus(){},insertAdjacentHTML(){},querySelector:node};
  for(const [name,value] of Object.entries({base_url:'https://synthetic.invalid/v1',api_key:'synthetic',model:'',protocol:'openai'}))node(`[name=${name}]`).value=value;
  const calls=[];
  let completed=0;
  const api=async(url,opts)=>{
    if(!opts)return {features:[]};
    calls.push(JSON.parse(JSON.stringify(opts.body)));
    return calls.length===1 ? {ok:false,needs_model:true,group_id:'saved-group',catalog:['writer'],steps:[]}
      : {ok:true,group_id:'saved-group',profile_id:'saved-profile',steps:[]};
  };
  const context={window:{},esc:String,Object,FormData:class{
    *[Symbol.iterator](){for(const name of ['base_url','api_key','model','protocol'])yield [name,node(`[name=${name}]`).value];}
  }};
  vm.createContext(context);vm.runInContext(source,context);
  const assistant=new context.window.SetupAssistant({querySelector:node},api,()=>{},{aborted:false},()=>{completed++;});
  return {assistant,node,calls,get completed(){return completed;}};
}

test('catalog selection reuses saved group and only reports success after model test',async()=>{
  const h=harness();
  await h.assistant.quick();
  assert.equal(h.calls.length,1);
  assert.equal(h.calls[0].api_key,'synthetic');
  assert.equal(h.completed,0);
  h.node('[name=model]').value='writer';
  await h.assistant.quick();
  assert.equal(h.calls.length,2);
  assert.equal(h.calls[1].group_id,'saved-group');
  assert.equal(h.calls[1].model,'writer');
  assert.equal(h.completed,1);
  assert.equal(h.node('[name=api_key]').value,'');
  assert.equal(h.node('[data-quick-run]').disabled,false);
});

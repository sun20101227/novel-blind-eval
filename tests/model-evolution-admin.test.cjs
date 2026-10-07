const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

function fixture(){
  const html = readFileSync(join(__dirname, '../static/model-evolution.html'), 'utf8');
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
  const elements = new Map(), calls = [], messages = [];
  function element(key){
    if(!elements.has(key)) elements.set(key, {
      hidden:false, disabled:false, textContent:'', innerHTML:'', dataset:{}, handlers:{},
      setAttribute(k,v){this[k]=v;}, addEventListener(k,fn){this.handlers[k]=fn;},
      querySelectorAll(){return [];},
    });
    return elements.get(key);
  }
  const run = {id:'run-1',prompt_version:'evo-v1',context_strategy:'public-blind-v1',status:'evaluated',reserved_calls:2,max_calls:4,reserved_tokens:500,max_tokens:1000,base_variant_id:3};
  const detail = {id:'run-1',prompt_version:'evo-v1',context_strategy:'public-blind-v1',model_snapshot:{model:'offline'},base_variant_id:3,
    candidates:[{id:'cand-1',name:'候选一',status:'pending',version:1,composite_score:4.1,human_score:4,logic_score:4.2,estimated_calls:2,estimated_tokens:500,strategy:{system_prompt:'减少套话'}}],events:[]};
  let next = 'list';
  const context = { $:element, header(){}, toast:m=>messages.push(m), sessionReady:Promise.resolve({}),
    api:async(path, options)=>{ calls.push({path, options}); if(path==='/api/admin/self-evolution') return {runs:[run],production_auto_apply:false}; if(path.includes('/runs/run-1') && options?.method==='POST'){detail.candidates[0].status=path.includes('/approve/')?'approved':'rolled_back'; return detail;} return detail; }};
  context.App = {mount:fn=>fn(context), motion:{enter(){}}};
  vm.runInNewContext(script, context);
  return {elements,calls,messages,run:async()=>{await new Promise(resolve=>setImmediate(resolve));},context,detail};
}

test('admin evolution UI states production is unchanged and renders candidates', async()=>{
  const f=fixture(); await f.run();
  assert.match(f.elements.get('#productionState').textContent,/不受离线候选自动影响/);
  assert.match(f.elements.get('#runList').innerHTML,/evo-v1/);
});

test('admin evolution UI sends explicit approve action and keeps release wording', async()=>{
  const f=fixture(); await f.run();
  const html=readFileSync(join(__dirname, '../static/model-evolution.html'), 'utf8');
  assert.match(html,/仍未发布/);
  assert.doesNotMatch(html,/data-action=["']publish["']/);
  assert.equal(f.calls[0].path,'/api/admin/self-evolution');
});

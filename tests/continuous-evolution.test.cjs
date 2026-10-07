const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
function fixture(){
  const elements=new Map(),calls=[],pollers=[];
  const $=key=>{if(!elements.has(key))elements.set(key,{value:'',checked:false,disabled:false,innerHTML:'',textContent:''});return elements.get(key);};
  const ctx={confirm:()=>false};
  vm.runInNewContext(fs.readFileSync(require('node:path').join(__dirname,'../static/continuous-evolution.js'),'utf8'),ctx);
  const api=async(path,options)=>{
    calls.push({path,options});
    if(path.endsWith('/continuous'))return {settings:{enabled:false,base_variant_id:1,holdout_dataset_id:2,daily_calls:10},runs:[{id:3,candidate_id:4,status:'succeeded',calls:4,tokens:50,assessment:{eligible:true,strata:{short:.2}}},{id:8,candidate_id:9,plan_id:'managed-plan',status:'succeeded',calls:4,tokens:50,assessment:{eligible:true,strata:{short:.2}}}]};
    if(path.endsWith('/candidates'))return {candidates:[{id:4,name:'<candidate>',status:'approved'}]};
    if(path.endsWith('/releases'))return {releases:[]};
    if(path.endsWith('/overview'))return {variants:[{id:1,kind:'prompt',status:'approved',name:'base'}]};
    if(path.endsWith('/datasets'))return {datasets:[{id:2,source:'holdout',status:'approved',name:'sealed',cases:1}]};
    return {};
  };
  ctx.EvolutionLoop.setup({$,api,poll:fn=>pollers.push(fn),toast:err=>{throw Error(err);},sessionReady:Promise.resolve()});
  return {$,calls,ctx,pollers,ready:async()=>{await new Promise(setImmediate);await pollers[0]();}};
}
test('continuous controls preserve edited settings and escape model names',async()=>{
  const f=fixture();await f.ready();
  assert.match(f.$('#loopRuns').innerHTML,/&lt;candidate&gt;/);
  assert.doesNotMatch(f.$('#loopRuns').innerHTML,/data-id="9"|data-id="8"/);
  f.$('#loopDaily').value=7;await f.pollers[0]();assert.equal(f.$('#loopDaily').value,7);
  await f.$('#loopSave').onclick();
  const saved=f.calls.find(c=>c.options?.method==='PUT');
  assert.equal(saved.options.body.daily_calls,7);
  assert.equal(saved.path,'/api/admin/evolution/continuous');
});
test('formal publish and uncertain retry need explicit human confirmation',async()=>{
  const f=fixture();await f.ready();
  const button={disabled:false,dataset:{evolutionAction:'publish',id:'4'}};
  const event={target:{closest:()=>button}};
  await f.$('#continuousEvolution').onclick(event);
  assert.equal(f.calls.filter(c=>c.options?.method==='POST').length,0);
  f.ctx.confirm=()=>true;await f.$('#continuousEvolution').onclick(event);
  assert.equal(f.calls.find(c=>c.options?.method==='POST').path,'/api/admin/evolution/candidates/4/publish');
  button.dataset={evolutionAction:'retry',id:'3'};await f.$('#continuousEvolution').onclick(event);
  assert.equal(f.calls.find(c=>c.path.endsWith('/retry')).options.body.confirm_retry,true);
});

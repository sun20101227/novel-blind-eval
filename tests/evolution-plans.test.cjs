const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function plan(id, candidate) {
  return {id, name:'计划'+id, enabled:true, status:'awaiting_readers',
    spec:{max_cycles:1,min_readers:3}, usage:{calls:8,reserved_tokens:1000},
    cycles:[{candidate_id:candidate,status:'awaiting_readers'}]};
}
function fixture(primary = true, adminKey = false) {
  const elements = new Map(), calls = [], pollers = [], messages = [];
  const $ = key => {
    if (!elements.has(key)) elements.set(key,{value:'',checked:false,disabled:false,innerHTML:'',textContent:''});
    return elements.get(key);
  };
  const f = {$,calls,pollers,messages,plans:[plan('a',11),plan('b',22)],
    evidence:{ready:false,eligible:false,groups:[{case_id:7,independent_readers:0,waiting_reason:'fresh_readers'}]},
    candidate:{status:'draft'}, failCreate:false, failEvidence:false, gate:null};
  let sequence = 0;
  f.ctx = {confirm:()=>false,crypto:{randomUUID:()=>`key-${++sequence}`}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../static/evolution-plans.js'),'utf8'),f.ctx);
  const api = async (url,options) => {
    calls.push({url,options});
    if (options?.method === 'POST' && url.endsWith('/plans')) {
      if (f.failCreate) throw Error('response lost');
      return {id:'a'};
    }
    if (options) return {};
    if (url.endsWith('/plans')) { await f.gate; return {plans:f.plans,limits:{daily_calls:200,daily_tokens:4000000}}; }
    if (url.endsWith('/reader-evidence')) {
      if (f.failEvidence) throw Error('evidence unavailable');
      return f.evidence;
    }
    if (/\/candidates\/\d+$/.test(url)) return f.candidate;
    if (url.endsWith('/overview')) return {variants:[{id:2,name:'base',kind:'prompt',status:'approved'}]};
    if (url.endsWith('/datasets')) return {datasets:[{id:1,name:'model',source:'holdout',status:'approved'},{id:2,name:'reader',source:'holdout',status:'approved'}]};
    throw Error(url);
  };
  f.control = f.ctx.EvolutionPlans.setup({$,api,sessionReady:Promise.resolve({user:{is_primary_admin:primary},admin_api_key:adminKey}),toast:message=>messages.push(message),poll:fn=>pollers.push(fn)});
  f.ready = async () => { await new Promise(setImmediate); await f.control.refresh(); };
  f.submit = () => $('#planForm').onsubmit({preventDefault(){}});
  f.action = (action,id='a') => $('#evolutionPlans').onclick({target:{closest:()=>({disabled:false,dataset:{planAction:action,id}})}});
  f.fill = () => {
    $('#planName').value='new plan'; $('#planBase').value='2';
    $('#planModelHoldout').value='1'; $('#planReaderHoldout').value='2'; $('#planCycles').value='1';
  };
  f.posts = () => calls.filter(c=>c.options?.method==='POST');
  return f;
}

test('new votes and selected cycle are both required, approval and publication remain separate', async () => {
  const f=fixture(); await f.ready();
  assert.match(f.$('#planDetail').innerHTML,/0\/3 位独立读者/);
  assert.match(f.$('#planDetail').innerHTML,/等待双方全部章节的新票/);
  assert.match(f.$('#planDetail').innerHTML,/data-plan-action="approve"[^>]*disabled/);
  f.evidence={ready:true,eligible:true,groups:[{case_id:7,independent_readers:3,ready:true,eligible:true,paired_delta:4}]};
  await f.control.refresh();
  assert.match(f.$('#planDetail').innerHTML,/data-plan-action="approve"[^>]*disabled/);
  f.plans[0].cycles[0].status='selected'; await f.control.refresh();
  assert.doesNotMatch(f.$('#planDetail').innerHTML,/data-plan-action="approve"[^>]*disabled/);
  await f.action('approve'); assert.equal(f.posts().length,0);
  f.ctx.confirm=()=>true; await f.action('approve');
  assert.equal(f.posts()[0].url,'/api/admin/evolution/candidates/11/approve');
  assert.equal(f.posts().some(c=>c.url.endsWith('/publish')),false);
  f.candidate.status='approved'; await f.control.refresh();
  assert.match(f.$('#planDetail').innerHTML,/尚待明确启用/);
  assert.match(f.$('#planDetail').innerHTML,/data-plan-action="publish"/);
  f.ctx.confirm=()=>false; await f.action('publish'); assert.equal(f.posts().length,1);
});

test('only primary admins can submit, pause, retry, approve or publish', async () => {
  const f=fixture(false); await f.ready(); f.fill(); f.ctx.confirm=()=>true;
  f.plans[0].cycles[0].status='selected'; f.evidence.ready=f.evidence.eligible=true;
  f.candidate.status='approved'; await f.control.refresh();
  assert.equal(f.$('#planFields').disabled,true);
  assert.match(f.$('#planPermission').textContent,/只读管理员/);
  assert.match(f.$('#planDetail').innerHTML,/data-plan-action="publish"[^>]*disabled/);
  await f.submit();
  for (const action of ['toggle','retry','approve','publish']) await f.action(action);
  assert.equal(f.calls.filter(c=>c.options).length,0);
  await f.action('inspect','b'); assert.match(f.$('#planDetail').innerHTML,/候选 #22/);
});

test('distinct holdouts and idempotent create retries prevent accidental duplicate plans', async () => {
  const f=fixture(); await f.ready(); f.fill();
  f.$('#planReaderHoldout').value='1'; await f.submit(); assert.equal(f.posts().length,0);
  f.$('#planReaderHoldout').value='2'; f.failCreate=true; await f.submit();
  f.failCreate=false; await f.submit(); await f.submit();
  assert.deepEqual(f.posts().map(c=>c.options.body.request_key),['key-1','key-1','key-2']);
});

test('refresh stays single-flight and rapid submits during a read send only once', async () => {
  const f=fixture(); await f.ready(); f.fill();
  let release; f.gate=new Promise(resolve=>{release=resolve;});
  const before=f.calls.filter(c=>c.url.endsWith('/plans')).length;
  const r1=f.control.refresh(),r2=f.control.refresh();
  const s1=f.submit(),s2=f.submit();
  assert.equal(f.$('#planCreate').disabled,true);
  assert.equal(f.calls.filter(c=>c.url.endsWith('/plans')).length,before+1);
  release(); await Promise.all([r1,r2,s1,s2]);
  assert.equal(f.posts().length,1);
  assert.equal(f.$('#planName').value,'new plan');
});

test('pause targets only one plan and evidence failures remove stale approval controls', async () => {
  const f=fixture(); await f.ready();
  await f.action('toggle','a');
  const writes=f.calls.filter(c=>c.options);
  assert.equal(writes.length,1); assert.equal(writes[0].url,'/api/admin/evolution/plans/a');
  assert.equal(writes[0].options.body.enabled,false); assert.equal(f.plans[1].enabled,true);
  f.failEvidence=true; await f.control.refresh();
  assert.equal(f.$('#planDetail').innerHTML,'');
  assert.match(f.$('#planState').textContent,/evidence unavailable/);
});

test('a proposing cycle without a candidate does not request an invalid candidate endpoint', async () => {
  const f=fixture(); f.plans[0].cycles[0].candidate_id=null; f.plans[0].status='proposing';
  await f.ready();
  assert.match(f.$('#planDetail').innerHTML,/正在提议候选/);
  assert.equal(f.calls.some(c=>c.url.includes('/candidates/')),false);
});

test('validated administrator key enables plan controls without forging a primary user',async()=>{
  const f=fixture(false,true);await f.ready();assert.equal(f.$('#planFields').disabled,false);
  assert.match(f.$('#planPermission').textContent,/已获得管理权限/);
  f.fill();await f.submit();assert.equal(f.posts().length,1);
});

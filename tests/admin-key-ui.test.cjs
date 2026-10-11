const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
function setup(api,{access=null,canManage=()=>true,onRevoke=()=>{}}={}){
  const signal=new AbortController(),nodes=new Map();let copied='';
  const root={querySelector(s){return nodes.get(s)},set innerHTML(html){
    for(const s of ['[data-key-value]','[data-key-reveal]','[data-key-status]','[data-key-generate]'])nodes.set(s,{value:'',hidden:true,textContent:'',focus(){},select(){}});
    this.html=html;
  }};
  const context={window:{},App:{motion:{enter(){}}},esc:s=>s,confirm:()=>true,navigator:{clipboard:{async writeText(v){copied=v}}}};
  vm.runInNewContext(fs.readFileSync(require('node:path').join(__dirname,'../static/admin-key.js'),'utf8'),context);
  const editor=new context.window.AdminKeyEditor(root,api,()=>{},signal.signal,access,onRevoke,canManage);
  editor.render({exists:false});
  const click=kind=>editor.click({target:{closest:()=>({dataset:{[kind]:''},disabled:false})}});
  return {editor,root,signal,click,copied:()=>copied};
}
test('new key is shown once, copied explicitly and cleared on close or page exit',async()=>{
  const key='synthetic-only';const f=setup(async()=>({exists:true,key,masked_key:'masked',created_at:new Date().toISOString()}));
  await f.click('keyGenerate');assert.equal(f.root.querySelector('[data-key-value]').value,key);
  assert.ok(!f.root.html.includes(key));assert.equal(f.copied(),'');
  await f.click('keyCopy');assert.equal(f.copied(),key);
  await f.click('keyClose');assert.equal(f.root.querySelector('[data-key-value]').value,'');
  await f.click('keyGenerate');f.signal.abort();assert.equal(f.root.querySelector('[data-key-value]').value,'');
});
test('double clicks create only one request and late result never reveals a key',async()=>{
  let resolve,calls=0;const f=setup(()=>{calls++;return new Promise(r=>resolve=r)});
  const first=f.click('keyGenerate');await f.click('keyGenerate');assert.equal(calls,1);
  f.signal.abort();resolve({exists:true,key:'late-synthetic-key',masked_key:'masked',created_at:new Date().toISOString()});await first;
  assert.equal(f.root.querySelector('[data-key-value]').value,'');
});

test('read-only administrator cannot generate or revoke even when a click is forced',async()=>{
  let calls=0;const f=setup(async()=>{calls++;return {};},{canManage:()=>false});
  f.editor.render({exists:true,masked_key:'masked',created_at:new Date().toISOString()});
  assert.match(f.root.html,/data-key-generate disabled/);assert.match(f.root.html,/data-key-revoke disabled/);
  await f.click('keyGenerate');await f.click('keyRevoke');assert.equal(calls,0);
});

test('active key rotation continues with replacement; revocation clears access without another failed GET',async()=>{
  const calls=[],state={configured:true,epoch:2};let rotated,cleared=0,revoked=0;
  const access={state:()=>state,rotated:(value,stamp)=>rotated={value,stamp},clear(){state.configured=false;cleared++;}};
  const f=setup(async(url,opts)=>{calls.push({url,opts});return opts.method==='DELETE'?{exists:false}:{exists:true,key:'replacement',created_at:new Date().toISOString()};},{access,onRevoke:()=>revoked++});
  await f.click('keyGenerate');assert.deepEqual(rotated,{value:'replacement',stamp:2});
  await f.click('keyRevoke');assert.equal(cleared,1);assert.equal(revoked,1);assert.equal(calls.length,2);
  assert.equal(f.root.querySelector('[data-key-value]').value,'');
});

test('session-generated key is activated only by explicit use; close preserves no display plaintext',async()=>{
  let used='';const access={state:()=>({configured:false}),rotated(){},configure:async value=>used=value};
  const f=setup(async()=>({exists:true,key:'explicit-synthetic',created_at:new Date().toISOString()}),{access});
  await f.click('keyGenerate');assert.equal(used,'');await f.click('keyUse');assert.equal(used,'explicit-synthetic');
  await f.click('keyClose');assert.equal(f.root.querySelector('[data-key-value]').value,'');
});

test('failed replacement preserves configured key and hides stale one-time plaintext',async()=>{
  let calls=0,rotated=0;const access={state:()=>({configured:true,epoch:1}),rotated(){rotated++;}};
  const f=setup(async()=>{if(calls++)throw Error('save failed');return {exists:true,key:'shown-once',created_at:new Date().toISOString()};},{access});
  await f.click('keyGenerate');await f.click('keyGenerate');assert.equal(rotated,1);
  assert.equal(f.root.querySelector('[data-key-value]').value,'');assert.equal(f.root.querySelector('[data-key-status]').textContent,'save failed');
});

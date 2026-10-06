const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
function setup(api){
  const signal=new AbortController(),nodes=new Map();let copied='';
  const root={querySelector(s){return nodes.get(s)},set innerHTML(html){
    for(const s of ['[data-key-value]','[data-key-reveal]','[data-key-status]','[data-key-generate]'])nodes.set(s,{value:'',hidden:true,textContent:'',focus(){},select(){}});
    this.html=html;
  }};
  const context={window:{},App:{motion:{enter(){}}},esc:s=>s,confirm:()=>true,navigator:{clipboard:{async writeText(v){copied=v}}}};
  vm.runInNewContext(fs.readFileSync(require('node:path').join(__dirname,'../static/admin-key.js'),'utf8'),context);
  const editor=new context.window.AdminKeyEditor(root,api,()=>{},signal.signal);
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

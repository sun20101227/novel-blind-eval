const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
function setup(api){
  const signal=new AbortController(),nodes=new Map();let copied='';
  for(const part of ['value','reveal','info','generate','revoke','status'])nodes.set(`[data-personal-${part}]`,{value:'',hidden:true,textContent:'',disabled:false,focus(){},select(){}});
  const root={querySelector:s=>nodes.get(s)};
  const context={window:{},confirm:()=>true,navigator:{clipboard:{async writeText(v){copied=v}}}};
  vm.runInNewContext(fs.readFileSync(require('node:path').join(__dirname,'../static/user-key.js'),'utf8'),context);
  const editor=new context.window.UserKeyEditor(root,api,()=>{},signal.signal);
  const click=kind=>editor.click({target:{closest:()=>({dataset:{[kind]:''},disabled:false})}});
  return {editor,root,signal,click,copied:()=>copied};
}
test('personal key goes only to the reveal field and clears on close and navigation',async()=>{
  const calls=[], key='nbe_user_synthetic';const f=setup(async(path,opts)=>{calls.push([path,opts?.method]);return {exists:true,key,masked_key:'masked',created_at:new Date().toISOString()}});
  await f.click('personalGenerate');assert.equal(f.root.querySelector('[data-personal-value]').value,key);
  assert.ok(!f.root.querySelector('[data-personal-info]').textContent.includes(key));
  await f.click('personalCopy');assert.equal(f.copied(),key);
  await f.click('personalClose');assert.equal(f.root.querySelector('[data-personal-value]').value,'');
  await f.click('personalGenerate');f.signal.abort();assert.equal(f.root.querySelector('[data-personal-value]').value,'');
  assert.ok(calls.every(([path])=>path.startsWith('/api/user/')));
});
test('personal rotation is single-flight and a late result cannot reveal the credential',async()=>{
  let resolve,calls=0;const f=setup(()=>{calls++;return new Promise(r=>resolve=r)});
  const first=f.click('personalGenerate');await f.click('personalGenerate');assert.equal(calls,1);
  f.signal.abort();resolve({exists:true,key:'late',masked_key:'masked',created_at:new Date().toISOString()});await first;
  assert.equal(f.root.querySelector('[data-personal-value]').value,'');
});

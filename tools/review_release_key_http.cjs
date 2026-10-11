// Real app.js/admin-key.js in a small DOM VM -> actual loopback HTTP handler.
// This supplements browser coverage; it does not claim to test native dialogs.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const readyPath = process.argv[2];
const ready = JSON.parse(fs.readFileSync(readyPath, 'utf8'));
const origin = new URL(ready.url).origin;
assert.equal(new URL(origin).hostname, '127.0.0.1');
const source = fs.readFileSync(path.join(root, 'static/app.js'), 'utf8');
const editorSource = fs.readFileSync(path.join(root, 'static/admin-key.js'), 'utf8');
const requests = [], checks = [];

function fixture() {
  const storage = new Map(), events = {};
  const browserStorage = {getItem:k=>storage.get(k)||null, setItem:(k,v)=>storage.set(k,v), removeItem:k=>storage.delete(k)};
  const context = {URL, URLSearchParams, DOMException, AbortController, setTimeout, clearTimeout, console,
    document:{querySelector:()=>null,querySelectorAll:()=>[],addEventListener(){},createElement:()=>({}),documentElement:{classList:{add(){},remove(){}}}},
    window:{localStorage:browserStorage,sessionStorage:browserStorage,requestAnimationFrame(){},addEventListener:(name,fn)=>events[name]=fn},
    localStorage:browserStorage,sessionStorage:browserStorage,location:new URL(origin+'/settings'),
    fetch:async (url,options)=>{
      const target=new URL(url,origin);assert.equal(target.origin,origin);
      assert.equal(Object.keys(options?.headers||{}).some(k=>k.toLowerCase()==='cookie'),false);
      const response=await fetch(target,options);
      requests.push({path:target.pathname,method:options?.method||'GET',status:response.status,
        key_present:Object.keys(options?.headers||{}).some(k=>k.toLowerCase()==='x-api-key'),cookie_present:false});
      return response;
    }};
  vm.runInNewContext(source.slice(0,source.indexOf('function evaluationSearch'))+
    '\nthis.access=adminAccess;this.request=api;this.ready=sessionReady;this.getSession=()=>sessionState;',context);
  return {context,access:context.access,api:context.request,storage,events};
}

function editor(f) {
  const nodes=new Map(),signal=new AbortController();
  const element={querySelector:s=>nodes.get(s),set innerHTML(value){
    for(const selector of ['[data-key-value]','[data-key-reveal]','[data-key-status]','[data-key-generate]'])
      nodes.set(selector,{value:'',hidden:true,textContent:'',focus(){},select(){}});
  }};
  const context={window:{},App:{motion:{enter(){}}},esc:s=>s,confirm:()=>true,navigator:{clipboard:{writeText:async()=>{}}}};
  vm.runInNewContext(editorSource,context);
  const instance=new context.window.AdminKeyEditor(element,f.api,()=>{},signal.signal,f.access,()=>{},()=>f.access.state().verified);
  instance.render({exists:true,masked_key:'synthetic',created_at:new Date().toISOString()});
  return {instance,signal,click:kind=>instance.click({target:{closest:()=>({dataset:{[kind]:''},disabled:false})}})};
}

(async()=>{
  const f=fixture();await f.context.ready;
  assert.equal(f.context.getSession().user,null);
  await f.access.configure(ready.synthetic_key);
  assert.equal(f.access.state().verified,true);checks.push('key validates without Cookie or reader identity');
  await f.api('/api/admin/model-governance',{method:'PUT',body:{daily_calls:986}});
  assert.equal((await f.api('/api/admin/model-governance')).limits.daily_calls,986);
  checks.push('real budget save/read through app request layer');

  const e=editor(f);await e.click('keyGenerate');
  const replacement=f.access.headers()['X-API-Key'];
  assert.notEqual(replacement,ready.synthetic_key);assert.ok(replacement);
  assert.equal((await f.api('/api/admin/model-governance')).can_manage,true);
  await assert.rejects(f.api('/api/admin/system/admin-api-key',{headers:{'X-API-Key':ready.synthetic_key}}),err=>err.status===401);
  checks.push('actual editor rotation activates replacement; old key returns 401');

  await f.access.validate();f.access.clear();
  assert.equal(f.access.state().configured,false);
  await assert.rejects(f.api('/api/admin/model-governance'),err=>err.status===401);
  assert.equal(requests.at(-1).key_present,false);checks.push('clear removes key; protected read fails without fallback');
  await f.access.configure(replacement);
  const before=requests.length;
  await assert.rejects(f.access.configure('nbe_admin_'+'A'.repeat(43)),err=>err.status===401);
  assert.equal(requests.length,before+1);assert.equal(f.access.state().verified,false);
  checks.push('wrong key sends exactly once and leaves unverified state');
  await f.access.configure(replacement);f.events.pagehide();
  assert.equal(f.access.state().configured,false);assert.equal(f.storage.size,0);
  const fresh=fixture();await fresh.context.ready;assert.equal(fresh.access.state().configured,false);
  checks.push('pagehide and fresh context have no key or persisted credential');

  await f.access.configure(replacement);await e.click('keyRevoke');
  assert.equal(f.access.state().configured,false);
  await assert.rejects(f.api('/api/admin/system/admin-api-key',{headers:{'X-API-Key':replacement}}),err=>err.status===401);
  checks.push('actual editor revoke clears active state and server rejects replacement');
  e.signal.abort();
  const report={passed:checks.length,checks,requests,browser:false,
    scope:'Unmodified frontend credential/editor functions in DOM VM + real loopback HTTP; native confirm is synthetic true'};
  fs.writeFileSync(path.join(path.dirname(readyPath),'key-http.json'),JSON.stringify(report,null,2)+'\n');
  console.log(JSON.stringify({passed:checks.length,checks},null,2));
})().catch(error=>{console.error(error);process.exitCode=1;});

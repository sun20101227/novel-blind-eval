const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/app.js'),'utf8');
const key='nbe_admin_'+'A'.repeat(43), replacement='nbe_admin_'+'B'.repeat(43);
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function fixture({navigation=false,cookieFailure=true}={}){
  const calls=[],storage=new Map(),events={},messages=[],redirects=[],history=[];
  let respond,view,queryCount=0;
  const location=new URL('https://local.test/settings');location.assign=u=>redirects.push(u);location.replace=location.assign;
  const makeView=()=>({append(){},replaceWith(v){view=v;},querySelector:()=>null,querySelectorAll:()=>[]});view=makeView();
  const doc={title:'管理',body:{childNodes:[]},querySelector:s=>s==='main'?{}:s==='meta[name="app-revision"]'?{content:'known'}:null,querySelectorAll:()=>[],cloneNode(){return this;}};
  const browserStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
  const context={URL,URLSearchParams,DOMException,AbortController,setTimeout,clearTimeout,console,
    document:{querySelector:s=>s==='meta[name="app-revision"]'?{content:'known'}:s==='#pageView'?view:null,
      querySelectorAll:()=>[],addEventListener:(name,fn)=>events['doc:'+name]=fn,
      createElement:()=>makeView(),importNode:x=>x,head:{append(){}},documentElement:{classList:{add(){},remove(){}}}},
    window:{localStorage:browserStorage,sessionStorage:browserStorage,requestAnimationFrame(){},addEventListener:(name,fn)=>events[name]=fn,scrollTo(){}},
    localStorage:browserStorage,sessionStorage:browserStorage,location,history:{state:{},replaceState(s,x,url){if(url)history.push(url);},pushState(s,x,url){history.push(url);}},
    DOMParser:class{parseFromString(){return doc;}},
    fetch:async(url,opts)=>{
      calls.push({url,opts});
      if(url==='/api/auth/me')return response(url,cookieFailure?503:200,{user:{role:'admin'},csrf:'cookie-csrf'});
      if(respond){const result=await respond(url,opts);if(result)return result;}
      if(url.startsWith('/api/admin/page')||url==='/settings'||url==='/jobs')return response(url,200,'<main/>','text/html');
      queryCount++;return response(url,200,{exists:true});
    }};
  function response(url,status,data,type='application/json',target=null){return {ok:status===200,status,url:new URL(url,location.href).href,headers:{get:n=>({'Content-Type':type,'X-Page-Target':target}[n]||null)},json:async()=>data,text:async()=>data,blob:async()=>data};}
  vm.runInNewContext(source.slice(0,source.indexOf('function evaluationSearch'))+(navigation?source.slice(source.indexOf('const App = (()=>{')):'')+'\nthis.access=adminAccess;this.request=api;this.getSession=()=>sessionState;'+(navigation?'this.app=App;':''),context);
  // Toast itself needs layout primitives; capture only notices in this VM.
  vm.runInNewContext('toast=(m)=>messages.push(m)',Object.assign(context,{messages}));
  return {context,calls,storage,events,messages,redirects,history,response,access:context.access,api:context.request,app:context.app,setRespond:fn=>respond=fn};
}

test('key-only writes bypass failed session discovery, raw upload retains binary data, reader identity stays separate',async()=>{
  const f=fixture();await f.access.configure(key);const authReads=f.calls.filter(c=>c.url==='/api/auth/me').length;
  for(const url of ['/api/admin/jobs/1/resume','/api/admin/settings','/api/admin/accounts/2']){
    await f.api(url,{method:'PUT',body:{value:1}});
    assert.equal(f.calls.at(-1).opts.headers['X-API-Key'],key);assert.equal(f.calls.at(-1).opts.redirect,'error');
  }
  const bytes=new Uint8Array([0,1,255]);await f.api('/api/admin/ops/upload?name=x',{method:'POST',rawBody:bytes,headers:{'Content-Type':'application/octet-stream'}});
  assert.equal(f.calls.at(-1).opts.body,bytes);assert.equal(f.calls.at(-1).opts.headers['Content-Type'],'application/octet-stream');
  assert.equal(f.calls.filter(c=>c.url==='/api/auth/me').length,authReads);
  assert.equal(f.context.getSession().user,null);assert.equal(f.storage.size,0);
});

test('key cannot escape to reader, automation, resources, cross-origin or ambiguous paths',async()=>{
  const f=fixture();await f.access.configure(key);
  for(const url of ['/api/user/api-key','/api/battle','/api/automation/v1/texts','/static/app.js','/jobs','https://other.test/api/admin/jobs','//other.test/api/admin/jobs','/api/admin/../auth/me','/api/admin/%2e%2e/auth/me','/api/admin/\\other.test']){
    await f.api(url,{headers:{'x-api-key':key}});
    assert.equal(Object.keys(f.calls.at(-1).opts.headers).some(k=>k.toLowerCase()==='x-api-key'),false,url);
  }
});

test('explicit wrong key wins over configured key and cookie; no retry, prompt or login navigation',async()=>{
  const f=fixture({cookieFailure:false});await f.access.configure(key);
  f.setRespond((url)=>f.response(url,401,{error:'invalid key'}));const start=f.calls.length;
  await assert.rejects(f.api('/api/admin/jobs/1/resume',{method:'POST',headers:{'x-api-key':'wrong'}}),e=>e.status===401);
  assert.equal(f.calls.length,start+1);assert.equal(f.calls.at(-1).opts.headers['x-api-key'],'wrong');
  assert.equal(f.calls.at(-1).opts.headers['X-API-Key'],undefined);assert.equal(f.redirects.length,0);
  assert.equal(f.access.state().verified,false);assert.equal(f.access.state().configured,true);
});

test('clear, replacement and pagehide invalidate pending validation/results; fresh tab has no credential',async()=>{
  const f=fixture();let finish;
  f.setRespond(url=>new Promise(r=>finish=()=>r(f.response(url,200,{}))));
  const pending=f.access.configure(key);await tick();f.access.clear();finish();
  await assert.rejects(pending,{name:'AbortError'});assert.equal(f.access.state().configured,false);
  f.setRespond(null);await f.access.configure(key);let complete;
  f.setRespond(url=>url.endsWith('/jobs')?new Promise(r=>complete=()=>r(f.response(url,200,{}))):null);
  const jobs=f.api('/api/admin/jobs');await tick();await f.access.configure(replacement);complete();
  await assert.rejects(jobs,{name:'AbortError'});assert.equal(f.access.headers()['X-API-Key'],replacement);
  f.events.pagehide();assert.equal(f.access.state().configured,false);assert.equal(f.storage.size,0);
  assert.equal(fixture().access.state().configured,false);
});

test('credential rotation only replaces the matching active key',async()=>{
  const f=fixture();await f.access.configure(key);const stamp=f.access.state().epoch;
  f.access.rotated(replacement,stamp);await f.api('/api/admin/settings');assert.equal(f.calls.at(-1).opts.headers['X-API-Key'],replacement);
  f.access.rotated(key,stamp);assert.equal(f.access.headers()['X-API-Key'],replacement);
  f.access.clear();f.access.rotated(key,f.access.state().epoch);assert.equal(f.access.state().configured,false);
});

test('SPA key management loads only protected HTML with canonical paths, preserves query and checks every visit',async()=>{
  const f=fixture({navigation:true});await f.access.configure(key);const start=f.calls.length;
  for(const url of ['/jobs?batch_id=2','/users','/model-evolution','/human-ai-inventory','/jobs?batch_id=2'])assert.equal(await f.app.navigate(url),true);
  const calls=f.calls.slice(start);assert.equal(calls.length,5);
  assert.ok(calls.every(c=>c.url.startsWith('/api/admin/page?path=')&&c.opts.headers['X-API-Key']===key&&c.opts.redirect==='error'));
  assert.equal(calls[0].url,'/api/admin/page?path=%2Fjobs');assert.equal(f.history.at(-1),'/jobs?batch_id=2');assert.equal(f.redirects.length,0);
});

test('revoked key navigation fails without cookie fallback; public settings remains available for clearing',async()=>{
  const f=fixture({navigation:true,cookieFailure:false});await f.access.configure(key);
  f.setRespond(url=>url.startsWith('/api/admin/')?f.response(url,401,{error:'invalid key'}):null);
  await f.app.navigate('/jobs');assert.equal(f.history.length,0);assert.equal(f.redirects.length,0);assert.equal(f.access.state().verified,false);
  assert.equal(await f.app.navigate('/settings#security'),true);assert.equal(f.history.at(-1),'/settings#security');
  assert.equal(f.calls.at(-1).url,'/settings');assert.equal(f.calls.at(-1).opts.headers['X-API-Key'],undefined);
});

test('protected HTML alias preserves target section; normal Cookie navigation still checks session',async()=>{
  const f=fixture({navigation:true});await f.access.configure(key);
  f.setRespond(url=>url.startsWith('/api/admin/page')?f.response(url,200,'<main/>','text/html','/settings#files'):null);
  assert.equal(await f.app.navigate('/operations'),true);assert.equal(f.history.at(-1),'/settings#files');
  f.access.clear();f.setRespond(null);const start=f.calls.length;
  await f.app.navigate('/jobs');assert.ok(f.calls.slice(start).some(c=>c.url==='/api/auth/me'));assert.match(f.messages.at(-1),/无法确认登录状态/);
});

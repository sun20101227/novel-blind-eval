const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const ok=value=>({ok:true,status:200,json:async()=>value,headers:{get:()=>null}});
function fixture({holdAuth=false,authBusy=false}={}){
  const calls=[],timers=new Map();let id=0,authResolve,authCalls=0;
  const storage={getItem:()=>null,removeItem(){}};
  const context={document:{querySelector:()=>null},window:{localStorage:storage,sessionStorage:storage,requestAnimationFrame(){}},localStorage:storage,
    location:{search:'',pathname:'/about'},URLSearchParams,DOMException,AbortController,
    setTimeout(fn,ms){timers.set(++id,{fn,ms});return id;},clearTimeout(id){timers.delete(id);},
    fetch(path,opts){
      if(path==='/api/auth/me'){authCalls++;return holdAuth?new Promise(resolve=>{authResolve=resolve;}):Promise.resolve(authBusy?{...ok({}),ok:false,status:503}:ok({user:null,csrf:'confirmed-csrf'}));}
      return new Promise((resolve,reject)=>{calls.push({path,opts,resolve,reject});opts.signal.addEventListener('abort',()=>reject(new DOMException('aborted','AbortError')),{once:true});});
    }};
  const source=fs.readFileSync(require('node:path').join(__dirname,'../static/app.js'),'utf8');
  vm.runInNewContext(source.slice(0,source.indexOf('function evaluationSearch'))+'\nthis.callApi=api;this.retryAfter=retryAfterMs;this.state=()=>({confirmed:sessionConfirmed,user:sessionState.user});this.accept=acceptSession;',context);
  return {api:context.callApi,calls,timers,retryAfter:context.retryAfter,state:context.state,accept:context.accept,setAuthBusy:value=>authBusy=value,authCalls:()=>authCalls,auth:()=>authResolve(ok({user:null,csrf:''})),timeout(ms){for(const t of [...timers.values()])if(t.ms===ms)t.fn();}};
}
test('simultaneous config reads share a flight, never completed response data',async()=>{
  const f=fixture(),a=f.api('/api/config'),b=f.api('/api/config');await tick();
  assert.equal(f.calls.length,1);f.calls[0].resolve(ok({site_name:'one'}));
  assert.equal((await a).site_name,'one');assert.equal((await b).site_name,'one');
  const c=f.api('/api/config');assert.equal(f.calls.length,2);f.calls[1].resolve(ok({site_name:'changed'}));
  assert.equal((await c).site_name,'changed');assert.equal(f.timers.size,0);
});
test('one cancelled config subscriber does not cancel others; failures allow a fresh call',async()=>{
  const f=fixture(),abort=new AbortController(),a=f.api('/api/config',{signal:abort.signal}),b=f.api('/api/config');
  abort.abort();await assert.rejects(a,{name:'AbortError'});f.calls[0].resolve(ok({site_name:'two'}));await b;
  const failed=f.api('/api/config'),failedToo=f.api('/api/config');
  const assertions=Promise.all([assert.rejects(failed,/网络/),assert.rejects(failedToo,/网络/)]);
  f.calls[1].reject(new TypeError('offline'));await assertions;assert.equal(f.calls.length,2);
  const fresh=f.api('/api/config');f.calls[2].resolve(ok({ok:true}));await fresh;
});
test('private reads, writes and different headers never coalesce',async()=>{
  const f=fixture(),requests=[];
  for(const path of ['/api/admin/jobs','/api/me'])requests.push(f.api(path),f.api(path));
  requests.push(f.api('/api/config',{headers:{'X-Admin-Token':'synthetic-a'}}),f.api('/api/config',{headers:{'X-Admin-Token':'synthetic-b'}}));
  requests.push(f.api('/api/config',{method:'POST',body:{setting:true}}));
  await tick();assert.equal(f.calls.length,7);f.calls.forEach(c=>c.resolve(ok({ok:true})));await Promise.all(requests);
});
test('network failures never replay writes or question-issuing GETs',async()=>{
  const f=fixture();
  for(const [path,method] of [['/api/admin/settings','PUT'],['/api/battle','GET'],['/api/next','GET']]){
    const before=f.calls.length,p=f.api(path,{method,body:method==='PUT'?{value:1}:undefined});await tick();
    f.calls.at(-1).reject(new TypeError('reset'));await assert.rejects(p,method==='PUT'?/结果未确认/:/网络/);assert.equal(f.calls.length,before+1);
  }
});
test('deadline covers slow response body and ignores late completion',async()=>{
  const f=fixture();let finish;
  const p=f.api('/api/results');f.calls[0].resolve({...ok({}),json:()=>new Promise(resolve=>finish=resolve)});await tick();
  f.timeout(15000);await assert.rejects(p,{code:'timeout'});assert.equal(f.calls[0].opts.signal.aborted,true);
  finish({late:true});await tick();assert.equal(f.timers.size,0);
});
test('aborted pages cancel bodies; cancelled writes never start while awaiting CSRF',async()=>{
  const f=fixture({holdAuth:true}),controller=new AbortController();
  const read=f.api('/api/results');assert.equal(f.calls.length,1);f.calls[0].resolve(ok({}));await read;
  const write=f.api('/api/admin/settings',{method:'PUT',signal:controller.signal});controller.abort();f.auth();
  await assert.rejects(write,{name:'AbortError'});assert.equal(f.calls.length,1);
  await assert.rejects(f.api('/api/admin/settings',{method:'POST',signal:controller.signal}),{name:'AbortError'});
  const other=new AbortController(),p=f.api('/api/results',{signal:other.signal});f.calls[1].resolve({...ok({}),json:()=>new Promise(()=>{})});
  await tick();other.abort();await assert.rejects(p,{name:'AbortError'});assert.equal(f.timers.size,0);
});
test('invalid JSON is an error; Retry-After seconds and dates remain available to pollers',async()=>{
  const f=fixture(),p=f.api('/api/results');f.calls[0].resolve({...ok({}),json:async()=>{throw new SyntaxError();}});await assert.rejects(p,{code:'format'});
  const busy=f.api('/api/results');f.calls[1].resolve({ok:false,status:503,json:async()=>({error:'Busy'}),headers:{get:()=> '120'}});
  await assert.rejects(busy,e=>e.status===503&&e.retryAfterMs===120000);assert.equal(f.calls.length,2);
  assert.equal(f.retryAfter(null),0);assert.equal(f.retryAfter('bad'),0);assert.equal(f.retryAfter('0'),0);
  const future=new Date(Date.now()+60000).toUTCString();assert.ok(f.retryAfter(future)>58000);
});
test('503 session lookup remains unconfirmed; a later protected write refreshes auth before sending exactly once',async()=>{
  const f=fixture({authBusy:true});await tick();assert.equal(f.state().confirmed,false);
  await assert.rejects(f.api('/api/admin/settings',{method:'PUT',body:{value:1}}),{status:503});
  assert.equal(f.calls.length,0);f.setAuthBusy(false);
  const login=f.api('/api/admin/settings',{method:'PUT',body:{value:1}});await tick();
  assert.equal(f.calls.length,1);assert.equal(f.calls[0].opts.headers['X-CSRF-Token'],'confirmed-csrf');f.calls[0].resolve(ok({ok:true}));await login;
});
test('login write is sent while the initial session lookup is still slow',async()=>{
  const f=fixture({holdAuth:true});
  const login=f.api('/api/auth/login',{method:'POST',body:{username:'admin',password:'synthetic'}});
  await tick();
  assert.equal(f.calls.length,1);assert.equal(f.calls[0].path,'/api/auth/login');
  assert.equal(f.calls[0].opts.headers['X-CSRF-Token'],'');
  f.calls[0].resolve(ok({ok:true}));await login;
  assert.equal(f.authCalls(),1);
});
test('late initial auth lookup cannot erase a newer confirmed navigation session',async()=>{
  const f=fixture({holdAuth:true});f.accept({user:{username:'new-session'},csrf:'new'});f.auth();await tick();
  assert.equal(f.state().user.username,'new-session');assert.equal(f.state().confirmed,true);
});

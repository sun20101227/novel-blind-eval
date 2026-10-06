const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
function fixture(){
  const calls=[];
  const storage={getItem:()=>null,removeItem(){}};
  const context={document:{querySelector:()=>null},window:{localStorage:storage,sessionStorage:storage,requestAnimationFrame(){}},localStorage:storage,
    location:{search:'',pathname:'/about'},URLSearchParams,DOMException,AbortController,
    fetch(path,opts){
      if(path==='/api/auth/me'&&!opts?.test)return Promise.resolve({ok:true,json:async()=>({user:null,csrf:''})});
      return new Promise((resolve,reject)=>calls.push({path,opts,resolve,reject}));
    }};
  const source=fs.readFileSync(require('node:path').join(__dirname,'../static/app.js'),'utf8');
  vm.runInNewContext(source.slice(0,source.indexOf('function evaluationSearch'))+'\nthis.callApi=api;',context);
  return {api:context.callApi,calls};
}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const ok=value=>({ok:true,json:async()=>value});
test('simultaneous config reads share one request; completed data is never cached',async()=>{
  const f=fixture(),a=f.api('/api/config'),b=f.api('/api/config');await tick();
  assert.equal(f.calls.length,1);f.calls[0].resolve(ok({site_name:'one'}));
  assert.equal((await a).site_name,'one');assert.equal((await b).site_name,'one');
  const c=f.api('/api/config');await tick();assert.equal(f.calls.length,2);
  f.calls[1].resolve(ok({site_name:'changed'}));assert.equal((await c).site_name,'changed');
});
test('leaving one page does not cancel another config subscriber; failures allow fresh retry',async()=>{
  const f=fixture(),abort=new AbortController(),a=f.api('/api/config',{signal:abort.signal}),b=f.api('/api/config');
  await tick();abort.abort();await assert.rejects(a,{name:'AbortError'});
  f.calls[0].resolve(ok({site_name:'two'}));assert.equal((await b).site_name,'two');
  const failed=f.api('/api/config'),failedToo=f.api('/api/config');await tick();
  f.calls[1].reject(new Error('offline'));await assert.rejects(failed,/offline/);await assert.rejects(failedToo,/offline/);
  const fresh=f.api('/api/config');await tick();assert.equal(f.calls.length,3);f.calls[2].resolve(ok({ok:true}));await fresh;
});
test('private reads, writes and explicitly different headers are not coalesced',async()=>{
  const f=fixture(),requests=[];
  for(const path of ['/api/admin/jobs','/api/me']){
    requests.push(f.api(path),f.api(path));
  }
  requests.push(f.api('/api/config',{headers:{'X-Admin-Token':'synthetic-a'}}),f.api('/api/config',{headers:{'X-Admin-Token':'synthetic-b'}}));
  requests.push(f.api('/api/config',{method:'POST',body:{setting:true}}));
  await tick();assert.equal(f.calls.length,7);
  f.calls.forEach(c=>c.resolve(ok({ok:true})));await Promise.all(requests);
});

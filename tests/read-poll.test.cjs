const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function fixture(){
  let time=0,id=0;const timers=new Map(),doc=new EventTarget(),abort=new AbortController();doc.hidden=false;
  const context={document:doc,DOMException,checkActive(signal){if(signal?.aborted)throw new DOMException('aborted','AbortError');},Date:{now:()=>time},Math:{...Math,random:()=>0,min:Math.min,max:Math.max,floor:Math.floor},
    setTimeout(fn,ms){timers.set(++id,{fn,at:time+ms});return id;},clearTimeout(id){timers.delete(id);}};
  const source=fs.readFileSync(require('node:path').join(__dirname,'../static/app.js'),'utf8');
  vm.runInNewContext(source.slice(source.indexOf('function createReadPoll'),source.indexOf('function pollStatus'))+'\nthis.poll=createReadPoll;',context);
  return {doc,abort,timers,create(task,opts={}){return context.poll(task,{...opts,signal:abort.signal,document:doc});},async advance(ms){
    const end=time+ms;
    while(true){const entry=[...timers.entries()].sort((a,b)=>a[1].at-b[1].at)[0];if(!entry||entry[1].at>end)break;time=entry[1].at;timers.delete(entry[0]);entry[1].fn();await tick();}time=end;await tick();
  }};
}
test('manual refresh and many ticks share one flight; next interval starts at completion',async()=>{
  const f=fixture();let calls=0,resolve;const states=[];
  const p=f.create(()=>{calls++;return new Promise(r=>resolve=r);},{onState:s=>states.push(s)});
  await f.advance(0);for(let i=0;i<50;i++)p.refresh();await f.advance(30000);assert.equal(calls,1);
  resolve();await tick();await f.advance(4999);assert.equal(calls,1);await f.advance(1);assert.equal(calls,2);
  f.abort.abort();resolve();await tick();assert.equal(states.length,1);assert.equal(f.timers.size,0);
});
test('server Retry-After is not truncated; successful retry resets backoff',async()=>{
  const f=fixture();let calls=0;const states=[];
  const p=f.create(async()=>{calls++;if(calls===1)throw Object.assign(new Error('Busy'),{retryAfterMs:120000});},{onState:s=>states.push(s)});
  await f.advance(0);assert.equal(calls,1);assert.equal(states[0].nextAt,120000);
  await f.advance(60000);await p.refresh();assert.equal(calls,1);
  await f.advance(59999);assert.equal(calls,1);await f.advance(1);assert.equal(calls,2);
  await f.advance(5000);assert.equal(calls,3);assert.equal(states.at(-1).failures,0);f.abort.abort();
});
test('hidden pages and editing pause reads, abort stops timers, auth errors stop polling',async()=>{
  const f=fixture();let editing=true,calls=0;
  f.create(async()=>{calls++;},{paused:()=>editing});await f.advance(15000);assert.equal(calls,0);
  editing=false;f.doc.hidden=true;await f.advance(10000);assert.equal(calls,0);
  f.doc.hidden=false;f.doc.dispatchEvent(new Event('visibilitychange'));await f.advance(5000);assert.equal(calls,1);
  f.abort.abort();await f.advance(100000);assert.equal(calls,1);assert.equal(f.timers.size,0);
  const g=fixture();let errors=0;g.create(async()=>{errors++;throw Object.assign(new Error('Forbidden'),{status:403});});
  await g.advance(1000000);assert.equal(errors,1);assert.equal(g.timers.size,0);g.abort.abort();
});
test('long running polling keeps one timer, no historical timer accumulation',async()=>{
  const f=fixture();let calls=0;f.create(async()=>{calls++;});await f.advance(5000*1000);
  assert.equal(calls,1001);assert.equal(f.timers.size,1);f.abort.abort();assert.equal(f.timers.size,0);
});

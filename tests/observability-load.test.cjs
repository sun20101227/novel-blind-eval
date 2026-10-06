const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const tick=()=>new Promise(resolve=>setImmediate(resolve));

function fixture(){
  let time=0,id=0;const timers=new Map(),doc=new EventTarget(),abort=new AbortController();doc.hidden=false;
  const context={document:doc,DOMException,checkActive(signal){if(signal?.aborted)throw new DOMException('aborted','AbortError');},Date:{now:()=>time},Math:{...Math,random:()=>0,min:Math.min,max:Math.max,floor:Math.floor},
    setTimeout(fn,ms){timers.set(++id,{fn,at:time+ms});return id;},clearTimeout(id){timers.delete(id);}};
  const source=fs.readFileSync(require('node:path').join(__dirname,'../static/app.js'),'utf8');
  vm.runInNewContext(source.slice(source.indexOf('function createReadPoll'),source.indexOf('function pollStatus'))+'\nthis.poll=createReadPoll;',context);
  return {abort,timers,create(task,opts={}){return context.poll(task,{...opts,signal:abort.signal,document:doc});},async advance(ms){
    const end=time+ms;
    while(true){const entry=[...timers.entries()].sort((a,b)=>a[1].at-b[1].at)[0];if(!entry||entry[1].at>end)break;time=entry[1].at;timers.delete(entry[0]);entry[1].fn();await tick();}
    time=end;await tick();
  }};
}

test('many dashboard pollers stay single-flight and cancel without timer tail',async()=>{
  const f=fixture(),pending=[];
  const pollers=Array.from({length:6},()=>f.create(()=>new Promise(resolve=>pending.push(resolve)),{interval:5000}));
  await f.advance(0);
  for(let i=0;i<200;i++)for(const poll of pollers)poll.refresh();
  assert.equal(pending.length,6);
  for(const resolve of pending.splice(0))resolve();
  await tick();
  await f.advance(4999);assert.equal(pending.length,0);
  await f.advance(1);assert.equal(pending.length,6);
  f.abort.abort();await tick();
  assert.equal(f.timers.size,0);
  for(const resolve of pending)resolve();
  await tick();assert.equal(f.timers.size,0);
});

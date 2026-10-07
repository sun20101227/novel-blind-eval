const test=require('node:test'), assert=require('node:assert/strict'), fs=require('node:fs'), vm=require('node:vm');
test('slow jobs refresh stays single-flight and late replies cannot update a departed page',async()=>{
  const controller=new AbortController(),pending=[];let interval,writes=0,flight;
  const node={addEventListener(){},append(){},before(){},after(){},querySelectorAll(){return []},set innerHTML(v){writes++},textContent:''};
  const dialog={open:false,setAttribute(){}};
  const context={location:{pathname:'/jobs'},esc:v=>v,App:{motion:{patch:(el,html)=>{el.innerHTML=html}},mount(fn){fn({
    $:s=>s==='#studioSummary'?null:node, api:path=>new Promise(resolve=>pending.push({path,resolve})),
    document:{hidden:false,createElement(){return dialog}},header(){},on(){},pollStatus(){},poll(task){interval=()=>{if(controller.signal.aborted)return;if(!flight)flight=Promise.resolve().then(task).finally(()=>flight=null);return flight;};interval();return {refresh:interval};},toast(){},signal:controller.signal
  });}}};
  vm.runInNewContext(fs.readFileSync(require('node:path').join(__dirname,'../static/supply.js'),'utf8'),context);
  for(let i=0;i<10;i++)interval();await new Promise(resolve=>setImmediate(resolve));assert.equal(pending.length,2);
  controller.abort();for(const p of pending)p.resolve(p.path.endsWith('/jobs')?{jobs:[]}:{schedules:[],runs:[]});
  await new Promise(resolve=>setImmediate(resolve));assert.equal(writes,0);interval();assert.equal(pending.length,2);
});
test('jobs render as soon as their endpoint completes while schedules are slow',async()=>{
  const controller=new AbortController(),pending=[];let interval,writes=0;
  const nodes=new Map(),node=()=>({addEventListener(){},append(){},before(){},after(){},querySelectorAll(){return []},set innerHTML(v){writes++},textContent:''});
  const dialog={open:false,setAttribute(){}};
  const context={location:{pathname:'/jobs'},esc:v=>v,App:{motion:{patch:(el,html)=>{el.innerHTML=html}},mount(fn){fn({
    $:s=>{if(!nodes.has(s))nodes.set(s,node());return s==='#studioSummary'?null:nodes.get(s);},
    api:path=>new Promise(resolve=>pending.push({path,resolve})),document:{hidden:false,createElement(){return dialog}},header(){},on(){},pollStatus(){},poll(task){interval=()=>task();interval();return {refresh:interval};},toast(){},signal:controller.signal
  });}}};
  vm.runInNewContext(fs.readFileSync(require('node:path').join(__dirname,'../static/supply.js'),'utf8'),context);
  await new Promise(resolve=>setImmediate(resolve));
  const jobs=pending.find(p=>p.path.endsWith('/jobs')),schedule=pending.find(p=>p.path.endsWith('/generation-schedules'));
  jobs.resolve({jobs:[]});await new Promise(resolve=>setImmediate(resolve));
  assert.ok(writes>0,'job status should render without waiting for schedules');
  schedule.resolve({schedules:[],runs:[]});controller.abort();
});

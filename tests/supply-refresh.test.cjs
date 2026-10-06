const test=require('node:test'), assert=require('node:assert/strict'), fs=require('node:fs'), vm=require('node:vm');
test('slow jobs refresh stays single-flight and late replies cannot update a departed page',async()=>{
  const controller=new AbortController(),pending=[];let interval,writes=0,flight;
  const node={addEventListener(){},append(){},before(){},after(){},querySelectorAll(){return []},set innerHTML(v){writes++},textContent:''};
  const dialog={open:false,setAttribute(){}};
  const context={location:{pathname:'/jobs'},esc:v=>v,App:{mount(fn){fn({
    $:s=>s==='#studioSummary'?null:node, api:path=>new Promise(resolve=>pending.push({path,resolve})),
    document:{hidden:false,createElement(){return dialog}},header(){},on(){},pollStatus(){},poll(task){interval=()=>{if(controller.signal.aborted)return;if(!flight)flight=Promise.resolve().then(task).finally(()=>flight=null);return flight;};interval();return {refresh:interval};},toast(){},signal:controller.signal
  });}}};
  vm.runInNewContext(fs.readFileSync(require('node:path').join(__dirname,'../static/supply.js'),'utf8'),context);
  for(let i=0;i<10;i++)interval();await new Promise(resolve=>setImmediate(resolve));assert.equal(pending.length,3);
  controller.abort();for(const p of pending)p.resolve(p.path.endsWith('/jobs')?{jobs:[]}:{schedules:[],runs:[]});
  await new Promise(resolve=>setImmediate(resolve));assert.equal(writes,0);interval();assert.equal(pending.length,3);
});

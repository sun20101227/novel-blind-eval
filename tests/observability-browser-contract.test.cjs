const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=path.resolve(__dirname,'..');
const read=name=>fs.readFileSync(path.join(root,name),'utf8');

test('task monitoring DOM contract renders limits, events, versions and escaped values',async()=>{
  const nodes=new Map(),main={append(){},addEventListener(){},querySelectorAll(){return []}};
  const node=()=>({innerHTML:'',textContent:'',hidden:false,before(){},after(){},addEventListener(){},querySelectorAll(){return []}});
  const get=s=>{if(s==='#studioSummary')return null;if(!nodes.has(s))nodes.set(s,node());return nodes.get(s);};
  const task={jobs:[{id:7,status:'paused',scheme_name:'方案 <x>',model:'model-a',model_version:'m-1',prompt_version:'p-1',done:1,total:2,failed:1,calls:2,tokens:80,message:'本轮已暂停',events:[{timestamp:'2026-10-07T00:00:00Z',operation:'<event>',stage:'draft',error_id:'e1'}],steps:[]}],limits:{paused:true,background_max_jobs:2,background_queue_limit:8,llm_concurrency:3,background_max_tokens:2000000,background:{active:0,workers:2}}};
  const context={location:{pathname:'/jobs'},esc:value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
    App:{motion:{patch:(el,html)=>{el.innerHTML=html},openDialog(){},closeDialog(){}},mount(fn){fn({$:(s)=>s==='[data-studio]'?main:get(s),api:async p=>p.endsWith('/jobs')?task:{schedules:[],runs:[]},document:{createElement:()=>({open:false,dataset:{},setAttribute(){},querySelector(){},className:'',append(){}})},header(){},poll(task){Promise.resolve().then(task);return {refresh:()=>Promise.resolve().then(task)}},pollStatus(){},toast(){},signal:new AbortController().signal,on(){}})}}};
  vm.runInNewContext(read('static/supply.js'),context);
  await new Promise(resolve=>setImmediate(resolve));
  assert.match(get('#orchestrationLimits').textContent,/后台任务已暂停/);
  const html=get('#jobs').innerHTML;
  assert.match(html,/模型版本 m-1/);assert.match(html,/提示词版本 p-1/);assert.match(html,/最近事件/);assert.match(html,/&lt;event&gt;/);assert.doesNotMatch(html,/<event>/);assert.doesNotMatch(html,/<x>/);
});

test('download monitoring DOM contract keeps status actions and escaping hooks',()=>{
  const html=read('static/settings.html'),source=read('static/settings.js');
  for(const id of ['downloadBadge','downloadCheck','downloadUrls','downloadRights','downloadSubmit','downloadRefresh','downloadCounts','downloadTasks','downloadPreview'])assert.match(html,new RegExp(`id="${id}"`));
  assert.match(source,/downloadPoll=poll\(loadDownloadStatus/);assert.match(source,/data-download-action="cancel"/);assert.match(source,/data-download-action="retry"/);assert.match(source,/esc\(t\.title\)/);assert.match(source,/downloadPreview/);assert.match(source,/data-download-import/);assert.match(source,/import_file=/);
});

test('blind-test DOM contract exposes mode choice, vote, skip and reveal transitions',()=>{
  const html=read('static/arena.html');
  for(const marker of ['data-mode="standard"','data-mode="human_ai"','id="start"','id="votes"','id="submit"','id="skip"','id="skipMenu"','id="revealBox"','id="nextBtn"'])assert.match(html,new RegExp(marker.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')));
  assert.match(html,/\/api\/battle/);assert.match(html,/\/api\/human-ai/);assert.match(html,/data-reason/);assert.match(html,/aria-live/);
});

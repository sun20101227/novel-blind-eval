const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
function fixture(){
  let adapter,sequence=0;
  const ctx={crypto:{randomUUID:()=>`request-${++sequence}`}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../static/automatic-tasks.js'),'utf8'),ctx);
  const render=ctx.AutomaticTasks;
  ctx.AutomaticTasks={mount:(c,a)=>{adapter=a;return a;}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../static/long-tasks.js'),'utf8'),ctx);
  ctx.LongTasks.setup({$:()=>({})});
  return {adapter,render,view:ctx.LongTasks};
}
const values={name:'计划甲',source_mode:'model',topic:'',task:'接着写',profile_id:'profile-a',strategy:'rolling_summary',split:'training',turns:3,max_runs:2,context_limit:8000,output_tokens:2000,max_calls:8,max_tokens:200000,daily_calls:20,daily_tokens:500000,interval_seconds:3600,schedule_type:'interval'};

test('new task retry reuses request key; distinct configurations get distinct keys',async()=>{
  const f=fixture(),calls=[];
  const api=async(p,o)=>{calls.push({p,o});if(calls.length===1)throw Error('response lost');return {id:'one'};};
  await assert.rejects(f.adapter.save(api,null,values,true),/response lost/);
  await f.adapter.save(api,null,values,true);
  assert.equal(calls[0].o.body.request_key,calls[1].o.body.request_key);
  await f.adapter.save(api,null,{...values,name:'计划乙'},false);
  assert.notEqual(calls[1].o.body.request_key,calls[2].o.body.request_key);
  assert.equal(calls[2].o.body.enabled,false);
  assert.equal(calls[2].p,'/api/admin/long-context/tasks');
});

test('editing whitelists spec and never resubmits server model snapshots',async()=>{
  const f=fixture();let request;
  await f.adapter.save(async(p,o)=>{request={p,o};},{id:'task-2',spec:{...values,model_snapshot:{model:'server-only'},internal:'private'}},values,false);
  assert.equal(request.p,'/api/admin/long-context/tasks/task-2');
  assert.equal(request.o.method,'PUT');
  assert.equal(request.o.body.spec.model_snapshot,undefined);
  assert.equal(request.o.body.spec.internal,undefined);
  assert.equal(request.o.body.request_key,undefined);
});

test('sources and overnight window follow backend contract without hidden source leakage',()=>{
  const f=fixture();
  const model=f.view.payload({...values,source:'stale source'},null,true);
  assert.equal(model.spec.source,'');assert.equal(model.spec.topic,'');
  const library=f.view.payload({...values,source_mode:'public_library',topic:'stale topic',source:'stale source'},null,true);
  assert.equal(library.spec.topic,'');assert.equal(library.spec.source,'');
  const manual=f.view.payload({...values,source_mode:'manual',source:'前文',schedule_type:'window',start:'22:00',end:'06:00',utc_offset:8,weekdays:'0,6'},null,false);
  assert.equal(manual.spec.source,'前文');assert.equal(manual.spec.schedule.utc_offset,480);
  assert.deepEqual(Array.from(manual.spec.schedule.weekdays),[0,6]);
  assert.throws(()=>f.view.payload({...values,schedule_type:'window',weekdays:'7'},null,false),/0–6/);
});

test('multiple named rows preserve IDs, escape errors and disable editing an unfinished run',async()=>{
  const f=fixture(),rows=['a','b'].map(id=>({id,name:`任务 ${id}<script>`,status:'running',enabled:true,spec:values,error:'<provider-error>',progress:{run_id:1,completed_turns:1,turns:3,runs:1}}));
  const html=rows.map(r=>f.render.rowHTML(f.view.present(r))).join('');
  assert.match(html,/data-task-toggle="a"/);assert.match(html,/data-task-toggle="b"/);
  assert.match(html,/data-task-edit="a" disabled/);assert.doesNotMatch(html,/<script>|<provider-error>/);
  assert.match(html,/&lt;provider-error&gt;/);
  let write;await f.adapter.toggle(async(p,o)=>{write={p,o};},rows[1],false);
  assert.equal(write.p,'/api/admin/long-context/tasks/b');
  assert.equal(JSON.stringify(write.o.body),'{"enabled":false}');
});

test('both pages share one lifecycle and ordinary plans retain an explicit add entry',()=>{
  const jobs=fs.readFileSync(path.join(__dirname,'../static/jobs.html'),'utf8');
  const long=fs.readFileSync(path.join(__dirname,'../static/long-context.html'),'utf8');
  assert.match(jobs,/data-auto-open>新增供稿计划/);
  assert.ok(jobs.indexOf('long-tasks.js')<jobs.indexOf('supply.js'));
  assert.ok(long.indexOf('long-tasks.js')<long.indexOf('App.mount'));
  assert.match(long,/LongTasks.setup\(ctx\)/);
  const script=fs.readFileSync(path.join(__dirname,'../static/long-tasks.js'),'utf8');
  assert.doesNotMatch(script,/App\.mount\(/);
});
test('task rows expose actionable state, explicit retry acknowledgement and administrator reading',async()=>{
  const f=fixture(), row={id:'task-1',name:'测试',enabled:true,status:'needs_review',spec:values,error_code:'uncertain',progress:{run_id:1,completed_turns:1,turns:3},execution:{state:'failed',phase:'chapter',current_chapter:2,reason:'结果未知',action:'核对后重试',can_retry:true,requires_acknowledgement:true}};
  const item=f.view.present(row), html=f.render.rowHTML(item);
  assert.match(html,/失败待处理/);assert.match(html,/续写第 2 章/);assert.match(html,/uncertain/);
  assert.match(html,/data-task-retry="task-1"/);assert.match(html,/\/long-context\?task=task-1#task-content/);
  assert.equal(item.requiresAcknowledgement,true);
  let body;await f.adapter.retry(async(p,o)=>{body=o.body;},row,false);
  assert.equal(body.acknowledge_uncertain,false);
  await f.adapter.retry(async(p,o)=>{body=o.body;},row,true);
  assert.equal(body.acknowledge_uncertain,true);
});
test('model memory and automatic reader review survive editing with bounded policy',async()=>{
  const f=fixture();
  const spec={...values,strategy:'model_summary',memory_profile_id:'memory-model',memory_output_tokens:500,review_policy:{enabled:true,strategy:'full',scope:'both',minimum_readers:4,max_pending:2}};
  const fields=await f.adapter.fields({name:'模型记忆',spec},async()=>({profiles:[{id:'memory-model',name:'摘要模型'}]}));
  const edited=Object.fromEntries(fields.map(x=>[x.key,x.value]));
  const body=f.view.payload(edited,{spec},true);
  assert.equal(body.spec.memory_profile_id,'memory-model');
  assert.equal(body.spec.memory_output_tokens,500);
  assert.equal(JSON.stringify(body.spec.review_policy),JSON.stringify(spec.review_policy));
  assert.throws(()=>f.view.payload({...edited,review_strategy:'model_summary'},null,true),/策略/);
  assert.equal(f.view.payload({...edited,review_enabled:'no'},null,true).spec.review_policy,null);
});

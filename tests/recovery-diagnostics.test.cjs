const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(require('node:path').join(__dirname,'../static/recovery-diagnostics.js'),'utf8');
function harness(){
  const nodes=new Map(),events=new Map(),calls=[],polls=[],controller=new AbortController();
  const node=s=>{if(!nodes.has(s))nodes.set(s,{value:'',open:false,disabled:false,textContent:'',innerHTML:''});return nodes.get(s);};
  const host={innerHTML:'',querySelector:node};
  const context={window:{},crypto:{randomUUID:()=> 'synthetic-request'},URLSearchParams,Date,Blob,URL,confirm:()=>true};
  vm.runInNewContext(source,context);
  const ui=context.window.RecoveryDiagnostics.mount({$:()=>host,document:{createElement:()=>({click(){}})},signal:controller.signal,
    api:(path,opts)=>new Promise((resolve,reject)=>calls.push({path,opts,resolve,reject})),
    on:(target,event,fn)=>events.set(target===host?'click':'toggle',fn),poll:(task,options)=>{const p={task,options,refresh:()=>Promise.resolve()};polls.push(p);return p;},pollStatus(){}});
  const click=async selector=>{const b=node(selector);b.matches=s=>s===selector;b.dataset={confirmJob:'7'};await events.get('click')({target:{closest:()=>b}});};
  return {ui,nodes,node,calls,polls,controller,click,context};
}
test('recovery repeated clicks send one write and ignore late replies after navigation',async()=>{
  const h=harness(),first=h.ui.start();h.ui.start();assert.equal(h.calls.length,1);
  assert.equal(h.calls[0].opts.method,'POST');h.controller.abort();
  h.calls[0].resolve({id:'batch',status:'checking',items:[],checks:[]});await first;
  assert.equal(h.node('[data-recovery-results]').innerHTML,'');
});
test('uncertain retry is explicit and rendered provider-looking text is escaped',async()=>{
  const h=harness();h.ui.show({id:'done',status:'finished',items:[{job_id:7,status:'skipped',diagnostics:{category:'uncertain',summary:'<script>bad</script>',action:'confirm'}}],checks:[]});
  const html=h.node('[data-recovery-results]').innerHTML;assert.ok(html.includes('&lt;script&gt;'));assert.ok(!html.includes('<script>'));
  h.context.confirm=()=>false;await h.click('[data-confirm-job]');assert.equal(h.calls.length,0);
  h.context.confirm=()=>true;const pending=h.click('[data-confirm-job]');assert.equal(h.calls.length,1);
  assert.equal(h.calls[0].opts.body.confirm_retry,true);assert.deepEqual(Array.from(h.calls[0].opts.body.job_ids),[7]);
  h.calls[0].resolve({id:'retry',status:'checking',items:[],checks:[]});await pending;
});
test('checkpoint audit renders versions and lengths without snapshot payload',async()=>{
  const h=harness(),html=h.ui.render({id:9,diagnostics:[],checkpoints:[{run_id:'run-1',status:'paused',model_version:'g:p:1:2',prompt_version:'abc123',created_at:'2026-10-07T00:00:00Z',context:{bible:{effective_chars:80,limit_chars:80},context:{effective_chars:80,limit_chars:80},beats:{effective_chars:20,limit_chars:80}}}]});
  assert.ok(html.includes('g:p:1:2'));assert.ok(html.includes('abc123'));assert.ok(html.includes('80/80'));assert.ok(!html.includes('system_prompt'));assert.ok(!html.includes('private'));
});
test('logs are closed by default, can pause, and advance a cursor instead of redownloading',async()=>{
  const h=harness(),p=h.polls[1];assert.equal(p.options.paused(),true);h.node('[data-runtime-logs]').open=true;
  assert.equal(p.options.paused(),false);await h.click('[data-log-pause]');assert.equal(p.options.paused(),true);
  await h.click('[data-log-pause]');assert.equal(p.options.paused(),false);
  let pending=p.task();assert.ok(!h.calls[0].path.includes('after='));h.calls[0].resolve({entries:[{operation:'test',summary:'OK'}],next_cursor:51,has_more:true});await pending;
  pending=p.task();assert.ok(h.calls[1].path.includes('after=51'));h.calls[1].resolve({entries:[],next_cursor:52,has_more:false});await pending;
  assert.equal(h.node('[data-log-more]').disabled,true);
});
test('a failed recovery write is not replayed and leaves an actionable status',async()=>{
  const h=harness(),pending=h.ui.start();h.calls[0].reject(new Error('timeout'));await pending;
  assert.equal(h.calls.length,1);assert.match(h.node('[data-recovery-status]').textContent,/不会自动重发/);
});

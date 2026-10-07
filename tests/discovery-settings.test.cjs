const {test}=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const vm=require('node:vm');

function fixture(){
  const script=readFileSync(require('node:path').join(__dirname,'../static/settings.js'),'utf8');
  const nodes=new Map();
  const $=selector=>{if(!nodes.has(selector))nodes.set(selector,{dataset:{},value:'',textContent:'',checked:false});return nodes.get(selector);};
  let input, change, uuid=0, next={configured:true,enabled:true,counts:{},items:[],discovery:{sources:[{id:'hot',name:'saved',category:'old',revision:1}]}};
  const calls=[];
  const ctx={$,document:{activeElement:null},crypto:{randomUUID:()=>`fixture-${++uuid}`},esc:x=>String(x),on:(node,event,fn)=>{if(event==='input')input=fn;if(event==='change')change=fn;},
    App:{saved(){},motion:{patch(node,html){node.innerHTML=html;}}},adminApi:async(path,opts)=>{calls.push({path,opts});return typeof next==='function'?next(path,opts):next;}};
  vm.createContext(ctx);
  vm.runInContext(script.slice(script.indexOf("const downloadRoot="),script.indexOf('const downloadPoll=')),ctx);
  vm.runInContext('const downloadPoll={refresh:()=>loadDownloadStatus()};',ctx);
  return {$,ctx,input,change,calls,set(value){next=value;}};
}

test('discovery polling keeps unsaved edits even after focus moves',async()=>{
  const f=fixture();await f.ctx.loadDownloadStatus();
  assert.equal(f.$('#downloadSourceCategory').value,'old');
  f.$('#downloadSourceCategory').value='edited';f.input();
  await f.ctx.loadDownloadStatus();
  assert.equal(f.$('#downloadSourceCategory').value,'edited');
});

test('health does not claim a configured ranking is live; discovery failures are visible',async()=>{
  const f=fixture();
  f.set({ready:true,allowed_hosts:[],discovery:{state:'configured'}});
  await f.ctx.downloadClick({id:'downloadCheck',dataset:{}});
  assert.match(f.$('#downloadConnection').textContent,/尚未验证上游/);
  for(const state of ['error','paused','busy','storage_unavailable']){
    f.set({state,error_code:'discovery_auth',configured:true,counts:{},items:[],discovery:{sources:[]}});
    await f.ctx.downloadClick({id:'downloadDiscoveryRun',dataset:{}});
    assert.doesNotMatch(f.$('#downloadNotice').textContent,/本次发现 0/);
    if(state==='error')assert.match(f.$('#downloadNotice').textContent,/discovery_auth/);
  }
});

test('native ranking results explicitly remain discovery only',async()=>{
  const f=fixture();
  f.set({state:'discovery_only',discovered:1,queued:0,items:[{title:'公开书单',url:'https://fanqienovel.com/page/123'}],counts:{},discovery:{sources:[]}});
  await f.ctx.downloadClick({id:'downloadDiscoveryRun',dataset:{}});
  assert.match(f.$('#downloadNotice').textContent,/未排队、未入库/);
  assert.match(f.$('#downloadNotice').textContent,/fanqienovel.com/);
});

test('saving one source uses its own route and keeps loaded revision during polling',async()=>{
  const f=fixture();await f.ctx.loadDownloadStatus();
  f.$('#downloadSourceName').value='edited';f.input();
  const newer={id:'hot',name:'server edit',revision:2};
  f.set({configured:true,counts:{},items:[],discovery:{sources:[newer,{id:'second',name:'other'}]}});
  await f.ctx.loadDownloadStatus();
  await f.ctx.downloadClick({id:'downloadDiscoverySave',dataset:{}});
  const call=f.calls.find(c=>c.opts?.method==='PUT');
  assert.equal(call.path,'/api/admin/system/downloads/discovery/sources/hot');
  assert.equal(call.opts.body.name,'edited');assert.equal(call.opts.body.revision,1);
  assert.equal(call.opts.body.sources,undefined);
});

test('conflicts preserve inputs and selecting a different source requires saving or discard',async()=>{
  const f=fixture();await f.ctx.loadDownloadStatus();
  f.$('#downloadSourceName').value='unsaved';f.input();
  f.$('#downloadSourceSelect').value='second';f.change();
  assert.equal(f.$('#downloadSourceSelect').value,'hot');
  f.set(()=>{throw Error('来源已被修改，请刷新后重试');});
  await f.ctx.downloadClick({id:'downloadDiscoverySave',dataset:{}});
  assert.equal(f.$('#downloadSourceName').value,'unsaved');
  assert.match(f.$('#downloadNotice').textContent,/已被修改/);
});

test('copy retry after lost response reuses the same target ID',async()=>{
  const f=fixture();await f.ctx.loadDownloadStatus();
  f.set(()=>{throw Error('response lost');});
  await f.ctx.downloadClick({id:'downloadSourceCopy',dataset:{}});
  await f.ctx.downloadClick({id:'downloadSourceCopy',dataset:{}});
  const copies=f.calls.filter(c=>c.path.endsWith('/copy'));
  assert.equal(copies.length,2);assert.equal(copies[0].opts.body.id,copies[1].opts.body.id);
});

test('new source draft survives polls and reports separate discovery and import success',async()=>{
  const f=fixture();await f.ctx.loadDownloadStatus();
  f.$('#downloadSourceName').focus=()=>{};
  await f.ctx.downloadClick({id:'downloadSourceNew',dataset:{}});
  const id=f.$('#downloadSourceId').value;
  await f.ctx.loadDownloadStatus();
  assert.equal(f.$('#downloadSourceId').value,id);assert.match(id,/^source-/);
  assert.equal(f.$('#downloadSourceEnabled').checked,false);
  await f.ctx.downloadClick({id:'downloadSourceDiscard',dataset:{}});
  f.$('#downloadSourceSelect').value='hot';f.change();
  assert.match(f.$('#downloadDiscoveryStatus').textContent,/最近发现成功/);
  assert.match(f.$('#downloadDiscoveryStatus').textContent,/最近入库/);
});

test('pending original offers verification instead of another download',async()=>{
  const f=fixture();
  f.set({configured:true,enabled:true,counts:{},discovery:{sources:[]},items:[
    {id:'pending',title:'等待保存',url:'https://books.example/1',status:'interrupted',original_recovery:{retained:true,state:'intent',checks:1}}
  ]});
  await f.ctx.loadDownloadStatus();
  const html=f.$('#downloadTasks').innerHTML;
  assert.match(html,/data-download-action="reconcile"/);
  assert.match(html,/正文暂存于当前进程/);
  assert.doesNotMatch(html,/data-download-action="(?:retry|resume)"/);
  await f.ctx.downloadClick({dataset:{downloadAction:'reconcile',id:'pending'}});
  assert.ok(f.calls.some(c=>c.path==='/api/admin/system/downloads/pending/reconcile'&&c.opts.method==='POST'));
});

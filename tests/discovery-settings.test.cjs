const {test}=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const vm=require('node:vm');

function fixture(){
  const script=readFileSync(require('node:path').join(__dirname,'../static/settings.js'),'utf8');
  const nodes=new Map();
  const $=selector=>{if(!nodes.has(selector))nodes.set(selector,{dataset:{},value:'',textContent:'',checked:false});return nodes.get(selector);};
  let input, next={configured:true,enabled:true,counts:{},items:[],discovery:{sources:[{id:'hot',name:'saved',category:'old'}]}};
  const ctx={$,document:{activeElement:null},esc:x=>x,on:(node,event,fn)=>{if(event==='input')input=fn;},
    App:{saved(){},motion:{patch(){}}},adminApi:async()=>next};
  vm.createContext(ctx);
  vm.runInContext(script.slice(script.indexOf("const downloadRoot="),script.indexOf('const downloadPoll=')),ctx);
  vm.runInContext('const downloadPoll={refresh:()=>loadDownloadStatus()};',ctx);
  return {$,ctx,input,set(value){next=value;}};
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

const {test}=require('node:test');
const assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../static/automatic-tasks.js'),'utf8');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function fixture(){
  const nodes=[],writes=[],polls=[];
  const node=()=>({events:{},children:[],open:false,innerHTML:'',textContent:'',dataset:{},disabled:false,
    setAttribute(){},append(x){this.children.push(x);},remove(){this.removed=true;},
    querySelector(key){return this.parts??={},this.parts[key]??=node();},querySelectorAll(){return [];}});
  const root=node(),document={createElement(){const n=node();nodes.push(n);return n;}};
  const adapter={selector:'root',title:'任务',description:'描述',notice:'说明',enableWarning:'启用可能收费',
    fields:async()=>[],present:x=>x,load:async()=>[{id:'one',name:'任务一',enabled:true,state:'失败',facts:[],canRetry:true,requiresAcknowledgement:true}],
    save:async(...args)=>{writes.push(['save',...args]);},retry:async(...args)=>{writes.push(['retry',...args]);}};
  const ctx={$:()=>root,api(){},document,on:(el,k,fn)=>{el.events[k]=fn;},poll:f=>{polls.push(f);return f();},sessionReady:Promise.resolve()};
  const sandbox={App:{saved(){},motion:{patch:(el,html)=>el.innerHTML=html,openDialog:d=>d.open=true,closeDialog:d=>d.open=false}}};
  vm.runInNewContext(script,sandbox);
  const mounted=sandbox.AutomaticTasks.mount(ctx,adapter);
  return {nodes,writes,root,mounted,answer(value){const d=nodes.at(-1);d.returnValue=value;d.open=false;d.events.close();}};
}
test('paid task save only sends after explicit in-page confirmation; cancelling sends nothing',async()=>{
  const f=fixture();await flush();await f.mounted.open(null);
  const editor=f.nodes[0].querySelector('[data-task-editor]');
  const submit=()=>editor.events.submit({preventDefault(){},submitter:{value:'enable'}});
  let pending=submit();await flush();assert.equal(f.writes.length,0);
  assert.match(f.nodes.at(-1).innerHTML,/启用可能收费/);f.answer('cancel');await pending;
  assert.equal(f.writes.length,0);
  pending=submit();await flush();f.answer('confirm');await pending;
  assert.equal(f.writes.length,1);assert.equal(f.writes[0].at(-1),true);
});
test('unknown retry requires its own explicit acknowledgement and carries it to API',async()=>{
  const f=fixture();await flush();
  const button={disabled:false,dataset:{taskRetry:'one'},hasAttribute:()=>false};
  const click=()=>f.root.events.click({target:{closest:()=>button}});
  let pending=click();await flush();assert.equal(f.writes.length,0);
  assert.match(f.nodes.at(-1).innerHTML,/重复计费/);f.answer('cancel');await pending;
  assert.equal(f.writes.length,0);
  pending=click();await flush();f.answer('confirm');await pending;
  assert.equal(f.writes.length,1);assert.equal(f.writes[0][0],'retry');assert.equal(f.writes[0].at(-1),true);
});

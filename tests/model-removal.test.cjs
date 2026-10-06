const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const path=require('node:path');

function fixture(api){
  const nodes=new Map(),saved=[];let closed=0,opened=0,loaded=0;
  const node=s=>{if(!nodes.has(s))nodes.set(s,{textContent:'',innerHTML:'',isConnected:true,focus(){},closest(){return null;}});return nodes.get(s);};
  const dialog={querySelector:node};
  const root={isConnected:true,addEventListener(){},querySelector:s=>s==='[data-remove-dialog]'?dialog:node(s)};
  const context={window:{},esc:s=>String(s??'').replaceAll('<','&lt;'),App:{saved:f=>saved.push(f),motion:{openDialog(){opened++;},async closeDialog(){closed++;}}}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../static/model-services.js'),'utf8'),context);
  const editor=new context.window.ModelServicesEditor(root,api);
  editor.load=async()=>{loaded++;};
  const click=d=>editor.click({target:{closest:()=>({dataset:d,disabled:false,closest:()=>null})}});
  return {editor,node,root,saved,click,closed:()=>closed,opened:()=>opened,loaded:()=>loaded};
}
const impact={kind:'group',id:'group-a',name:'A',profiles:[{id:'model-a'}],routes:['generation'],schemes:2,confirmation:'confirmed-revision'};

test('deleted or unavailable defaults remain explicit instead of silently selecting another model',()=>{
  const f=fixture();f.editor.data={groups:[{id:'b',name:'B'}],profiles:[{id:'b',name:'Working',group_id:'b',available:true},{id:'a',name:'Paused',enabled:true,available:false}]};
  const removed=f.editor.options('deleted-id');assert.match(removed,/value="deleted-id" selected disabled/);assert.doesNotMatch(removed,/value="b" selected/);
  assert.match(f.editor.options('a'),/Paused · 不可用/);
});

test('deletion previews impact without mutation and a double confirmation sends one request',async()=>{
  const calls=[];let complete;
  const f=fixture(async(p,o)=>{calls.push([p,o]);if(!o)return impact;return new Promise(resolve=>complete=resolve);});
  await f.editor.removePreview('group','group-a');
  assert.equal(calls.length,1);assert.equal(f.opened(),1);assert.match(f.node('[data-remove-content]').innerHTML,/生成默认模型/);
  const form=f.root.querySelector('[data-group-form="group-a"]'),unrelated={isConnected:true};
  f.editor.dirtyForms.add(form);f.editor.dirtyForms.add(unrelated);
  const first=f.click({confirmRemove:''});await f.click({confirmRemove:''});
  assert.equal(calls.length,2);assert.equal(calls[1][1].method,'DELETE');assert.equal(calls[1][1].body.confirmation,impact.confirmation);
  complete({ok:true});await first;
  assert.equal(f.closed(),1);assert.equal(f.loaded(),1);assert.deepEqual(f.saved,[form]);assert.ok(f.editor.dirtyForms.has(unrelated));
});

test('failed deletion keeps the dialog open and preserves unsaved data',async()=>{
  const f=fixture(async(p,o)=>{if(!o)return impact;throw Error('云盘保存失败');});
  await f.editor.removePreview('group','group-a');await f.click({confirmRemove:''});
  assert.equal(f.closed(),0);assert.equal(f.loaded(),0);assert.deepEqual(f.saved,[]);
  assert.equal(f.node('[data-remove-message]').textContent,'云盘保存失败');assert.equal(f.editor.removalBusy,false);
});

test('late deletion preview cannot replace a more recently selected target',async()=>{
  let first;const f=fixture(p=>p.includes('/a/')?new Promise(resolve=>first=resolve):Promise.resolve({...impact,id:'b',name:'B'}));
  const pending=f.editor.removePreview('group','a');await f.editor.removePreview('group','b');first({...impact,id:'a'});await pending;
  assert.equal(f.editor.removal.id,'b');assert.equal(f.opened(),1);
});

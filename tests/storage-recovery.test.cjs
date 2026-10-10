const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const script=fs.readFileSync(require('node:path').join(__dirname,'../static/settings.js'),'utf8');
function harness(){
  const nodes=new Map(), calls=[];let click, resolve;
  const $=s=>{if(!nodes.has(s))nodes.set(s,{dataset:{},textContent:'',hidden:false});return nodes.get(s);};
  const context={$,signal:new AbortController().signal,document:{addEventListener:(event,fn)=>{click=fn;}},Date,current:{storage:{backend:'drive',ready:false}},
    adminApi:(path,options)=>{calls.push({path,options});return new Promise(r=>{resolve=r;});},load:async()=>{assert.fail('cancel must not refill edited forms');},toast:message=>{assert.fail(message);}};
  vm.createContext(context);
  vm.runInContext(script.slice(script.indexOf('function renderStorage('),script.indexOf('async function load(){')),context);
  vm.runInContext(script.slice(script.indexOf('document.addEventListener("click",async e=>{'),script.indexOf('$("#adminToken").addEventListener')),context);
  return {$,context,calls,resolve:()=>resolve({ok:true,recovery:{state:'paused'}}),click:()=>click({target:{closest:()=>button}})};
}
const button={id:'cancelStorageRecovery',dataset:{},disabled:false,closest:()=>null,classList:{contains:()=>false}};
test('storage recovery renders safe status, attempts and manual action without refilling inputs',()=>{
  const h=harness();h.$('#googleClientSecret').value='unsaved input';
  h.context.renderStorage({backend:'drive',ready:false,recovery:{state:'waiting',attempts:2,maximum:5,next_retry_at:1000,last_error:'<private markup>'}});
  assert.match(h.$('#storageRecovery').textContent,/2\/5/);
  assert.match(h.$('#storageRecovery').textContent,/下次检查/);
  assert.match(h.$('#storageRecovery').textContent,/<private markup>/);
  assert.equal(h.$('#cancelStorageRecovery').hidden,false);
  h.context.renderStorage({backend:'drive',ready:false,recovery:{state:'needs_authorization'}});
  assert.match(h.$('#storageRecovery').textContent,/重新授权/);
  assert.equal(h.$('#cancelStorageRecovery').hidden,true);
  assert.equal(h.$('#googleClientSecret').value,'unsaved input');
});
test('cancel sends one control write while pending and restores the button',async()=>{
  const h=harness(), pending=h.click();await h.click();
  assert.equal(h.calls.length,1);
  assert.equal(h.calls[0].path,'/api/admin/system/recovery/cancel');
  assert.equal(h.calls[0].options.method,'POST');
  assert.deepEqual(Object.keys(h.calls[0].options.body),[]);
  assert.equal(button.disabled,true);h.resolve();await pending;
  assert.equal(button.disabled,false);
  assert.match(h.$('#storageRecovery').textContent,/已暂停/);
});

const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),vm=require('node:vm');
function fixture(api,answer=true){
  const fields=new Map(),field=name=>{if(!fields.has(name))fields.set(name,{value:'',textContent:'',disabled:false});return fields.get(name);};
  const root={innerHTML:'',querySelector:q=>field(q.match(/data-governance-([^\]]+)/)?.[1]||'form')};
  const signal={aborted:false};let saved=0;
  const ctx={window:{},esc:String,confirm:()=>answer,App:{saved:()=>saved++,motion:{patch:(r,v)=>{r.html=v;}}}};
  vm.runInNewContext(fs.readFileSync(require('node:path').join(__dirname,'../static/model-governance.js'),'utf8'),ctx);
  return {editor:new ctx.window.ModelGovernanceEditor(root,api,()=>{},signal),field,signal,saved:()=>saved};
}
const status=()=>({day:'2026-10-07',used:{calls:2,tokens:200},limits:{daily_calls:100,daily_tokens:10000,paused:false},calls:[],can_manage:true});
test('refresh preserves edited budget fields and renders only returned summary',async()=>{
  const f=fixture(async()=>status());await f.editor.load();
  f.field('calls').value='77';f.editor.dirty=true;await f.editor.load();
  assert.equal(f.field('calls').value,'77');assert.match(f.field('summary').textContent,/2 \/ 100/);
  f.signal.aborted=true;f.field('summary').textContent='unchanged';await f.editor.load();assert.equal(f.field('summary').textContent,'unchanged');
});
test('unknown acknowledgement only sends after explicit confirmation',async()=>{
  const calls=[];const f=fixture(async(p,o)=>{calls.push({p,o});return status();},false);
  const b={dataset:{governanceAck:'request'},disabled:false};await f.editor.click({target:{closest:()=>b}});
  assert.equal(calls.length,0);assert.equal(b.disabled,false);
  const yes=fixture(async(p,o)=>{calls.push({p,o});return status();});await yes.editor.click({target:{closest:()=>b}});
  assert.equal(calls[0].p,'/api/admin/model-governance/request/acknowledge');
  assert.equal(calls[0].o.body.acknowledge_uncertain,true);
});
test('invalid limits never send; valid save clears dirty state',async()=>{
  const calls=[];const f=fixture(async(p,o)=>{calls.push({p,o});return status();});
  const b={dataset:{governanceSave:''},disabled:false};f.field('calls').value='0';f.field('tokens').value='1000';
  await f.editor.click({target:{closest:()=>b}});assert.equal(calls.length,0);
  f.field('calls').value='3';f.editor.dirty=true;await f.editor.click({target:{closest:()=>b}});
  assert.equal(calls[0].o.body.daily_calls,3);assert.equal(f.editor.dirty,false);assert.equal(f.saved(),1);
});

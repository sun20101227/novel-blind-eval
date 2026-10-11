const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const script=fs.readFileSync(require('node:path').join(__dirname,'../static/settings.js'),'utf8');
function harness(){
  const nodes=new Map();
  const $=s=>{if(!nodes.has(s))nodes.set(s,{dataset:{},textContent:'',hidden:true});return nodes.get(s);};
  const context={$,Date,Math};
  vm.createContext(context);
  vm.runInContext(script.slice(script.indexOf('const mib='),script.indexOf('async function load(){')),context);
  return {$,context};
}
test('health summary shows capacity, save latency, jobs, budget and recent error numbers as text',()=>{
  const h=harness();
  h.context.renderHealth({storage:{ready:true,active_tasks:2,capacity:{bytes:100*1024*1024,limit_bytes:128*1024*1024,ratio:0.78,level:'danger'},
    commits:{count:40,p50_ms:300,p95_ms:900,max_ms:1500,failures:1}},
    business:{running_jobs:3,budget:{day:'2026-10-11',used:{calls:12,tokens:3400},daily_calls:1000,daily_tokens:10000000,paused:false}},
    errors:{count:1,latest:[{timestamp:'2026-10-11T00:00:00Z',operation:'drive.commit',error_id:'abc123',summary:'<b>x</b>'}]}});
  const text=h.$('#healthStatus').textContent;
  assert.equal(h.$('#healthSummary').hidden,false);
  assert.equal(h.$('#healthSummary').dataset.level,'danger');
  assert.match(text,/100\.0 MiB \/ 128\.0 MiB（78%）/);
  assert.match(text,/接近上限/);
  assert.match(text,/95% 900 ms/);
  assert.match(text,/未确认 1 次/);
  assert.match(text,/运行中的生成任务：3 · 后台任务：2/);
  assert.match(text,/调用 12 \/ 1000/);
  assert.match(text,/编号 abc123/);
  assert.match(text,/<b>x<\/b>/);            // 写入 textContent，不当作 HTML
});
test('health summary degrades when business data cannot be read and hides without data',()=>{
  const h=harness();
  h.context.renderHealth({storage:{ready:true,commits:{count:0,failures:0}},business:null,business_error:'云盘快照正忙，请稍后重试',errors:{count:0,latest:[]}});
  const text=h.$('#healthStatus').textContent;
  assert.match(text,/尚无保存/);
  assert.match(text,/任务与预算：云盘快照正忙/);
  assert.match(text,/最近一小时错误：无/);
  h.context.renderHealth(undefined);
  assert.equal(h.$('#healthSummary').hidden,true);
});

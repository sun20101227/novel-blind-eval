const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/app.js'),'utf8');

function apiHarness(status=200){
  const calls=[];let sessionReads=0;
  const context={URLSearchParams,sessionConfirmed:false,sessionState:{csrf:''},
    location:{search:'',pathname:'/settings'},checkActive(){},accessToken:()=>'',
    READ_TIMEOUT_MS:15,WRITE_TIMEOUT_MS:120,retryAfterMs:()=>0,
    refreshSession:async()=>{sessionReads++;throw Error('session service unavailable');},
    fetchDecoded:async(url,opts)=>{calls.push({url,opts});return {response:{ok:status===200,status,headers:{get:()=>null}},data:status===200?{ok:true}:{error:'invalid key'}};},
  };
  vm.runInNewContext(source.slice(source.indexOf('async function requestApi'),
    source.indexOf('// Only use for read-only status endpoints:'))+'\nthis.request=requestApi;',context);
  return {request:context.request,calls,get sessionReads(){return sessionReads;}};
}

test('explicit administrator key reaches all protected writes while cookie discovery is unavailable',async()=>{
  const h=apiHarness();
  for(const url of ['/api/admin/jobs/1/resume','/api/admin/long-context/runs/1/retry',
    '/api/admin/human-ai/tasks/audit/retry','/api/admin/automation/texts/audit/retry',
    '/api/admin/evolution/runs/1/retry','/api/admin/model-governance',
    '/api/admin/settings','/api/admin/model-groups','/api/admin/accounts/2',
    '/api/admin/system/reconnect','/api/admin/system/downloads/check','/api/admin/system/update/install']){
    await h.request(url,{method:'POST',body:{confirm:true},headers:{'X-API-Key':'nbe_admin_synthetic','Idempotency-Key':'audit'}});
    assert.equal(h.calls.at(-1).opts.headers['X-API-Key'],'nbe_admin_synthetic');
    assert.equal(h.calls.at(-1).opts.headers['Idempotency-Key'],'audit');
  }
  assert.equal(h.sessionReads,0);
});

test('explicit invalid key response is surfaced once without cookie fallback or automatic write retry',async()=>{
  const h=apiHarness(401);
  await assert.rejects(h.request('/api/admin/settings',{method:'PUT',body:{},headers:{'X-API-Key':'nbe_admin_invalid'}}),e=>e.status===401);
  assert.equal(h.calls.length,1);
  assert.equal(h.sessionReads,0);
});

test('ordinary cookie write still requires session discovery',async()=>{
  const h=apiHarness();
  await assert.rejects(h.request('/api/admin/settings',{method:'PUT',body:{}}),/session service unavailable/);
  assert.equal(h.sessionReads,1);
  assert.equal(h.calls.length,0);
});

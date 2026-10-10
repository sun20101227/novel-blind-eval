const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const settle = () => new Promise(resolve => setImmediate(resolve));
const source = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
function elements() {
  const map = new Map();
  const $ = selector => {
    if(!map.has(selector))map.set(selector,{value:'',innerHTML:'',textContent:'',disabled:false,hidden:false,open:false,
      querySelector:sub=>$(selector+' '+sub),showModal(){this.open=true;},close(){this.open=false;},focus(){},reportValidity(){return true;}});
    return map.get(selector);
  };
  return $;
}
const user = {id:2,username:'Reader<&',email:'reader@example.test',role:'reader',disabled:0,verified:1,revision:7,
  active_sessions:2,must_change_password:0,created_at:'synthetic',reset_email_available:true,
  actions:['disabled','role','reset_password','force_password','revoke_sessions']};
async function management(apiOverride) {
  const $=elements(), calls=[], signal={aborted:false}, callbacks=[];
  const context={$ ,signal,header(){},setTimeout(fn){callbacks.push(fn);},on(target,event,fn){target[event]=fn;},
    async api(url, options={}) {
      calls.push({url,...options});
      if(apiOverride){const result=apiOverride(url,options);if(result!==undefined)return result;}
      if(options.method==='PUT')return {ok:true,changed:true};
      if(url.includes('/audit'))return {events:[],total:0,page:1,page_size:25};
      if(url==='/api/admin/accounts/2')return {user:{...user}};
      return {users:[{...user}],total:51,page:1,page_size:25};
    }};
  vm.runInNewContext(source('user-management.js'),{URLSearchParams,App:{mount:fn=>fn(context)}});
  await settle();return {$,calls,signal,callbacks};
}
async function detail(f) {
  f.$('#directoryRows').onclick({target:{closest:()=>({dataset:{detail:'2'}})}});
  await settle();
}
function choose(f,action) {
  f.$('#accountDetailActions').onclick({target:{closest:()=>({dataset:{action},textContent:'synthetic action'})}});
}
test('full-directory search and pagination use server query, with escaped account cells',async()=>{
  const f=await management();
  assert.match(f.$('#directoryRows').innerHTML,/Reader&lt;&amp;/);
  f.$('#directoryQuery').value='outside 500'; f.$('#directoryRole').value='reader'; f.$('#directoryState').value='disabled';
  f.$('#directorySearch').onsubmit({preventDefault(){}});await settle();
  const url=f.calls.at(-1).url;
  assert.match(url,/q=outside\+500/);assert.match(url,/role=reader/);assert.match(url,/state=disabled/);
  f.$('#directoryNext').onclick();await settle();assert.match(f.calls.at(-1).url,/page=2/);
});
test('confirmation is required and mutation carries only action, value, revision and confirmation',async()=>{
  const f=await management();await detail(f);choose(f,'role');
  assert.equal(f.$('#accountConfirm').open,true);assert.equal(f.calls.filter(c=>c.method==='PUT').length,0);
  f.$('#accountCancel').onclick();await f.$('#accountCommit').onclick();assert.equal(f.calls.filter(c=>c.method==='PUT').length,0);
  choose(f,'role');await f.$('#accountCommit').onclick();
  const body=f.calls.find(c=>c.method==='PUT').body;
  assert.deepEqual(JSON.parse(JSON.stringify(body)),{action:'role',value:'admin',revision:7,confirm:true});
});
test('protected account has no actions and cannot synthesize reset through UI',async()=>{
  const f=await management(url=>url==='/api/admin/accounts/2'?{user:{...user,is_primary_admin:true,actions:[]}}:undefined);
  await detail(f);choose(f,'reset_password');await f.$('#accountCommit').onclick();
  assert.equal(f.$('#accountDetailActions').innerHTML,'');assert.equal(f.calls.filter(c=>c.method==='PUT').length,0);
});
test('a conflict refreshes details but never retries the mutation',async()=>{
  const f=await management((url,options)=>{if(options.method==='PUT')throw new Error('账户状态已变化');});
  await detail(f);choose(f,'disabled');await f.$('#accountCommit').onclick();
  assert.equal(f.calls.filter(c=>c.method==='PUT').length,1);
  assert.match(f.$('#accountDetailStatus').textContent,/未确认.*账户状态已变化/);
  assert.ok(f.calls.filter(c=>c.url==='/api/admin/accounts/2').length>=2);
});
test('manual reset receipt is displayed once, cleared on close, and not revived by refresh',async()=>{
  const f=await management((url,options)=>options.method==='PUT'?{ok:true,reset_url:'https://example.test/reset-password#token=synthetic'}:undefined);
  await detail(f);choose(f,'reset_password');f.$('#resetDelivery').value='manual';
  await f.$('#accountCommit').onclick();
  assert.equal(f.$('#resetReceipt').open,true);assert.match(f.$('#resetLink').value,/#token=synthetic/);
  assert.equal(f.calls.find(c=>c.method==='PUT').body.delivery,'manual');
  f.$('#resetReceiptClose').onclick();assert.equal(f.$('#resetLink').value,'');
  await f.$('#directoryReload').onclick();assert.equal(f.$('#resetLink').value,'');
});
test('late responses cannot overwrite a newer search or detached page',async()=>{
  let resolve;
  const f=await management(url=>url.includes('q=old')?new Promise(r=>resolve=r):undefined);
  f.$('#directoryQuery').value='old';f.$('#directorySearch').onsubmit({preventDefault(){}});
  f.$('#directoryQuery').value='new';f.$('#directorySearch').onsubmit({preventDefault(){}});await settle();
  resolve({users:[],total:0,page_size:25});await settle();assert.match(f.$('#directoryRows').innerHTML,/Reader/);
  f.signal.aborted=true;f.signal.abort();assert.equal(f.$('#resetLink').value,'');
});
function resetPage(fetch) {
  const $=elements(), history=[], handlers={};
  vm.runInNewContext(source('account-reset.js'),{URLSearchParams,document:{querySelector:$},
    location:{hash:'#token='+'a'.repeat(43),pathname:'/reset-password'},history:{replaceState(...args){history.push(args);}},
    addEventListener:(event,fn)=>handlers[event]=fn,fetch});
  return {$,history,handlers};
}
test('reset removes URL fragment and posts token only in body, without cookies or referrer',async()=>{
  const calls=[];const f=resetPage(async(...args)=>{calls.push(args);return {ok:true,json:async()=>({message:'已保存'})};});
  assert.equal(f.history[0][2],'/reset-password');
  f.$('#resetAccountPassword').value=f.$('#resetAccountRepeat').value='new-password';
  await f.$('#resetAccountForm').onsubmit({preventDefault(){}});
  assert.equal(calls[0][0],'/api/auth/admin-reset');assert.equal(calls[0][1].credentials,'omit');
  assert.equal(calls[0][1].referrerPolicy,'no-referrer');assert.equal(f.$('#resetAccountPassword').value,'');
  assert.equal(f.$('#resetAccountForm').hidden,true);
  await f.$('#resetAccountForm').onsubmit({preventDefault(){}});assert.equal(calls.length,1);
});
test('password mismatch sends nothing; expired ticket shows failure and clears passwords',async()=>{
  let calls=0;const f=resetPage(async()=>{calls++;return {ok:false,json:async()=>({error:'链接无效或已过期'})};});
  f.$('#resetAccountPassword').value='new-password';f.$('#resetAccountRepeat').value='different';
  await f.$('#resetAccountForm').onsubmit({preventDefault(){}});assert.equal(calls,0);
  f.$('#resetAccountRepeat').value='new-password';await f.$('#resetAccountForm').onsubmit({preventDefault(){}});
  assert.match(f.$('#resetAccountStatus').textContent,/链接无效或已过期/);assert.equal(f.$('#resetAccountPassword').value,'');
});

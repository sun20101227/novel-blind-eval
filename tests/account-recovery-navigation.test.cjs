const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));

function navigation({status = 200, contentType = 'application/json', main = false, revision = ''} = {}) {
  const messages = [], redirects = [];
  let parsed = 0;
  const context = {URL, AbortController, setTimeout, clearTimeout,
    history: {state: {}, replaceState() {}}, location: {href: 'http://local.test/settings', origin: 'http://local.test', assign: url => redirects.push(url)},
    document: {querySelector: s => s === 'meta[name="app-revision"]' ? {content:'known'} : null,
      addEventListener() {}, documentElement: {classList: {add(){},remove(){}}}},
    window: {addEventListener(){}}, toast: message => messages.push(message),
    DOMParser: class {parseFromString() {parsed++;return {querySelector: s => s === 'main' ? (main ? {} : null) : revision ? {content:revision} : null};}},
    fetchDecoded: async url => ({response: {ok: status < 400, status, url:'http://local.test'+url, headers: {get: name => name === 'Content-Type' ? contentType : null}}, data: url === '/api/auth/me' ? {user:{role:'admin'}} : '{"error":"synthetic-Google-body"}'}),
  };
  vm.runInNewContext(source.slice(source.indexOf('const App = (()=>{'))+'\nthis.app=App;', context);
  return {context, messages, redirects, parsed: () => parsed};
}

test('SPA rejects JSON, incomplete HTML and missing revision without replacing the page or reloading into an error', async () => {
  for(const options of [{}, {status:503}, {contentType:'text/html; charset=utf-8'}, {contentType:'text/html',main:true}]) {
    const f = navigation(options);
    await f.context.app.navigate('/account#usersCard');
    assert.equal(f.redirects.length, 0);
    assert.equal(f.messages.length, 1);
    assert.doesNotMatch(f.messages[0], /synthetic-Google-body/);
    if(options.contentType !== 'text/html' && !options.contentType?.startsWith('text/html;'))assert.equal(f.parsed(), 0);
  }
});

test('maintenance token writes reach the protected host API despite failed session discovery; cookie writes still wait for CSRF', async () => {
  let sessionReads = 0;
  const calls = [], context = {URLSearchParams, sessionConfirmed:false, sessionState:{csrf:''}, location:{search:'',pathname:'/settings'},
    checkActive(){}, accessToken:()=>'', READ_TIMEOUT_MS:15, WRITE_TIMEOUT_MS:120,
    refreshSession: async () => {sessionReads++;throw Error('session unavailable');},
    fetchDecoded: async (url, opts) => {calls.push({url,opts});return {response:{ok:false,status:403,headers:{get:()=>null}}, data:{error:'需要管理员账号'}};},
    retryAfterMs:()=>0,
  };
  vm.runInNewContext(source.slice(source.indexOf('async function requestApi'),source.indexOf('// Only use for read-only status endpoints:'))+'\nthis.request=requestApi;',context);
  const options={method:'POST',body:{},headers:{'X-Admin-Token':'synthetic-maintenance-token'}};
  await assert.rejects(context.request('/api/admin/system/reconnect',options),e=>e.status===403);
  assert.equal(sessionReads, 0);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].opts.headers['X-Admin-Token'], 'synthetic-maintenance-token');
  for(const [url,opts] of [['/api/admin/system/reconnect',{method:'POST',body:{}}],['/api/admin/users/2',options],['/api/admin/systematic',options]]) {
    await assert.rejects(context.request(url,opts), /session unavailable/);
  }
  assert.equal(sessionReads, 3);
  assert.equal(calls.length, 1);
});

function settings(respond, {session, token = '', refreshSession, adminAccess} = {}) {
  const nodes = new Map(), calls = [], handlers = {}, lifetime = new AbortController();
  function node(id) {
    if(!nodes.has(id))nodes.set(id,{id:id.replace(/^#/,''),hidden:false,value:'',dataset:{},disabled:false,
      classList:{contains:()=>false,toggle(){}}, setAttribute(){}, removeAttribute(){},addEventListener(){},
      replaceChildren(){},append(){},after(){},click(){this.clicked=handlers.click({target:{closest:s=>s==='button'?{...this,closest:()=>null}:null}});},getBoundingClientRect:()=>({left:0}),clientWidth:500,offsetWidth:100,scrollLeft:0});
    return nodes.get(id);
  }
  const storage = new Map([['novel-blind-eval_admin',token]]);
  const context = {$:node,signal:lifetime.signal,header(){},on(target,event,fn){handlers[event]=fn;},toast(){},
    // Intentionally never settles: settings must not depend on this Promise.
    sessionReady:session || new Promise(()=>{}),sessionState:{user:null},refreshSession,adminAccess,
    poll:()=>({refresh(){}}),pollStatus(){},setTimeout(){},
    sessionStorage:{getItem:k=>storage.get(k)||'',setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
    location:{hash:'',reload(){},assign(){}},window:{},
    document:{createElement:()=>node('generated'),querySelectorAll:()=>[],addEventListener:(name,fn)=>handlers[name]=fn},
    api:async (url,opts)=>{calls.push({url,opts});return respond(url,opts);},
    MailSettingsEditor:class{},ModelServicesEditor:class{},SetupAssistant:class{},AdminKeyEditor:class {clear(){}},ModelGovernanceEditor:class{},
    App:{mount:fn=>fn(context),motion:{enter(){}}},
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../static/settings.js'),'utf8'),context);
  return {node,calls,context,lifetime,handlers,storage,click:id=>handlers.click({target:{closest:s=>s==='button'?{...node(id),closest:()=>null}:null}})};
}
const systemStatus = {storage:{backend:'drive',ready:false,authorized:true,error:'Google disconnected',recovery:{state:'needs_action'}},updates:{}};

test('settings catches session rejection; explicit maintenance token can read and recover despite auth/me failure', async () => {
  let fail = true;
  const f = settings(async () => {if(fail)throw Object.assign(Error('synthetic-provider-secret'),{status:503});return systemStatus;}, {session:Promise.reject(Error('session unavailable'))});
  await tick();
  assert.equal(f.calls.length, 0);
  assert.equal(f.node('#login').hidden, false);
  assert.equal(f.node('#settingsRecovery').hidden, false);
  assert.match(f.node('#settingsLoading').textContent,/设置暂时无法加载/);
  assert.doesNotMatch(f.node('#settingsLoading').textContent,/synthetic-provider-secret/);
  f.node('#adminToken').value='synthetic-token';fail=false;
  await f.click('#loginBtn');
  assert.equal(f.calls.at(-1).opts.headers['X-Admin-Token'], 'synthetic-token');
  assert.equal(f.node('#panel').hidden, false);
  assert.equal(f.node('#settingsLoading').hidden, true);
  assert.equal(f.node('#settingsRecovery').hidden, true);
  assert.match(f.node('#storageStatus').textContent,/Google disconnected/);
  await f.click('#reconnect');
  assert.ok(f.calls.some(c=>c.url==='/api/admin/system/reconnect'&&c.opts.method==='POST'));
  assert.equal(f.calls.at(-1).url, '/api/admin/system');
});

test('settings does not expose controls after authentication rejection, and preserves inputs on a retry failure', async () => {
  const f = settings(async () => {throw Object.assign(Error('需要管理员账号'),{status:403});}, {session:Promise.resolve({user:{role:'reader'}})});
  await tick();
  f.node('#adminToken').value='wrong-synthetic-token';
  await f.click('#loginBtn');
  assert.equal(f.node('#panel').hidden, true);
  assert.equal(f.node('#login').hidden, false);
  assert.equal(f.node('#adminToken').value, 'wrong-synthetic-token');
  await f.click('#settingsRetry');
  assert.equal(f.node('#settingsRecovery').hidden, false);
  assert.equal(f.calls.length, 2);
});

test('departed settings page ignores late initialization failure', async () => {
  let reject;
  const f = settings(() => new Promise((resolve,r)=>reject=r), {token:'synthetic-token'});
  const before=f.node('#settingsLoading').textContent;
  f.lifetime.abort();reject(Error('late'));
  await tick();
  assert.equal(f.node('#settingsLoading').textContent, before);
});

test('explicit identity retry can restore authorized cookie access without a token', async () => {
  let retried=0;
  const f=settings(async()=>systemStatus,{session:Promise.reject(Error('session unavailable')),refreshSession:async()=>{retried++;return {user:{role:'admin'}};}});
  await tick();
  assert.equal(f.calls.length,0);
  await f.click('#settingsRetry');
  assert.equal(retried,1);assert.equal(f.calls.length,1);
  assert.equal(f.node('#panel').hidden,false);assert.equal(f.node('#settingsRecovery').hidden,true);
});

test('pending session makes no privileged request; rejection after timeout offers recovery', async () => {
  let reject;
  const f=settings(async()=>systemStatus,{session:new Promise((resolve,r)=>reject=r)});
  await tick();assert.equal(f.calls.length,0);
  assert.match(f.node('#settingsLoading').textContent,/正在验证管理员会话/);
  reject(Error('读取超时'));await tick();
  assert.equal(f.calls.length,0);assert.equal(f.node('#settingsRecovery').hidden,false);
  assert.equal(f.node('#login').hidden,false);
  assert.match(f.node('#settingsLoading').textContent,/设置暂时无法加载/);
});

test('sidebar retry uses the failed settings controller and restores the panel after identity recovery', async () => {
  let retried=0, shellReads=0, delegated=0;
  const f=settings(async()=>systemStatus,{session:Promise.reject(Error('identity locked')),refreshSession:async()=>{retried++;return {user:{role:'admin'}};}});
  await tick();
  assert.equal(f.node('#settingsRecovery').hidden,false);
  const button={}, notice={querySelector:()=>button}, shell={Event,
    updateHeaderSession(){},$:()=>({append(){}}),refreshSession:async()=>{shellReads++;},
    document:{createElement:()=>notice,dispatchEvent:event=>{delegated++;f.handlers['nbe:retry-session'](event);return !event.defaultPrevented;}},
  };
  vm.runInNewContext(source.slice(source.indexOf('  function sessionFailed(){'),source.indexOf('  sessionReady.then(updateHeaderSession)'))+'\nthis.fail=sessionFailed;',shell);
  shell.fail();await button.onclick({target:button});await f.node('#settingsRetry').clicked;
  assert.equal(delegated,1);assert.equal(shellReads,0);assert.equal(retried,1);
  assert.equal(f.node('#panel').hidden,false);assert.equal(f.node('#settingsRecovery').hidden,true);
  assert.equal(f.calls.length,1);assert.equal(f.calls[0].url,'/api/admin/system');
  await f.click('#cancelStorageRecovery');
  assert.ok(f.calls.some(c=>c.url==='/api/admin/system/recovery/cancel'&&c.opts.method==='POST'));
  // Once the page is healthy, the shell retains its ordinary identity retry.
  await button.onclick({target:button});assert.equal(shellReads,1);
});

function accessFixture(){
  const state={configured:false,verified:false};let configured='',clears=0;
  return {state:()=>state,subscribe:()=>()=>{},async configure(value){configured=value;state.configured=true;state.verified=true;},async validate(){return {admin_api_key:true};},clear(){state.configured=false;state.verified=false;clears++;},value:()=>configured,clears:()=>clears};
}
test('settings configures key only in memory, clears input and ignores late cookie initialization failure',async()=>{
  let reject;const access=accessFixture(),session=new Promise((r,j)=>reject=j);
  const f=settings(async()=>systemStatus,{session,adminAccess:access});
  f.node('#adminCredentialKind').value='api';f.node('#adminToken').value='nbe_admin_'+ 'A'.repeat(43);
  await f.click('#loginBtn');assert.equal(access.value(),'nbe_admin_'+ 'A'.repeat(43));assert.equal(f.node('#adminToken').value,'');
  assert.equal(f.storage.has('novel-blind-eval_admin'),false);assert.equal(f.node('#panel').hidden,false);
  reject(Error('late cookie failure'));await tick();assert.equal(f.node('#panel').hidden,false);assert.equal(f.node('#login').hidden,true);
  await f.click('#clearAdminKey');assert.equal(access.clears(),1);assert.equal(f.node('#panel').hidden,true);assert.equal(f.node('#login').hidden,false);
});
test('failed key configuration cannot silently fall back to an existing administrator Cookie',async()=>{
  const access=accessFixture();access.configure=async()=>{access.state().configured=true;throw Object.assign(Error('invalid key'),{status:401});};
  const f=settings(async()=>systemStatus,{session:Promise.resolve({user:{role:'admin'}}),adminAccess:access});
  await tick();assert.equal(f.node('#panel').hidden,false);const before=f.calls.length;
  f.node('#adminCredentialKind').value='api';f.node('#adminToken').value='bad';await f.click('#loginBtn');
  assert.equal(f.calls.length,before);assert.equal(f.node('#panel').hidden,true);assert.equal(f.node('#adminToken').value,'');
  assert.equal(f.storage.has('novel-blind-eval_admin'),false);
});

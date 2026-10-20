const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

const fragment = '她站在门外，听见里面传来熟悉的脚步声。'.repeat(20);
const settle = () => new Promise(resolve => setImmediate(resolve));
const taskState=(status='queued')=>({mode:'human_ai',queued:true,task:{
  id:'task-1',status,stage:status==='running'?'generating':status,
  claimable:status==='ready',cancellable:['queued','running','ready'].includes(status),
  retryable:['failed','cancelled'].includes(status),needs_ack:status==='uncertain',
  error:['failed','uncertain'].includes(status)?'脱敏失败原因':'',error_code:status==='failed'?'log-1':'',
}});

async function fixture({seen = false, done = false, configured = true, taskApi} = {}) {
  const html = readFileSync(join(__dirname, '../static/arena.html'), 'utf8');
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
  const elements = new Map(), calls = [], messages = [], handlers = {};
  function element(key) {
    if (!elements.has(key)) elements.set(key, {
      hidden: true, disabled: false, value: '', dataset: {}, textContent: '', innerHTML: '', handlers: {},
      classList: {remove() {}, toggle() {}},
      setAttribute(k, v) {this[k] = v;}, addEventListener(k, fn) {this.handlers[k] = fn;},
      focus() {this.focused = true;},
    });
    return elements.get(key);
  }
  const modes = ['standard','human_ai'].map(mode => Object.assign(element(mode), {dataset:{mode}}));
  let generation = null, voteFailure = null, generated = 0;
  const timers=[];
  const context = { $:element, header() {}, toast:m=>messages.push(m), on() {}, setTimeout:fn=>timers.push(fn),
    esc:s=>String(s).replace(/</g,'&lt;'), matchMedia:()=>({matches:false}), getSelection:()=>({removeAllRanges(){}}),
    crypto:require("node:crypto").webcrypto, window:{scrollTo(){}},
    Annotations:{create:()=>({load(){},clear(){},items:()=>[],flush(){},lock(){},setOthers(){},refresh(){},busy:()=>false})}, localStorage:{getItem:()=>seen?'1':null,setItem(){}},
    document:{querySelector:()=>null, querySelectorAll:s=>s==='[data-mode]'?modes:[], addEventListener:(k,fn)=>handlers[k]=fn},
    api:async (path, options) => {
      calls.push({path, options});
      if(taskApi && path.startsWith('/api/human-ai')){
        const result=await taskApi(path,options);
        if(result) return result;
      }
      if(path==='/api/config')return {good:[],bad:[],llm:configured,human_ai_max_chars:5000,human_ai_preset:'preset'};
      if(path==='/api/battle' && !options){
        if(done)return {done:true,played:0};
        return {played:0,battle:{a:{id:1,content:'甲'},b:{id:2,content:'乙'},intro:'情境'}};
      }
      if(path==='/api/human-ai'){
        if(generation)await generation();
        generated++;
        return {mode:'human_ai',played:generated-1,battle:{a:{id:generated*2+1,content:fragment},b:{id:generated*2+2,content:fragment},intro:'提炼的提示'}};
      }
      if(path==='/api/battle'){
        if(voteFailure)throw voteFailure;
        return {counted:true,mode:'human_ai',played:generated,reveal:{a:{human:true,name:'真人'},b:{human:false,name:'AI'}}};
      }
      return {ok:true};
    },
  };
  context.App = {motion:{enter(){},openDialog(){},closeDialog(){}},mount:fn=>fn(context)};
  vm.runInNewContext(script, context);
  await settle();
  const click = (id, event={}) => element(id).handlers.click(event);
  return {$:element,calls,messages,click,handlers,timers,
    tick:async()=>{const fn=timers.shift();if(fn)await fn();await settle();},
    mode:mode=>modes.find(b=>b.dataset.mode===mode).handlers.click(),
    generate:()=>click('#start'),
    choose:()=>click('#votes',{target:{closest:()=>({dataset:{w:'a'}})}}),
    pending:fn=>generation=fn, failVote:e=>voteFailure=e,
  };
}

test('returning readers can switch modes from the battle and exhausted pool', async()=>{
  for(const done of [false,true]){
    const f=await fixture({seen:true,done});
    assert.equal(f.$('#intro').hidden,false);
    f.mode('human_ai');
    assert.equal(f.$('#intro').hidden,false);
    assert.equal(f.$('#humanIntro').hidden,false);
    await f.generate();
    assert.equal(f.$('#stage').hidden,false);
  }
});
test('public tasks are read-only for readers, even if legacy action flags are true',async()=>{
  const r=taskState('failed');Object.assign(r.task,{scope:'server_public',can_control:false,cancellable:true,retryable:true});
  const f=await fixture({taskApi:async()=>r});f.mode('human_ai');await settle();
  assert.equal(f.$('#humanCancel').hidden,true);assert.equal(f.$('#humanRetry').hidden,true);
  await f.click('#humanCancel');await f.click('#humanRetry');
  assert.equal(f.calls.filter(c=>/\/(cancel|retry)$/.test(c.path)).length,0);
});
test('existing public content can be requested when new model generation is unconfigured',async()=>{
  const f=await fixture({configured:false});f.mode('human_ai');await settle();await f.generate();
  assert.ok(f.calls.some(c=>c.path==='/api/human-ai/warm'));
  assert.ok(f.calls.some(c=>c.path==='/api/human-ai'));assert.equal(f.$('#stage').hidden,false);
});

test('generation is single-flight and a second human battle can be voted after reveal', async()=>{
  const f=await fixture();f.mode('human_ai');
  let finish;
  f.pending(()=>new Promise(resolve=>finish=resolve));
  const pending=f.generate();await settle();
  assert.equal(f.$('#start').disabled,true);
  assert.equal(f.$('standard').disabled,true);
  f.mode('standard');await f.generate();
  assert.equal(f.calls.filter(c=>c.path==='/api/human-ai').length,1);
  finish();await pending;f.pending(null);
  assert.equal(f.$('#humanIntro').hidden,false);
  f.choose();await f.click('#submit');
  assert.equal(f.$('#revealBox').hidden,false);
  await f.click('#nextBtn');
  assert.equal(f.$('#intro').hidden,false);
  await f.generate();f.choose();await f.click('#submit');
  assert.equal(f.calls.filter(c=>c.path==='/api/battle' && c.options).length,2);
  const requests=f.calls.filter(c=>c.path==='/api/human-ai');
  assert.notEqual(requests[0].options.body.request_key, requests[1].options.body.request_key);
  assert.equal(f.$('#revealBox').hidden,false);
});

test('failed generation retains its request key and unlocks retry and mode selection', async()=>{
  const f=await fixture();f.mode('human_ai');
  f.pending(()=>Promise.reject(new Error('model offline')));
  await f.generate();
  const first=f.calls.find(c=>c.path==='/api/human-ai').options.body;
  assert.deepEqual(Object.keys(first),['request_key']);
  await f.generate();
  assert.equal(f.calls.filter(c=>c.path==='/api/human-ai')[1].options.body.request_key, first.request_key);
  assert.equal(f.$('#start').disabled,false);
  assert.ok(f.messages.includes('model offline'));
  f.mode('standard');assert.equal(f.$('#humanIntro').hidden,true);
  await f.click('#start');assert.equal(f.$('#stage').hidden,false);
});

test('skip and expired vote return to setup with no stale keyboard vote or reveal state', async()=>{
  const f=await fixture();f.mode('human_ai');await f.generate();
  f.click('#skip');assert.equal(f.$('#skipMenu').hidden,false);
  await f.click('#skipMenu',{target:{closest:()=>({dataset:{reason:'没读完'}})}});
  assert.equal(f.$('#skipMenu').hidden,true);
  assert.equal(f.calls.find(c=>c.path==='/api/battle/skip').options.body.reason,'没读完');
  assert.equal(f.$('#intro').hidden,false);
  const n=f.calls.length;
  f.handlers.keydown({key:'Enter',target:{tagName:'BODY'},preventDefault(){}});
  assert.equal(f.calls.length,n);
  await f.generate();f.choose();f.failVote(Object.assign(new Error('expired'),{status:410}));
  await f.click('#submit');assert.equal(f.$('#intro').hidden,false);
  f.failVote(null);await f.generate();f.choose();await f.click('#submit');
  assert.equal(f.$('#revealBox').hidden,false);
});

test('Enter on arena controls does not submit a vote; reading shortcut still does', async()=>{
  const f=await fixture();f.mode('human_ai');await f.generate();f.choose();
  for(const tagName of ['BUTTON','A','SUMMARY']){
    f.handlers.keydown({key:'Enter',target:{tagName},preventDefault(){assert.fail('native activation was blocked');}});
  }
  assert.equal(f.calls.filter(c=>c.path==='/api/battle' && c.options).length,0);
  f.handlers.keydown({key:'Enter',target:{tagName:'BODY'},preventDefault(){}});
  await settle();
  assert.equal(f.calls.filter(c=>c.path==='/api/battle' && c.options).length,1);
});

test('skip menu focuses its reasons and Escape closes it without voting', async()=>{
  const f=await fixture();f.mode('human_ai');await f.generate();f.choose();
  f.click('#skip');
  assert.equal(f.$('#skipMenu [data-reason]').focused,true);
  assert.equal(f.$('#skip')['aria-expanded'],'true');
  f.handlers.keydown({key:'Enter',target:{tagName:'BUTTON'},preventDefault(){assert.fail('reason activation was blocked');}});
  f.handlers.keydown({key:'Escape',target:{tagName:'BUTTON'},preventDefault(){}});
  assert.equal(f.$('#skipMenu').hidden,true);
  assert.equal(f.$('#skip').focused,true);
  assert.equal(f.$('#skip')['aria-expanded'],'false');
  assert.equal(f.calls.filter(c=>c.path==='/api/battle' && c.options).length,0);
});

test('mode entry warms once; empty pool polls and claims with the original request key', async()=>{
  let state='queued';
  const f=await fixture({taskApi:async path=>{
    if(path==='/api/human-ai' && state==='ready')return null;
    return taskState(state);
  }});
  f.mode('human_ai');await settle();
  assert.equal(f.calls.filter(c=>c.path==='/api/human-ai/warm').length,1);
  await f.generate();
  assert.equal(f.$('#start').disabled,false);
  assert.equal(f.$('#stage').hidden,true);
  state='running';await f.tick();
  assert.match(f.$('#humanTaskStatus').textContent,/正在生成/);
  state='ready';await f.tick();
  assert.equal(f.$('#stage').hidden,false);
  const claims=f.calls.filter(c=>c.path==='/api/human-ai');
  assert.equal(claims.length,2);
  assert.equal(claims[0].options.body.request_key,claims[1].options.body.request_key);
});

test('failed and uncertain tasks stop polling and expose only permitted recovery', async()=>{
  for(const state of ['failed','uncertain']){
    let status=state;
    const f=await fixture({taskApi:async path=>{
      if(path.endsWith('/retry')) status='queued';
      if(path.endsWith('/cancel')) status='cancelled';
      return taskState(status);
    }});
    f.mode('human_ai');await settle();await f.generate();
    assert.equal(f.timers.length,0);
    assert.equal(f.$('#humanRetry').hidden,state==='uncertain');
    assert.match(f.$('#humanTaskStatus').textContent,/脱敏失败原因/);
    if(state==='failed'){
      await f.click('#humanRetry');assert.equal(f.timers.length,1);
      await f.click('#humanCancel');await f.tick();
      assert.equal(f.timers.length,0);
      assert.match(f.$('#humanTaskStatus').textContent,/已取消/);
      assert.equal(f.$('#humanRetry').hidden,false);
    }
  }
});

test('late warm response cannot replace a claimed battle or start stale polling', async()=>{
  let finish;
  const f=await fixture({taskApi:async path=>{
    if(path.endsWith('/warm'))return new Promise(resolve=>finish=resolve);
  }});
  f.mode('human_ai');await settle();await f.generate();
  assert.equal(f.$('#stage').hidden,false);
  finish(taskState());await settle();
  assert.equal(f.timers.length,0);
  assert.equal(f.$('#stage').hidden,false);
});

test('leaving human mode while polling ignores the late ready response', async()=>{
  let finish;
  const f=await fixture({taskApi:async path=>{
    if(path.includes('/tasks/'))return new Promise(resolve=>finish=resolve);
    return taskState();
  }});
  f.mode('human_ai');await settle();await f.generate();
  const poll=f.tick();await settle();f.mode('standard');
  finish(taskState('ready'));await poll;
  assert.equal(f.calls.filter(c=>c.path==='/api/human-ai').length,1);
  assert.equal(f.$('#stage').hidden,true);
  assert.equal(f.timers.length,0);
});

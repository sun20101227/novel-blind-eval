const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
test('dialog cancel and close protect unsaved fields; save clears the leave warning',()=>{
  const listeners={},windowListeners={};let answer=false,asked=0;
  const dialog={tagName:'DIALOG',contains:el=>el===input};
  const input={closest:()=>dialog};
  const root={addEventListener:(name,fn)=>listeners[name]=fn,querySelectorAll:()=>[],querySelector:()=>null};
  const context={history:{state:{},replaceState(){}},document:{querySelector:s=>s==='#pageView'?root:null,querySelectorAll:()=>[],addEventListener(){}},
    window:{addEventListener:(name,fn)=>windowListeners[name]=fn},AbortController,sessionReady:Promise.resolve(),sessionConfirmed:true,sessionState:{},header(){},
    Motion:{scope:()=>({enter(){}})},pollStatus(){},confirm:()=>{asked++;return answer;}};
  const source=fs.readFileSync(require('node:path').join(__dirname,'../static/app.js'),'utf8');
  vm.runInNewContext(source.slice(source.indexOf('const App = (()=>{'))+'\nthis.app=App;',context);
  context.app.mount(()=>{});
  const event=target=>({target,preventDefault(){this.prevented=true}});
  listeners.input(event(input));
  const cancelled=event(dialog);listeners.cancel(cancelled);assert.equal(cancelled.prevented,true);
  const submit=event({getAttribute:()=> 'dialog',closest:()=>dialog});listeners.submit(submit);assert.equal(submit.prevented,true);
  answer=true;listeners.cancel(event(dialog));listeners.close(event(dialog));
  const leave=event();windowListeners.beforeunload(leave);assert.equal(leave.prevented,undefined);
  listeners.input(event(input));context.app.saved(dialog);const saved=event(dialog);listeners.cancel(saved);
  assert.equal(saved.prevented,undefined);assert.equal(asked,3);
});

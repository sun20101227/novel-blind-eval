const {test}=require('node:test');
const assert=require('node:assert/strict');
const createMotion=require('../static/motion.js');

function fixture(){
  const document=new EventTarget(), preference=new EventTarget(), animations=[];
  document.documentElement={dataset:{}};document.querySelectorAll=()=>[];
  preference.matches=false;
  const win={matchMedia:()=>preference,getComputedStyle:el=>({getPropertyValue:()=>'',opacity:el.opacity??'.6',transform:'matrix(1,0,0,1,0,0)',height:'70px'}),
    setTimeout,clearTimeout,innerHeight:800,MutationObserver:class{observe(){}disconnect(){}}};
  document.getSelection=()=>({isCollapsed:true});
  function element(tag='DIV'){
    const el=new EventTarget();
    Object.assign(el,{tagName:tag,nodeType:1,isConnected:true,hidden:false,open:false,dataset:{},style:{},
      classList:{add(){},remove(){}},querySelectorAll:()=>[],querySelector:()=>null,closest:()=>null,
      contains:other=>other===el,getBoundingClientRect:()=>({height:el.open?100:20}),setAttribute(){},removeAttribute(){},
      focus(){document.activeElement=el;},showModal(){el.open=true;},close(value){el.open=false;el.value=value;el.closes=(el.closes||0)+1;},
      animate(frames,options){
        let finish, reject;
        const animation={frames,options,finished:new Promise((a,b)=>{finish=a;reject=b;}),cancel(){reject(new Error('cancelled'));},finish(){finish();}};
        animations.push(animation);return animation;
      }});
    return el;
  }
  const motion=createMotion(win,document);
  const root=element();const controller=new AbortController();const scope=motion.scope(root,controller.signal);
  return {document,preference,animations,motion,element,scope,controller,root};
}

test('interruption settles the previous operation and starts from the displayed value',async()=>{
  const f=fixture(), el=f.element();
  const a=f.motion.animate(el,[{opacity:0},{opacity:1}]);
  const b=f.motion.animate(el,[{opacity:1},{opacity:0}]);
  assert.equal(await a,false);assert.equal(f.animations[1].frames[0].opacity,'.6');
  f.animations[1].finish();assert.equal(await b,true);
});

test('a modal reopened during exit stays open and closes exactly once on the next exit',async()=>{
  const f=fixture(), dialog=f.element('DIALOG'), trigger=f.element('BUTTON');
  f.document.activeElement=trigger;
  const opening=f.scope.openDialog(dialog), closing=f.scope.closeDialog(dialog), reopening=f.scope.openDialog(dialog);
  f.animations.at(-1).finish();await Promise.all([opening,closing,reopening]);
  assert.equal(dialog.open,true);assert.equal(dialog.closes,undefined);
  const final=f.scope.closeDialog(dialog,'saved');f.animations.at(-1).finish();await final;
  assert.equal(dialog.closes,1);assert.equal(dialog.value,'saved');assert.equal(f.document.activeElement,trigger);
});

test('leaving the page cancels outstanding effects without firing a delayed modal close',async()=>{
  const f=fixture(), dialog=f.element('DIALOG');
  const a=f.scope.openDialog(dialog), b=f.scope.closeDialog(dialog);
  f.controller.abort();await Promise.all([a,b]);
  assert.equal(dialog.closes,undefined);
});

test('reduced motion strips transforms and limits opacity feedback to 80ms',async()=>{
  const f=fixture(), el=f.element();f.preference.matches=true;
  const p=f.motion.animate(el,[{opacity:0,transform:'scale(.985)'},{opacity:1,transform:'none'}],'open');
  const a=f.animations.at(-1);assert.equal(a.options.duration,80);assert.deepEqual(a.frames,[{opacity:0},{opacity:1}]);
  a.finish();assert.equal(await p,true);
});

test('keyboard and missing animation support complete UI actions immediately',async()=>{
  const f=fixture(), dialog=f.element('DIALOG');
  const event=new Event('keydown');Object.assign(event,{key:'Enter'});f.document.dispatchEvent(event);
  await f.scope.openDialog(dialog);await f.scope.closeDialog(dialog);
  assert.equal(dialog.closes,1);assert.equal(f.animations.length,0);
  const other=f.element('DIALOG');delete other.animate;
  await f.scope.openDialog(other);await f.scope.closeDialog(other);assert.equal(other.closes,1);
});

test('quick reverse of a disclosure keeps the final requested state',async()=>{
  const f=fixture(), el=f.element('DETAILS'), summary=f.element('SUMMARY'), body=f.element();
  const attrs=new Map();summary.setAttribute=(k,v)=>attrs.set(k,v);summary.removeAttribute=k=>attrs.delete(k);
  el.querySelector=selector=>selector.includes('summary')?summary:body;
  const open=f.scope.disclosure(el,true), close=f.scope.disclosure(el,false), reopen=f.scope.disclosure(el,true);
  f.animations.at(-1).finish();await Promise.all([open,close,reopen]);
  assert.equal(el.open,true);assert.equal(body.inert,false);assert.equal(el.style.overflow,'');
  assert.equal(attrs.has('aria-expanded'),false,'native details must reflect later programmatic open changes');
});

test('entering again cancels a pending exit without a stale hide callback',async()=>{
  const f=fixture(), el=f.element();
  const closing=f.scope.exit(el).then(done=>{if(done)el.hidden=true;});
  const opening=f.scope.enter(el);f.animations.at(-1).finish();
  await Promise.all([closing,opening]);assert.equal(el.hidden,false);
});

test('parent entrance suppresses child entrance but still cancels its pending exit',async()=>{
  const f=fixture(), parent=f.element(), child=f.element();parent.contains=el=>el===child||el===parent;
  const closing=f.scope.exit(child).then(done=>{if(done)child.hidden=true;});
  const opening=f.scope.enter(parent);await f.scope.enter(child);f.animations.at(-1).finish();
  await Promise.all([closing,opening]);assert.equal(child.hidden,false);
});

test('a change to reduced motion completes an in-flight modal exit',async()=>{
  const f=fixture(), el=f.element('DIALOG');el.open=true;
  const exit=f.scope.closeDialog(el);f.preference.matches=true;f.preference.dispatchEvent(new Event('change'));await exit;
  assert.equal(el.open,false);assert.equal(el.closes,1);
});

test('a late callback cannot open a dialog after its page was unloaded',async()=>{
  const f=fixture(), dialog=f.element('DIALOG');f.controller.abort();
  assert.equal(await f.scope.openDialog(dialog),false);assert.equal(dialog.open,false);
});

test('a cancelled unsaved-edit guard prevents motion from closing a dialog',()=>{
  const f=fixture();f.root.tagName='DIALOG';f.root.open=true;
  const cancel=new Event('cancel',{cancelable:true});cancel.preventDefault();f.root.dispatchEvent(cancel);
  assert.equal(f.root.open,true);assert.equal(f.animations.length,0);
  f.root.getAttribute=()=> 'dialog';f.root.closest=()=>f.root;
  const submit=new Event('submit',{cancelable:true});submit.preventDefault();f.root.dispatchEvent(submit);
  assert.equal(f.root.open,true);assert.equal(f.animations.length,0);
});

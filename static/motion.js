/* Small, interruptible UI transitions. No application requests or business state. */
(function (host, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory;
  else host.Motion = factory(host, host.document);
})(typeof window === 'undefined' ? globalThis : window, function (win, doc) {
  const reduced = win.matchMedia('(prefers-reduced-motion: reduce)');
  const active = new Map(), owners = new WeakMap(), pending = new Map();
  let keyboard = false, page = null, pendingTimer = null, lastTrigger = null;
  const defaults = {page:200, panel:160, open:220, close:160, fold:220, status:140, toast:180, exit:140};
  const listen = (target, type, fn, signal, capture=false) => target.addEventListener(type, fn, {signal, capture});
  const rememberTrigger=e=>{const el=e.target.closest?.('button,a,summary,input');if(el)lastTrigger=el;};
  listen(doc, 'keydown', e => {if(!e.metaKey&&!e.ctrlKey&&!e.altKey){keyboard=true;rememberTrigger(e);doc.documentElement.dataset.input='keyboard';}});
  listen(doc, 'pointerdown', e => {keyboard=false;rememberTrigger(e);doc.documentElement.dataset.input='pointer';});
  const quiet = () => keyboard || reduced.matches;
  function token(name) {
    const value = win.getComputedStyle(doc.documentElement).getPropertyValue('--motion-'+name).trim();
    return name==='ease' ? value||'cubic-bezier(.22,1,.36,1)' : parseFloat(value)||defaults[name];
  }
  function cancel(el) {
    const old=active.get(el);if(!old)return;
    active.delete(el);old.animation.cancel();old.resolve(false);
  }
  function animate(el, frames, kind='panel', signal, options={}) {
    if(!el)return Promise.resolve(false);
    // Read the presentation value before cancelling an interrupted transition.
    const old=active.get(el);
    if(old){const css=win.getComputedStyle(el);frames=[{...frames[0]},...frames.slice(1)];for(const key of Object.keys(frames[0]))if(key!=='offset')frames[0][key]=css[key];}
    cancel(el);
    if(signal?.aborted||!el.isConnected)return Promise.resolve(false);
    if(!el.animate)return Promise.resolve(true);
    if(quiet()){
      if(options.layout||options.keyboardInstant||keyboard)return Promise.resolve(true);
      frames=frames.map(f=>({opacity:f.opacity??1}));
    }
    let animation;
    try{animation=el.animate(frames,{duration:reduced.matches?Math.min(80,token(kind)):token(kind),easing:token('ease'),fill:'both',...options.animation});}
    catch{return Promise.resolve(true);}
    return new Promise(resolve=>{
      const entry={animation,resolve,signal};active.set(el,entry);
      const abort=()=>cancel(el);signal?.addEventListener('abort',abort,{once:true});
      const finish=ok=>{signal?.removeEventListener('abort',abort);if(active.get(el)!==entry)return;active.delete(el);animation.cancel();resolve(ok);};
      animation.finished.then(()=>finish(true),()=>finish(false));
    });
  }
  function enter(el, kind='panel', signal) {
    if(!el||el.hidden||el.closest?.('dialog')&&!el.closest('dialog').open)return Promise.resolve(false);
    if([...active.keys()].some(parent=>parent!==el&&parent.contains(el))){cancel(el);return Promise.resolve(false);}
    return animate(el,[{opacity:0,transform:kind==='page'?'translateY(4px)':'none'},{opacity:1,transform:'none'}],kind,signal);
  }
  const exit=(el,signal)=>animate(el,[{opacity:1},{opacity:0}],'exit',signal);
  function showDialog(el, signal) {
    if(signal?.aborted||!el?.isConnected)return Promise.resolve(false);
    if(!el.open){const focused=doc.activeElement;owners.set(el,focused&&focused!==doc.body?focused:lastTrigger);el.showModal();}
    el.classList.remove('motion-closing');
    return animate(el,[{opacity:0,transform:'scale(.985)'},{opacity:1,transform:'scale(1)'}],'open',signal);
  }
  async function closeDialog(el, value, signal) {
    if(!el?.open)return;
    el.classList.add('motion-closing');
    const finished=await animate(el,[{opacity:1,transform:'scale(1)'},{opacity:0,transform:'scale(.985)'}],'close',signal);
    if(!finished||signal?.aborted)return;
    el.close(value);el.classList.remove('motion-closing');
    const owner=owners.get(el);if(owner?.isConnected)owner.focus({preventScroll:true});owners.delete(el);
  }
  function wrapDetails(root) {
    root.querySelectorAll('details').forEach(el=>{
      if(el.querySelector(':scope > .motion-detail-body'))return;
      const summary=el.querySelector(':scope > summary');if(!summary)return;
      const body=doc.createElement('div');body.className='motion-detail-body';
      [...el.childNodes].filter(n=>n!==summary).forEach(n=>body.append(n));el.append(body);
    });
  }
  async function disclosure(el, open, signal) {
    if(signal?.aborted||!el?.isConnected)return;
    const summary=el.querySelector(':scope > summary');if(!summary)return;
    wrapDetails(el.parentElement||el);
    const body=el.querySelector(':scope > .motion-detail-body');
    const from=el.getBoundingClientRect().height;
    cancel(el);el.style.height='';el.style.overflow='hidden';el.open=open;
    const target=el.getBoundingClientRect().height;
    el.open=true;el.dataset.expanded=String(open);summary.setAttribute('aria-expanded',String(open));
    if(body)body.inert=!open;
    const done=await animate(el,[{height:from+'px'},{height:target+'px'}],'fold',signal,{layout:true,keyboardInstant:true});
    if(!done||signal?.aborted)return;
    el.open=open;el.style.overflow='';el.style.height='';delete el.dataset.expanded;summary.removeAttribute('aria-expanded');
    if(body)body.inert=false;
    flush();
  }
  async function menu(shell, open) {
    const el=shell.querySelector('.sidebar-nav'), button=shell.querySelector('.menu-toggle');
    const from=el.getBoundingClientRect().height, opacity=win.getComputedStyle(el).opacity;cancel(el);
    shell.classList.toggle('menu-open',open);button.setAttribute('aria-expanded',String(open));
    const target=open?el.getBoundingClientRect().height:0;
    shell.classList.add('menu-open');el.inert=!open;el.style.overflow='hidden';
    const done=await animate(el,[{height:from+'px',opacity:from?opacity:0},{height:target+'px',opacity:open?1:0}],open?'open':'close',undefined,{layout:true,keyboardInstant:true});
    if(!done)return;
    shell.classList.toggle('menu-open',open);el.style.overflow='';el.inert=false;
  }
  function resetMenu(shell) {
    if(!shell)return;const el=shell.querySelector('.sidebar-nav');cancel(el);el.style.overflow='';el.inert=false;
    shell.classList.remove('menu-open');shell.querySelector('.menu-toggle').setAttribute('aria-expanded','false');
  }
  function selected(el) {
    const selection=doc.getSelection?.();
    return selection&&!selection.isCollapsed&&selection.containsNode(el,true);
  }
  function protectedNode(el) {
    if(el.nodeType!==1)return false;
    if(el.matches('pre,.text,[data-motion-reading]') && (selected(el)||el.matches(':hover')||el.contains(doc.activeElement)||(el.closest('details[open]')&&!el.hasAttribute('data-motion-live'))))return true;
    return false;
  }
  function defer(el, next, signal) {
    pending.set(el,{next:next.cloneNode(true),signal});
    if(!pendingTimer)pendingTimer=win.setTimeout(()=>{pendingTimer=null;flush();},500);
  }
  function flush() {
    for(const [el,item] of pending){
      if(item.signal?.aborted||!el.isConnected){pending.delete(el);continue;}
      if(protectedNode(el)||selected(el)||el.contains(doc.activeElement))continue;
      pending.delete(el);sync(el,item.next,item.signal);
    }
    if(pending.size&&!pendingTimer)pendingTimer=win.setTimeout(()=>{pendingTimer=null;flush();},500);
  }
  listen(doc,'selectionchange',flush);listen(doc,'focusout',()=>win.setTimeout(flush,0));
  function key(el) {
    if(el.nodeType!==1)return '';
    if(el.id)return el.tagName+'#'+el.id;
    for(const name of ['data-motion-key','data-key','data-job-detail','data-group-form','data-id','data-action','data-edit-model','data-test-model','data-toggle-model','data-cancel-job','data-resume-job','data-toggle-schedule','data-edit-schedule','data-cancel-window','data-route'])if(el.hasAttribute(name))return el.tagName+':'+name+':'+el.getAttribute(name);
    if(el.tagName==='OPTION')return 'OPTION:'+el.value;
    if(el.matches('input,select,textarea')&&el.name)return el.tagName+':'+el.name+(el.matches('[type=checkbox],[type=radio]')?':'+el.value:'');
    return '';
  }
  function sync(el,next,signal) {
    if(el.isEqualNode(next)){pending.delete(el);return;}
    if(el.nodeType===3){el.textContent=next.textContent;return;}
    if(el.nodeType!==1)return;
    if(protectedNode(el)||selected(el)){defer(el,next,signal);return;}
    pending.delete(el);
    const form=el.matches('input,select,textarea'), details=el.tagName==='DETAILS';
    const preserve=name=>(details&&name==='open')||(form&&['value','checked','selected'].includes(name))||name==='data-expanded'||name==='aria-expanded'||(name==='inert'&&el.classList.contains('motion-detail-body')&&active.has(el.parentElement))||(active.has(el)&&name==='style');
    for(const a of [...el.attributes])if(!next.hasAttribute(a.name)&&!preserve(a.name))el.removeAttribute(a.name);
    for(const a of [...next.attributes])if(!preserve(a.name)&&el.getAttribute(a.name)!==a.value)el.setAttribute(a.name,a.value);
    if(el.tagName==='SELECT'){const value=el.value;children(el,next,signal);if([...el.options].some(o=>o.value===value))el.value=value;}
    else if(!form)children(el,next,signal);
  }
  function children(el,next,signal) {
    const old=[...el.childNodes], used=new Set(), keyed=new Map(old.filter(n=>key(n)).map(n=>[key(n),n]));
    // Moving an ancestor with insertBefore can blur an input or clear a Range.
    // Delay structural changes while that region is being used, keeping the latest refresh.
    if(!el.moveBefore&&(el.contains(doc.activeElement)||selected(el))&&old.map(key).join('|')!==[...next.childNodes].map(key).join('|')){defer(el,next,signal);return;}
    let cursor=el.firstChild;
    for(const wanted of [...next.childNodes]){
      const id=key(wanted);
      let node=id?keyed.get(id):old.find(n=>!used.has(n)&&!key(n)&&n.nodeType===wanted.nodeType&&n.nodeName===wanted.nodeName);
      if(node){used.add(node);sync(node,wanted,signal);}
      else{node=wanted.cloneNode(true);used.add(node);}
      if(node!==cursor){if(node.parentNode===el&&el.moveBefore)el.moveBefore(node,cursor);else el.insertBefore(node,cursor);}
      cursor=node.nextSibling;
      if(!old.includes(node)&&id&&node.nodeType===1&&node.getBoundingClientRect().top<win.innerHeight&&node.getBoundingClientRect().bottom>0)enter(node,'status',signal);
    }
    for(const node of old)if(!used.has(node)){
      if(node.nodeType===1&&(selected(node)||node.contains(doc.activeElement))){defer(el,next,signal);continue;}
      cancel(node);node.remove();
    }
  }
  function patch(target,html,signal,{reset=false}={}) {
    if(!target||signal?.aborted)return;
    pending.delete(target);
    const next=target.cloneNode(false);next.innerHTML=html;wrapDetails(next);
    if(reset){pending.delete(target);target.replaceChildren(...next.childNodes);enter(target,'panel',signal);}
    else children(target,next,signal);
  }
  function scope(root,signal) {
    wrapDetails(root);
    const statusSelector='.pill,.status,.mini-badge,[role=status],#connectionBadge,#storageStatus,.form-message';
    const statusText=new WeakMap();root.querySelectorAll(statusSelector).forEach(el=>statusText.set(el,el.textContent));
    const watcher=new win.MutationObserver(records=>{
      const changed=new Set();
      for(const record of records){
        if(record.type==='attributes'){
          const el=record.target;
          if(!el.hidden&&el.matches('[role=status],.form-message,.note,.auto-preview,[data-motion-reveal]'))changed.add(el);
          continue;
        }
        if(record.type==='childList')for(const node of record.addedNodes)if(node.nodeType===1){if(node.tagName==='DETAILS')wrapDetails(node.parentElement);else wrapDetails(node);}
        const el=record.target.nodeType===1?record.target:record.target.parentElement;
        const status=el?.closest(statusSelector);if(status)changed.add(status);
      }
      let budget=4;
      changed.forEach(el=>{const text=el.textContent;if(text!==statusText.get(el)){statusText.set(el,text);
        // Poll timestamps and streamed output are frequent; only meaningful,
        // visible state changes receive a short fade, with bounded effects.
        if(text.trim()&&!el.hasAttribute('data-motion-quiet')&&!el.closest('[hidden],details:not([open])')&&budget>0){
          const rect=el.getBoundingClientRect();if(rect.bottom>0&&rect.top<win.innerHeight){budget--;enter(el,'status',signal);}
        }
      }});
    });watcher.observe(root,{childList:true,characterData:true,subtree:true,attributes:true,attributeFilter:['hidden']});
    listen(root,'click',e=>{
      const summary=e.target.closest('summary');if(!summary||e.target.closest('a,button,input,select,textarea'))return;
      const el=summary.parentElement;if(el.tagName!=='DETAILS')return;
      e.preventDefault();disclosure(el,!(el.dataset.expanded?el.dataset.expanded==='true':el.open),signal);
    },signal);
    listen(root,'cancel',e=>{if(!e.defaultPrevented&&e.target.tagName==='DIALOG'){e.preventDefault();closeDialog(e.target,undefined,signal);}},signal,true);
    listen(root,'submit',e=>{if(!e.defaultPrevented&&e.target.getAttribute('method')==='dialog'){e.preventDefault();closeDialog(e.target.closest('dialog'),e.submitter?.value,signal);}},signal);
    listen(signal,'abort',()=>{
      watcher.disconnect();for(const [el,item] of active)if(item.signal===signal)cancel(el);
      for(const [el,item] of pending)if(item.signal===signal)pending.delete(el);
      if(!pending.size&&pendingTimer){win.clearTimeout(pendingTimer);pendingTimer=null;}
      root.querySelectorAll('dialog[open]').forEach(el=>{el.close();owners.delete(el);});
    });
    page={enter:(el,kind)=>enter(el,kind,signal),exit:el=>exit(el,signal),openDialog:el=>showDialog(el,signal),closeDialog:(el,value)=>closeDialog(el,value,signal),patch:(el,html,opts)=>patch(el,html,signal,opts),disclosure:(el,open)=>disclosure(el,open,signal)};
    return page;
  }
  reduced.addEventListener?.('change',()=>{
    // Complete, rather than strand, a component that was closing when the preference changed.
    if(reduced.matches)for(const item of active.values())try{item.animation.finish();}catch{}
  });
  return {scope,enter,animate,cancel,menu,resetMenu,get page(){return page;},get keyboard(){return keyboard;}};
});

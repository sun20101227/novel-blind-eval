// 各页面共用的小工具
// Show the page with the existing fallback fonts, then load the same web fonts.
// The persistent shell needs one link; it survives page-style replacement.
window.requestAnimationFrame(()=>window.setTimeout(()=>{
  if(document.querySelector('link[data-app-fonts]'))return;
  const link=document.createElement('link');link.rel='stylesheet';link.dataset.appFonts='';
  link.href=document.querySelector('meta[name="app-fonts"]')?.content || '/static/fonts/fonts.css';
  document.head.append(link);
},0));
// Migrate existing browser credentials and onboarding flags once after the rename.
for(const [storageName, keys] of [["sessionStorage", ["admin"]], ["localStorage", ["access", "intro", "arena_intro"]]]){
  try{
    const storage = window[storageName];
    for(const key of keys){
      const oldKey = "rw_" + key, newKey = "novel-blind-eval_" + key;
      const value = storage.getItem(oldKey);
      if(value !== null){
        if(storage.getItem(newKey) === null) storage.setItem(newKey, value);
        storage.removeItem(oldKey);
      }
    }
  }catch(e){}
}
const $ = s => document.querySelector(s);
const esc = t => String(t ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
function toast(m, ms = 2800){
  let t = $("#toast"); if(!t){ t = document.createElement("div"); t.id = "toast"; document.body.appendChild(t); }
  const same=!t.hidden&&t.textContent===m;
  t.setAttribute('role','status');t.textContent=m;t.hidden=false;clearTimeout(t._h);
  if(!same)Motion.animate(t,[{opacity:0,translate:'0 6px'},{opacity:1,translate:'0 0'}],'toast');
  else Motion.cancel(t);
  const message=Symbol();t._message=message;
  t._h=setTimeout(async()=>{const done=await Motion.animate(t,[{opacity:1},{opacity:0}],'exit');if(done&&t._message===message)t.hidden=true;},ms);
}
function accessToken(){ try{ return localStorage.getItem("novel-blind-eval_access") || ""; }catch(e){ return ""; } }
const READ_TIMEOUT_MS=15000, WRITE_TIMEOUT_MS=120000;
const pageAbort=()=>new DOMException('Page left','AbortError');
function checkActive(signal){if(signal?.aborted)throw pageAbort();}
// Deadline includes headers AND body. Abort stops the connection; the race also
// rejects late results from implementations that ignore AbortSignal.
async function fetchDecoded(path, options={}, decode=r=>r.json(), timeout=READ_TIMEOUT_MS){
  const controller=new AbortController(), external=options.signal;
  checkActive(external);
  let timer, cancel;
  const stop=new Promise((_,reject)=>{
    cancel=()=>{controller.abort();reject(pageAbort());};
    external?.addEventListener('abort',cancel,{once:true});
    timer=setTimeout(()=>{controller.abort();const error=new Error('读取超时，请检查连接后重试');error.code='timeout';reject(error);},timeout);
  });
  try{
    return await Promise.race([stop,(async()=>{
      const response=await fetch(path,{...options,signal:controller.signal});
      const data=await decode(response);checkActive(external);return {response,data};
    })()]);
  }finally{clearTimeout(timer);external?.removeEventListener('abort',cancel);}
}
function retryAfterMs(value){
  if(value===null||value===undefined||String(value).trim()==='')return 0;
  const seconds=Number(value);
  if(Number.isFinite(seconds))return Math.max(0,seconds*1000);
  const date=Date.parse(value);return Number.isFinite(date)?Math.max(0,date-Date.now()):0;
}
let sessionState = {user:null, csrf:""};
let sessionConfirmed=false,sessionFlight=null,sessionRevision=0,updateHeaderSession=()=>{};
function acceptSession(data){sessionState=data;sessionConfirmed=true;sessionRevision++;updateHeaderSession();return data;}
function refreshSession(){
  if(sessionFlight)return sessionFlight;
  const revision=sessionRevision;
  const flight=fetchDecoded('/api/auth/me', {credentials:'same-origin',cache:'no-store'},async r=>{
    if(!r.ok){const error=new Error('暂时无法确认登录状态，请稍后重试；当前登录 Cookie 保留');error.status=r.status;throw error;}
    return r.json();
  }).then(({data})=>revision===sessionRevision?acceptSession(data):sessionState);
  sessionFlight=flight;
  const clear=()=>{if(sessionFlight===flight)sessionFlight=null;};flight.then(clear,clear);
  return flight;
}
const sessionReady = refreshSession();
sessionReady.catch(() => {});
// A tab-scoped management capability, separate from the reader's Cookie identity.
// Never persist this credential or put it in a URL, page template, or event detail.
const adminAccess = (()=>{
  let key='', verified=false, epoch=0;
  const listeners=new Set();
  const changed=()=>{updateHeaderSession();listeners.forEach(fn=>fn());};
  const state=()=>({configured:!!key,verified,epoch});
  const clear=()=>{key='';verified=false;epoch++;changed();};
  const accept=stamp=>{if(stamp!==epoch)throw pageAbort();verified=true;changed();};
  const reject=stamp=>{if(stamp===epoch){verified=false;changed();}};
  async function validate(signal){
    if(!key)throw new Error('请先在系统设置中配置管理员 API 密钥');
    const stamp=epoch;
    await requestApi('/api/admin/system/admin-api-key',{signal});
    accept(stamp);return {...sessionState,admin_api_key:true};
  }
  async function configure(value,signal){
    key=value.trim();verified=false;epoch++;changed();
    if(!/^nbe_admin_[A-Za-z0-9_-]{43}$/.test(key))throw new Error('管理员 API 密钥格式不正确，请重新输入或清除');
    return validate(signal);
  }
  function rotated(value,stamp){
    if(!key||epoch!==stamp)return;
    key=value;verified=true;epoch++;changed();
  }
  window.addEventListener?.('pagehide',clear);
  return {state,clear,accept,reject,validate,configure,rotated,headers:()=>key?{'X-API-Key':key}:{},subscribe(fn){listeners.add(fn);return ()=>listeners.delete(fn);}};
})();
let configFlight=null;
function api(path, opts = {}){
  const {signal,...options}=opts;
  if(path!=='/api/config'||Object.keys(options).some(key=>key!=='method')||(opts.method&&opts.method!=='GET'))return requestApi(path,opts);
  if(signal?.aborted)return Promise.reject(new DOMException('Page left','AbortError'));
  // Public configuration only, shared while in flight. No response cache and no
  // shared cancellation across page lifetimes; private API calls stay separate.
  if(!configFlight){
    const flight=requestApi(path,options);configFlight=flight;
    const clear=()=>{if(configFlight===flight)configFlight=null;};flight.then(clear,clear);
  }
  if(!signal)return configFlight;
  const flight=configFlight;
  return new Promise((resolve,reject)=>{
    const abort=()=>{signal.removeEventListener('abort',abort);reject(new DOMException('Page left','AbortError'));};
    signal.addEventListener('abort',abort,{once:true});
    flight.then(value=>{signal.removeEventListener('abort',abort);if(!signal.aborted)resolve(value);},error=>{signal.removeEventListener('abort',abort);reject(error);});
  });
}
async function requestApi(path, opts = {}){
  checkActive(opts.signal);
  const read=(opts.method||'GET').toUpperCase()==='GET';
  // Only unambiguous, same-origin management paths may carry an admin key.
  const adminPath=/^\/api\/admin\//.test(path)&&!path.split(/[?#]/,1)[0].split('/').some(s=>/%|\\|^\.\.?$/.test(s));
  const supplied={...(opts.headers||{})}, explicit=Object.keys(supplied).find(k=>k.toLowerCase()==='x-api-key');
  const access=typeof adminAccess==='undefined'?null:adminAccess;
  const stamp=access?.state().epoch;
  if(explicit!==undefined&&!adminPath)delete supplied[explicit];
  const keyHeaders=adminPath&&explicit===undefined?access?.headers()||{}:{};
  const keyAuth=adminPath&&(explicit!==undefined||Object.keys(keyHeaders).length>0);
  const managedKey=keyAuth&&access?.state().configured;
  // Cookie authentication remains authoritative on the server. Only writes
  // need to wait for CSRF, so independent reads can start together. Auth
  // endpoints establish or verify the session themselves; waiting for the
  // initial /api/auth/me would make login depend on a slow Drive/account read.
  const authBootstrap=['/api/auth/login','/api/auth/register','/api/auth/verify','/api/auth/forgot','/api/auth/resend'].includes(path);
  const maintenanceToken=/^\/api\/admin\/system(?:\/|$)/.test(path)&&typeof opts.headers?.['X-Admin-Token']==='string'&&opts.headers['X-Admin-Token'].trim();
  if(!read&&!authBootstrap&&!maintenanceToken&&!keyAuth&&!sessionConfirmed)await refreshSession();
  checkActive(opts.signal);
  const batch = new URLSearchParams(location.search).get('batch_id');
  if(batch && /^\d+$/.test(batch) && !/[?&]batch_id=/.test(path) && /^\/api\/(next|judge|battle|arena|results|admin\/(preferences|summarize|generation|generate-all|variants|training-export))([/?]|$)/.test(path))
    path += (path.includes('?') ? '&' : '?') + 'batch_id=' + batch;
  const autoQuery = new URLSearchParams(location.search), automationId = autoQuery.get('automation_id');
  if(automationId && /^[0-9a-f]{32}$/.test(automationId) && /^\/api\/(next|battle)(\?|$)/.test(path) && (!opts.method || opts.method === 'GET'))
    path += (path.includes('?') ? '&' : '?') + new URLSearchParams({automation_id:automationId,round:autoQuery.get('round') || '1'});
  for(let tries = 0; ; tries++){
    checkActive(opts.signal);
    const headers={"Content-Type":"application/json","X-Access-Token":accessToken(),"X-CSRF-Token":sessionState.csrf,...keyHeaders,...supplied};
    let r,data;
    try{
      ({response:r,data}=await fetchDecoded(path,{...opts,headers,body:opts.rawBody??(opts.body?JSON.stringify(opts.body):undefined),credentials:'same-origin',...(keyAuth?{redirect:'error'}:{})},async response=>{
        if(opts.responseType==='blob'&&response.ok)return response.blob();
        try{return await response.json();}catch(error){
          if(error.name==='AbortError')throw error;
          if(!response.ok)return {error:`服务器暂时无法完成请求（HTTP ${response.status}），请稍后刷新状态。`};
          const invalid=new Error('服务器响应格式异常，请刷新状态后核对结果');invalid.code='format';throw invalid;
        }
      },read?READ_TIMEOUT_MS:WRITE_TIMEOUT_MS));
    }catch(error){
      if(opts.signal?.aborted||error.name==='AbortError')throw pageAbort();
      const message=error.code?error.message:'网络暂时不可用，请检查连接后刷新状态';
      const failure=new Error(message+(read?'':'；提交结果未确认，请先核对记录，避免重复提交'));
      failure.code=error.code||'network';throw failure;
    }
    if(managedKey&&stamp!==access.state().epoch)throw pageAbort();
    if(keyAuth&&r.status===401)access?.reject(stamp);
    // 私有部署：第一次访问要输入读者口令，存在本机浏览器里
    if(!keyAuth&&r.status === 403 && data.error === '需要读者口令' && !path.startsWith('/api/auth/') && tries < 3){
      const t = prompt(tries ? "口令不对，请重新输入读者口令" : "这个网站只对受邀读者开放，请输入读者口令");
      if(t === null) throw new Error("需要读者口令");
      try{ localStorage.setItem("novel-blind-eval_access", t.trim()); }catch(e){}
      continue;
    }
    if(!keyAuth&&r.status === 401 && !path.startsWith('/api/auth/') && location.pathname !== '/login' && location.pathname !== '/settings'){
      location.replace('/login?next=' + encodeURIComponent(location.pathname + location.search));
    }
    if(!r.ok){ const e = new Error(data.error || ("请求失败：" + r.status)); e.status = r.status; e.retryAfterMs=retryAfterMs(r.headers.get('Retry-After')); throw e; }
    return data;
  }
}
// Only use for read-only status endpoints: issuing a battle is a GET too, but
// must never be automatically repeated. Completion, not wall-clock ticks,
// starts the next interval. Manual refresh shares the same in-flight promise.
function createReadPoll(task,{signal,document:doc=document,interval=5000,maxDelay=60000,paused=()=>false,onState=()=>{}}={}){
  let flight=null,timer=null,failures=0,nextAt=0,lastSuccess=null,stopped=false,blockedUntil=0;
  const state=(error=null)=>onState({lastSuccess,nextAt,error,failures});
  const schedule=()=>{
    clearTimeout(timer);
    if(stopped||signal?.aborted)return;
    timer=setTimeout(tick,Math.min(2147483647,Math.max(0,nextAt-Date.now())));
  };
  const refresh=()=>{
    if(flight)return flight;
    if(signal?.aborted||stopped)return Promise.resolve();
    // Do not shorten the server's Retry-After even on a manual refresh.
    if(Date.now()<blockedUntil){schedule();return Promise.resolve();}
    clearTimeout(timer);
    flight=Promise.resolve().then(()=>{checkActive(signal);return task();}).then(()=>{
      if(signal?.aborted)return;
      failures=0;lastSuccess=Date.now();nextAt=lastSuccess+interval;state();
    },error=>{
      if(signal?.aborted||error.name==='AbortError')return;
      failures=Math.min(failures+1,8);
      if([401,403].includes(error.status))stopped=true;
      const backoff=Math.min(maxDelay,interval*2**failures);
      blockedUntil=Date.now()+(error.retryAfterMs||0);
      nextAt=Math.max(blockedUntil,Date.now()+backoff+Math.floor(Math.random()*backoff*.1));
      state(error);throw error;
    }).finally(()=>{flight=null;schedule();});
    return flight;
  };
  const tick=()=>{
    if(stopped||signal?.aborted)return;
    if(Date.now()<nextAt){schedule();return;}
    if(doc.hidden||paused()){nextAt=Date.now()+interval;schedule();return;}
    refresh().catch(()=>{});
  };
  const visible=()=>{if(!doc.hidden&&!flight){nextAt=Math.max(Date.now(),blockedUntil,nextAt);schedule();}};
  const stop=()=>{stopped=true;clearTimeout(timer);doc.removeEventListener('visibilitychange',visible);signal?.removeEventListener('abort',stop);};
  doc.addEventListener('visibilitychange',visible);signal?.addEventListener('abort',stop,{once:true});
  if(signal?.aborted)stop();else schedule();
  return {refresh,stop};
}
function pollStatus(element,{lastSuccess,nextAt,error}){
  if(!element)return;
  element.dataset.motionQuiet='';
  element.textContent=error?`${error.message} · ${[401,403].includes(error.status)?'请重新登录后刷新页面':`${Math.max(1,Math.ceil((nextAt-Date.now())/1000))} 秒后重试`}${lastSuccess?' · 上次更新 '+new Date(lastSuccess).toLocaleTimeString():''}`:`已更新 ${new Date(lastSuccess).toLocaleTimeString()}`;
}
function evaluationSearch(path){
  const q=new URLSearchParams(location.search), batch=q.get('batch_id'), task=q.get('automation_id');
  if(batch && /^\d+$/.test(batch))return '?batch_id='+batch;
  if(['/','/read'].includes(path) && task && /^[0-9a-f]{32}$/.test(task))return '?'+new URLSearchParams({automation_id:task,round:q.get('round')||'1'});
  return '';
}
function header(current){
  current = current || location.pathname;
  const existing = document.querySelector('.top');
  if(existing){
    existing.hidden=false;
    Motion.resetMenu(existing);
    existing.querySelectorAll('a').forEach(a=>{const url=new URL(a.href);if(['/','/read','/results','/admin'].includes(url.pathname)){url.search=evaluationSearch(url.pathname);a.href=url.href;}if(url.pathname===current)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');});
    const main=document.querySelector('#pageView main');if(main){main.id ||= 'mainContent';const skip=document.querySelector('.skip-link');if(skip)skip.href='#'+main.id;}
    return;
  }
  const icons = {
    arena:'<path d="M4 5h6v14H4zM14 5h6v14h-6z"/>',
    read:'<path d="M4 4h6l2 2 2-2h6v15h-6l-2 2-2-2H4zM12 6v15"/>',
    results:'<path d="M5 20V12h4v8M10 20V5h4v15M15 20V9h4v11"/>',
    submit:'<path d="m5 16-1 4 4-1L20 7l-3-3ZM14 7l3 3"/>',
    uploads:'<path d="M12 15V4M7 9l5-5 5 5M4 15v4h16v-4"/>',
    workspace:'<rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/><rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/>',
    content:'<path d="m12 4 8 4-8 4-8-4Z"/><path d="m4 12 8 4 8-4M4 16l8 4 8-4"/>',
    jobs:'<path d="m12 4 1.8 4.2L18 10l-4.2 1.8L12 16l-1.8-4.2L6 10l4.2-1.8Z"/><path d="M18 15v4M16 17h4"/>',
    experiments:'<path d="M9 3h6M10 3v6l-5 9a2 2 0 0 0 1.7 3h10.6a2 2 0 0 0 1.7-3l-5-9V3M7.5 15h9"/>',
    automation:'<path d="M20 12a8 8 0 0 1-14 5.3M4 12a8 8 0 0 1 14-5.3"/><path d="M18 3v4h-4M6 21v-4h4"/>',
    settings:'<path d="M4 7h16M4 17h16"/><circle cx="9" cy="7" r="3"/><circle cx="15" cy="17" r="3"/>',
    accounts:'<circle cx="9" cy="8" r="3"/><path d="M3 21v-2a6 6 0 0 1 12 0v2M16 5a3 3 0 0 1 0 6M17 15a5 5 0 0 1 4 4v2"/>',
    operations:'<path d="M7 18h10a4 4 0 0 0 .5-8A6 6 0 0 0 6 9.5 4.3 4.3 0 0 0 7 18Z"/>',
    update:'<circle cx="12" cy="12" r="9"/><path d="M12 16V8M8.5 11.5 12 8l3.5 3.5"/>',
    about:'<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7v1"/>',
    login:'<path d="M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3M10 8l4 4-4 4M14 12H4"/>',
    logout:'<path d="M9 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h3M15 8l4 4-4 4M19 12H9"/>'
  };
  // 每个入口一个独立图标：侧栏收起后只剩图标，重复的图标就分不清了
  const readerLinks = [["/", "擂台对战", "arena"], ["/long-arena", "长篇盲评", "experiments"], ["/read", "单篇打分", "read"], ["/results", "排行榜", "results"], ["/submit", "提交写法", "submit"], ["/uploads", "我的上传", "uploads", "user"]];
  const adminLinks = [["/workspace", "管理工作台", "workspace"], ["/admin", "内容管理", "content"], ["/jobs", "生成任务", "jobs"], ["/experiments", "实验批次", "experiments"], ["/long-context", "长上下文评测", "experiments"], ["/automation", "文本学习", "automation"], ["/users", "账户管理", "accounts"], ["/settings", "系统设置", "settings"]];
  const icon = name => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">${icons[name]}</svg>`;
  const link = ([h,l,i,gate]) => `<a href="${h}" aria-label="${l}" ${gate?`data-${gate}-link hidden`:''} ${h===current?'aria-current="page"':""}>${icon(i)}<span>${l}</span></a>`;
  const el = document.createElement("header"); el.className = "top";
  el.innerHTML = `<div class="in"><a class="brand" href="/" aria-label="擂台首页">${icon("read")}<span id="siteName">novel-blind-eval</span></a>
    <div class="workspace-label">小说盲评工作室</div><button class="menu-toggle" aria-expanded="false" aria-controls="sidebarNav">菜单</button>
    <div class="sidebar-nav" id="sidebarNav">
    <nav class="nav" id="mainNav" aria-label="主导航">${readerLinks.map(link).join("")}<div class="nav-label" data-admin-link hidden>管理</div>${adminLinks.map(([h,l,i]) => link([h,l,i,"admin"])).join("")}<div id="localNav" hidden></div></nav>
    <nav class="nav nav-end" aria-label="其他">${link(["/about", "关于项目", "about"])}</nav>
    <nav class="account-nav" id="accountNav" aria-label="账户"></nav></div>
    <div class="sidebar-foot"><strong>让好故事，被认真看见。</strong><span>阅读 · 比较 · 慢慢改进</span></div></div>`;
  const fold=document.createElement("button"), foldKey="novel-blind-eval_sidebar";
  fold.type="button";fold.className="sidebar-toggle";fold.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="m15 6-6 6 6 6"/></svg>';
  const setFold=collapsed=>{document.documentElement.classList.toggle("sidebar-collapsed",collapsed);fold.setAttribute("aria-expanded",String(!collapsed));fold.title=collapsed?"展开侧边栏":"收起侧边栏";fold.setAttribute("aria-label",fold.title);};
  try{setFold(localStorage.getItem(foldKey)==="collapsed");}catch(e){setFold(false);}
  fold.addEventListener("click",()=>{const collapsed=!document.documentElement.classList.contains("sidebar-collapsed");document.documentElement.classList.add("sidebar-anim");setFold(collapsed);try{localStorage.setItem(foldKey,collapsed?"collapsed":"open");}catch(e){}});
  el.append(fold);
  el.querySelectorAll('a[href="/"],a[href="/read"],a[href="/results"],a[href="/admin"]').forEach(a => {const url=new URL(a.href);url.search=evaluationSearch(url.pathname);a.href=url.href;});
  document.body.prepend(el);
  const main = document.querySelector("main");
  if(main){main.id ||= "mainContent";const skip=document.createElement("a");skip.className="skip-link";skip.href="#"+main.id;skip.textContent="跳到主要内容";document.body.prepend(skip);}
  const toggle=el.querySelector(".menu-toggle");
  toggle.addEventListener("click",()=>Motion.menu(el,toggle.getAttribute("aria-expanded")!=="true"));
  new MutationObserver(()=>{toggle.textContent=toggle.getAttribute("aria-expanded")==="true"?"关闭":"菜单";}).observe(toggle,{attributes:true,attributeFilter:["aria-expanded"]});
  // 点菜单外（包括遮罩，遮罩是 header 的伪元素，点中时 target 就是 header 本身）收起手机菜单
  document.addEventListener("click",e=>{if(el.classList.contains("menu-open") && (e.target===el || !el.contains(e.target)))Motion.menu(el,false);});
  const narrow=matchMedia('(max-width:1000px)');
  narrow.addEventListener('change',()=>Motion.resetMenu(el));
  el.addEventListener("keydown",e=>{if(e.key==="Escape" && el.classList.contains("menu-open")){Motion.menu(el,false);toggle.focus();}});
  // 收起成图标栏时，悬停或键盘聚焦立刻显示名称（原生 title 要等一秒左右）
  const tip=document.createElement("div");tip.className="rail-tip";tip.hidden=true;tip.setAttribute("aria-hidden","true");document.body.append(tip);
  const hideTip=()=>{tip.hidden=true;};
  const showTip=e=>{
    const t=e.target.closest?.(".in a[aria-label], .in button[aria-label]");
    if(!t || !document.documentElement.classList.contains("sidebar-collapsed") || narrow.matches)return hideTip();
    const r=t.getBoundingClientRect();tip.textContent=t.getAttribute("aria-label");
    tip.style.top=(r.top+r.height/2)+"px";tip.style.left=(r.right+10)+"px";tip.hidden=false;
  };
  el.addEventListener("mouseover",showTip);el.addEventListener("focusin",showTip);
  el.addEventListener("mouseleave",hideTip);el.addEventListener("focusout",hideTip);el.addEventListener("scroll",hideTip,true);fold.addEventListener("click",hideTip);
  let localMode=false;
  const configReady = api("/api/config");
  configReady.then(c=>{localMode=c.storage_backend==='local';updateHeaderSession();}).catch(()=>{});
  configReady.then(c => { $("#siteName").textContent = c.site_name; $("#siteName").title = c.site_name; document.title = document.title.replace("novel-blind-eval", c.site_name); if(c.preview){const badge=document.createElement("div");badge.className="preview-banner";badge.textContent="界面预览 · 使用模拟云盘，未连接真实账号";document.body.prepend(badge);} }).catch(() => {});
  updateHeaderSession=()=>{const {user}=sessionState;
    const keyState=adminAccess.state();
    el.querySelectorAll('[data-admin-link]').forEach(a => a.hidden = keyState.configured?!keyState.verified:user?.role !== 'admin');
    el.querySelectorAll('[data-user-link]').forEach(a => a.hidden = !user);
    const pending = user?.needs_username, name = pending ? '待设置用户名' : user?.username || '', caption = pending ? '请补设用户名' : '账户设置';
    $('#accountNav').innerHTML = user ? `<a class="account-link" href="/account" aria-label="${caption}（${esc(name)}）" ${current==='/account'?'aria-current="page"':''}><span class="avatar" aria-hidden="true">${esc(pending ? "?" : ([...name][0] || "?").toUpperCase())}</span><span class="account-text"><span class="account-name">${esc(name)}</span><span class="account-caption">${caption}</span></span></a><button class="account-logout" id="logoutBtn" aria-label="退出登录">${icon("logout")}<span>退出</span></button>` : `<a class="account-link" href="/login" aria-label="登录 / 注册">${icon("login")}<span class="account-text">登录 / 注册</span></a>`;
    $('#logoutBtn')?.addEventListener('click', async () => { try{ await api('/api/auth/logout', {method:'POST'}); location.replace('/login'); }catch(e){ toast(e.message); } });
    if(keyState.configured){const state=document.createElement('a');state.href='/settings#security';state.className='meta';state.textContent=keyState.verified?'管理员密钥已启用 · 更换 / 清除':'管理员密钥待验证 · 配置 / 清除';$('#accountNav').append(state);}
    $('#localNav').hidden=!(localMode&&(keyState.configured?keyState.verified:user?.role==='admin'));
    $('#localNav').innerHTML=[['/operations','云端运维','operations'],['/update','版本更新','update']].map(link).join('');
  };
  function sessionFailed(){
    updateHeaderSession();
    const notice=document.createElement('div');notice.className='meta';notice.id='sessionRetryNotice';
    notice.innerHTML='<p>账户状态暂时无法读取，现有登录状态保留。</p><button class="ghost" type="button">重试账户状态</button><p><a href="/settings">管理员维护</a></p>';
    $('#accountNav').append(notice);
    notice.querySelector('button').onclick=async e=>{
      // A failed page may need both identity and its protected data reloaded.
      // Let its scoped controller handle one retry before falling back to the shell.
      if(!document.dispatchEvent(new Event('nbe:retry-session',{cancelable:true})))return;
      e.target.disabled=true;try{await refreshSession();}catch{sessionFailed();}
    };
  }
  updateHeaderSession();
  sessionReady.then(updateHeaderSession).catch(sessionFailed);
}

// Persistent shell with lazy page controllers; no framework or build-time dependency.
const App = (()=>{
  const routes=new Set(['/human-ai-inventory','/model-evolution','/long-arena','/','/read','/results','/submit','/admin','/about','/account','/users','/settings','/workspace','/jobs','/library','/automation','/integrations','/operations','/update','/experiments','/long-context','/participate','/uploads']);
  const adminPages=new Set(['/human-ai-inventory','/model-evolution','/admin','/users','/settings','/workspace','/jobs','/library','/automation','/integrations','/operations','/update','/experiments','/long-context']);
  const access=typeof adminAccess==='undefined'?null:adminAccess;
  const templates=new Map(), controllersCache=new Map(), dirty=new Set();
  let navigation=null, active=null, activeMotion=null, sequence=0, index=history.state?.appIndex || 0, restoring=false;
  history.replaceState({...history.state,appIndex:index},'');
  const revision=document.querySelector('meta[name="app-revision"]')?.content || '';
  function root(){
    let r=document.querySelector('#pageView');
    if(!r){r=document.createElement('div');r.id='pageView';const nodes=[...document.body.children].filter(e=>e.tagName!=='SCRIPT');document.body.prepend(r);r.append(...nodes);}
    return r;
  }
  function mount(controller){
    active?.abort();
    const lifetime=new AbortController(), r=root(), timers=new Set();active=lifetime;dirty.clear();
    const on=(target,event,fn,opts={})=>target.addEventListener(event,fn,{...(typeof opts==='boolean'?{capture:opts}:opts),signal:lifetime.signal});
    const localDocument=new Proxy(document,{get(target,key){
      if(key==='querySelector')return s=>r.querySelector(s);
      if(key==='querySelectorAll')return s=>r.querySelectorAll(s);
      if(key==='getElementById')return id=>r.querySelector('#'+CSS.escape(id));
      if(key==='addEventListener')return (event,fn,opts)=>on(document,event,fn,opts);
      const v=Reflect.get(target,key,target);return typeof v==='function'?v.bind(target):v;
    }});
    lifetime.signal.addEventListener('abort',()=>{timers.forEach(id=>{clearTimeout(id);clearInterval(id);});r.querySelectorAll('dialog[open]').forEach(d=>d.close());});
    const schedule=(fn,delay,repeat)=>{const id=(repeat?window.setInterval:window.setTimeout)(()=>{if(!repeat)timers.delete(id);if(!lifetime.signal.aborted)fn();},delay);timers.add(id);return id;};
    const scopedApi=async(path,opts={})=>{
      const button=opts.method&&opts.method!=='GET'&&document.activeElement?.matches('button')?document.activeElement:null;
      const busy=button?setTimeout(()=>{if(!lifetime.signal.aborted){button.classList.add('request-pending');button.setAttribute('aria-busy','true');}},250):null;
      try{const result=await api(path,{...opts,signal:opts.signal || lifetime.signal});if(lifetime.signal.aborted)throw new DOMException('Page left','AbortError');return result;}
      finally{clearTimeout(busy);button?.classList.remove('request-pending');button?.removeAttribute('aria-busy');}
    };
    on(r,'input',e=>{if(e.target.closest('[data-unsaved]'))dirty.add(e.target);});
    const guardDialog=(e,dialog)=>{if(dialog&&[...dirty].some(el=>dialog.contains(el))&&!confirm('弹窗中有尚未保存的内容，放弃这些修改？'))e.preventDefault();};
    on(r,'submit',e=>{if(e.target.getAttribute('method')==='dialog')guardDialog(e,e.target.closest('dialog'));});
    on(r,'cancel',e=>guardDialog(e,e.target),{capture:true});
    on(r,'close',e=>{if(e.target.tagName==='DIALOG')dirty.forEach(el=>{if(e.target.contains(el))dirty.delete(el);});},{capture:true});
    activeMotion=Motion.scope(r,lifetime.signal);
    document.querySelectorAll('head style,head link[rel="stylesheet"]').forEach(e=>{if(!e.hasAttribute('data-app-fonts')&&(e.tagName==='STYLE'||!new URL(e.href).pathname.endsWith('/app.css')))e.dataset.pageStyle='';});
    const ready=access?.state().configured&&adminPages.has(location.pathname)?access.validate(lifetime.signal):sessionConfirmed?Promise.resolve(sessionState):refreshSession();
    ready.catch(()=>{});
    const context={motion:activeMotion,$:s=>r.querySelector(s),api:scopedApi,document:localDocument,header,sessionReady:ready,adminAccess:access,on,
      poll:(task,options={})=>createReadPoll(task,{...options,signal:lifetime.signal,document:localDocument}),pollStatus,
      setTimeout:(fn,ms)=>schedule(fn,ms,false),setInterval:(fn,ms)=>schedule(fn,ms,true),
      toast:(...args)=>{if(!lifetime.signal.aborted)toast(...args);},signal:lifetime.signal};
    const controlled=controller(context);activeMotion.enter(r.querySelector('main'),'page');
    Promise.resolve(controlled).catch(e=>{if(e.name!=='AbortError'&&!lifetime.signal.aborted)toast(e.message,6000);});
  }
  async function template(url,signal){
    const key=url.pathname+url.search;
    const keyMode=access?.state().configured&&adminPages.has(url.pathname)&&url.pathname!=='/settings',stamp=access?.state().epoch;
    if(!keyMode&&templates.has(key))return templates.get(key);
    const endpoint=keyMode?'/api/admin/page?path='+encodeURIComponent(url.pathname):key;
    const {response,data:html}=await fetchDecoded(endpoint,{credentials:'same-origin',cache:'no-store',signal,headers:{'X-Page-Navigation':'1',...(keyMode?access.headers():{})},...(keyMode?{redirect:'error'}:{})},r=>r.text());
    if(keyMode){if(stamp!==access.state().epoch)throw pageAbort();if(response.status===401)access.reject(stamp);if(response.ok)access.accept(stamp);}
    if(!response.ok)throw new Error(response.status===401?(keyMode?'管理员 API 密钥无效，请在系统设置重新配置或清除':'登录已过期，请重新登录'):`页面加载失败（HTTP ${response.status}）`);
    if(!/^text\/html(?:\s*;|$)/i.test(response.headers.get('Content-Type')||''))throw new Error('页面返回格式异常，当前页面已保留。请重试或进入登录 / 系统设置检查服务状态。');
    const doc=new DOMParser().parseFromString(html,'text/html');
    if(!doc.querySelector('main'))throw new Error('页面内容不完整，当前页面已保留，请稍后重试。');
    if(new URL(response.url).pathname==='/login'){const error=new Error('请重新登录');error.login=true;throw error;}
    const nextRevision=doc.querySelector('meta[name="app-revision"]')?.content || '';
    if(revision&&!nextRevision)throw new Error('页面缺少版本信息，当前页面已保留，请稍后重试。');
    if(nextRevision!==revision){const error=new Error('正在载入更新后的版本');error.updated=true;throw error;}
    const value={doc,url:new URL(response.headers.get('X-Page-Target') || (keyMode?key:response.url),location.href)};
    if(value.url.origin!==location.origin||!routes.has(value.url.pathname))throw new Error('页面目标无效，当前页面已保留');
    if(keyMode){value.url.search=url.search;return value;}
    if(templates.size>=12)templates.delete(templates.keys().next().value);
    templates.set(key,value);return value;
  }
  async function pageControllers(doc,signal){
    return Promise.all([...doc.querySelectorAll('body script')].map(async script=>{
      const src=script.getAttribute('src');if(!src)return script.textContent;
      const path=new URL(src,location.href).pathname;
      if(path==='/static/app.js'||path==='/static/motion.js'||path==='/static/mail-settings.js'&&typeof MailSettingsEditor!=='undefined')return '';
      if(controllersCache.has(src))return controllersCache.get(src);
      const {response,data:code}=await fetchDecoded(src,{signal},r=>r.text());
      if(!response.ok)throw new Error('页面脚本加载失败，请刷新重试');
      controllersCache.set(src,code);return code;
    }));
  }
  async function navigate(href,{replace=false,pop=false}={}){
    const url=new URL(href,location.href);
    if(url.origin!==location.origin||!routes.has(url.pathname)){location.assign(url.href);return;}
    if(dirty.size && !confirm('当前页面有尚未保存的设置，离开此页？'))return false;
    navigation?.abort();navigation=new AbortController();
    const navSignal=navigation.signal, turn=++sequence;
    const loading=setTimeout(()=>{if(turn===sequence)document.documentElement.classList.add('page-loading');},250);
    try{
      // Check authentication/version even when the page template came from memory.
      const prepared=template(url,navSignal).then(async next=>({...next,controllers:await pageControllers(next.doc,navSignal)}));
      const keyMode=access?.state().configured&&adminPages.has(url.pathname),stamp=access?.state().epoch;
      const [next,auth]=await Promise.all([prepared,keyMode?null:fetchDecoded('/api/auth/me',{credentials:'same-origin',cache:'no-store',signal:navSignal})]);
      if(turn!==sequence)return;
      if(keyMode){if(stamp!==access.state().epoch)throw pageAbort();}
      else{
        const {response:authResponse,data:nextSession}=auth;
        if(authResponse.headers.get('X-App-Revision') && authResponse.headers.get('X-App-Revision')!==revision){const error=new Error('正在载入更新后的版本');error.updated=true;throw error;}
        if(!authResponse.ok)throw new Error('无法确认登录状态，请稍后重试');
        if(turn!==sequence)return;acceptSession(nextSession);
        if(!sessionState.user&&!['/about','/settings'].includes(next.url.pathname)){location.assign('/login?next='+encodeURIComponent(url.pathname+url.search));return;}
        if(adminPages.has(next.url.pathname)&&next.url.pathname!=='/settings'&&sessionState.user?.role!=='admin')throw new Error('此页面需要管理员账户');
      }
      if(turn!==sequence)return;
      const doc=next.doc.cloneNode(true), r=root();
      const pageScripts=[...doc.querySelectorAll('body script')];pageScripts.forEach(s=>s.remove());
      const controllers=next.controllers;
      if(turn!==sequence)return;
      active?.abort();
      document.querySelectorAll('[data-page-style]').forEach(e=>e.remove());
      doc.querySelectorAll('head style,head link[rel="stylesheet"]').forEach(e=>{if(e.tagName==='LINK'&&new URL(e.getAttribute('href'),location.href).pathname==='/static/app.css')return;const copy=document.importNode(e,true);copy.dataset.pageStyle='';document.head.append(copy);});
      const view=document.createElement('div');view.id='pageView';view.append(...[...doc.body.childNodes].map(n=>document.importNode(n,true)));r.replaceWith(view);
      if(!pop){if(!replace)index++;history[replace?'replaceState':'pushState']({appIndex:index},'',next.url.pathname+next.url.search+(url.hash||next.url.hash));}
      document.title=doc.title;dirty.clear();
      for(const code of controllers){
        if(!code)continue;
        const copy=document.createElement('script');copy.textContent=code;document.body.append(copy);copy.remove();
      }
      window.scrollTo(0,0);
      const heading=view.querySelector('h1');if(heading){heading.tabIndex=-1;heading.focus({preventScroll:true});}
      return true;
    }catch(e){if(turn===sequence&&e.name!=='AbortError'){if(e.login)location.assign('/login?next='+encodeURIComponent(url.pathname+url.search));else if(e.updated)location.assign(url.href);else toast(e.message,6000);}}finally{clearTimeout(loading);if(turn===sequence)document.documentElement.classList.remove('page-loading');}
  }
  document.addEventListener('click',e=>{
    const link=e.target.closest('a[href]');if(!link||e.defaultPrevented||e.button||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey||link.target)return;
    const url=new URL(link.href);
    if(access?.state().configured&&url.origin===location.origin&&url.pathname.startsWith('/api/admin/')){
      e.preventDefault();
      const lifetime=active?.signal;
      api(url.pathname+url.search,{signal:lifetime,responseType:'blob'}).then(blob=>{
        checkActive(lifetime);
        const objectUrl=URL.createObjectURL(blob),anchor=document.createElement('a');anchor.href=objectUrl;
        anchor.download=link.download||url.searchParams.get('name')||'training-export.jsonl';anchor.click();setTimeout(()=>URL.revokeObjectURL(objectUrl),1000);
      }).catch(err=>{if(err.name!=='AbortError')toast(err.message,6000);});return;
    }
    if(link.hasAttribute('download')||url.origin!==location.origin||!routes.has(url.pathname)||url.hash&&url.pathname===location.pathname&&url.search===location.search)return;
    e.preventDefault();navigate(url.href);
  });
  window.addEventListener('popstate',async e=>{if(restoring){restoring=false;return;}const target=e.state?.appIndex;if(target===undefined){location.reload();return;}const previous=index;const changed=await navigate(location.href,{pop:true});if(changed)index=target;else if(previous!==target){restoring=true;history.go(previous-target);}});
  window.addEventListener('beforeunload',e=>{if(dirty.size){e.preventDefault();e.returnValue='';}});
  window.addEventListener('pagehide',()=>{navigation?.abort();active?.abort();templates.clear();});
  window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
  return {mount,navigate,get motion(){return activeMotion;},saved:(scope)=>{for(const el of dirty)if(!scope||scope.contains(el))dirty.delete(el);},get signal(){return active?.signal;}};
})();

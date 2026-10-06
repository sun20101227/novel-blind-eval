// 各页面共用的小工具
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
  t.textContent = m; t.hidden = false; clearTimeout(t._h); t._h = setTimeout(() => t.hidden = true, ms);
}
function accessToken(){ try{ return localStorage.getItem("novel-blind-eval_access") || ""; }catch(e){ return ""; } }
let sessionState = {user:null, csrf:""};
const sessionReady = fetch('/api/auth/me', {credentials:'same-origin'}).then(async r => {
  if(r.status===503) return sessionState;
  if(!r.ok) throw new Error('无法读取登录状态');
  sessionState = await r.json(); return sessionState;
});
sessionReady.catch(() => {});
async function api(path, opts = {}){
  await sessionReady;
  const batch = new URLSearchParams(location.search).get('batch_id');
  if(batch && /^\d+$/.test(batch) && !/[?&]batch_id=/.test(path) && /^\/api\/(next|judge|battle|arena|results|admin\/(preferences|summarize|generation|generate-all|variants|training-export))([/?]|$)/.test(path))
    path += (path.includes('?') ? '&' : '?') + 'batch_id=' + batch;
  for(let tries = 0; ; tries++){
    const headers = {"Content-Type": "application/json", "X-Access-Token": accessToken(), "X-CSRF-Token":sessionState.csrf, ...(opts.headers || {})};
    const r = await fetch(path, {...opts, headers, body: opts.body ? JSON.stringify(opts.body) : undefined, credentials: "same-origin"});
    let data = {};
    try{ data = await r.json(); }catch(e){}
    // 私有部署：第一次访问要输入读者口令，存在本机浏览器里
    if(r.status === 403 && data.error === '需要读者口令' && tries < 3){
      const t = prompt(tries ? "口令不对，请重新输入读者口令" : "这个网站只对受邀读者开放，请输入读者口令");
      if(t === null) throw new Error("需要读者口令");
      try{ localStorage.setItem("novel-blind-eval_access", t.trim()); }catch(e){}
      continue;
    }
    if(r.status === 401 && !path.startsWith('/api/auth/') && location.pathname !== '/login' && location.pathname !== '/settings'){
      location.replace('/login?next=' + encodeURIComponent(location.pathname + location.search));
    }
    if(!r.ok){ const e = new Error(data.error || ("请求失败：" + r.status)); e.status = r.status; throw e; }
    return data;
  }
}
function header(current){
  current = current || location.pathname;
  const icons = {
    arena:'<path d="M4 5h6v14H4zM14 5h6v14h-6z"/>',
    read:'<path d="M4 4h6l2 2 2-2h6v15h-6l-2 2-2-2H4zM12 6v15"/>',
    results:'<path d="M5 20V12h4v8M10 20V5h4v15M15 20V9h4v11"/>',
    submit:'<path d="m5 16-1 4 4-1L20 7l-3-3ZM14 7l3 3"/>',
    admin:'<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M4 10h16M10 10v10"/>',
    settings:'<path d="M4 7h16M4 17h16"/><circle cx="9" cy="7" r="3"/><circle cx="15" cy="17" r="3"/>',
    services:'<path d="M8 3v5M16 3v5M6 8h12v4a6 6 0 0 1-12 0ZM12 18v3"/>',
    about:'<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7v1"/>'
  };
  const links = [["/", "擂台对战", "arena"], ["/read", "单篇打分", "read"], ["/results", "排行榜", "results"], ["/submit", "提交写法", "submit"], ["/admin", "内容管理", "admin"], ["/experiments", "实验批次", "admin"], ["/settings", "系统设置", "settings"], ["/about", "关于项目", "about"]];
  const icon = name => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">${icons[name]}</svg>`;
  const el = document.createElement("header"); el.className = "top";
  el.innerHTML = `<div class="in"><a class="brand" href="/">${icon("read")}<span id="siteName">novel-blind-eval</span></a>
    <div class="workspace-label">小说盲评工作室</div><button class="menu-toggle" aria-expanded="false" aria-controls="sidebarNav">菜单</button>
    <div class="sidebar-nav" id="sidebarNav">
    <nav class="nav" id="mainNav" aria-label="主导航">${links.map(([h,l,i],n) => `${n===4?'<div class="nav-label">工作空间</div>':""}${h==='/settings'?`<a href="/integrations" data-admin-link hidden ${current==='/integrations'?'aria-current="page"':""}>${icon('services')}<span>邮件与服务</span></a>`:''}<a href="${h}" ${h===current?'aria-current="page"':""}>${icon(i)}<span>${l}</span></a>`).join("")}<div id="localNav" hidden></div></nav>
    <nav class="account-nav" id="accountNav" aria-label="账户"></nav></div>
    <div class="sidebar-foot"><strong>让好故事，被认真看见。</strong><span>阅读 · 比较 · 慢慢改进</span><span class="meta" id="topMeta"></span></div></div>`;
  const batch = new URLSearchParams(location.search).get('batch_id');
  if(batch && /^\d+$/.test(batch)){
    el.querySelectorAll('a[href="/"],a[href="/read"],a[href="/results"],a[href="/admin"]').forEach(a => a.href += '?batch_id=' + batch);
  }
  document.body.prepend(el);
  const main = document.querySelector("main");
  if(main){main.id ||= "mainContent";const skip=document.createElement("a");skip.className="skip-link";skip.href="#"+main.id;skip.textContent="跳到主要内容";document.body.prepend(skip);}
  const toggle=el.querySelector(".menu-toggle");
  toggle.addEventListener("click",()=>{const open=el.classList.toggle("menu-open");toggle.setAttribute("aria-expanded",String(open));});
  el.addEventListener("keydown",e=>{if(e.key==="Escape" && el.classList.contains("menu-open")){el.classList.remove("menu-open");toggle.setAttribute("aria-expanded","false");toggle.focus();}});
  const configReady = api("/api/config");
  configReady.then(c => { $("#siteName").textContent = c.site_name; $("#siteName").title = c.site_name; document.title = document.title.replace("novel-blind-eval", c.site_name); if(c.preview){const badge=document.createElement("div");badge.className="preview-banner";badge.textContent="界面预览 · 使用模拟云盘，未连接真实账号";document.body.prepend(badge);} }).catch(() => {});
  sessionReady.then(({user}) => {
    el.querySelectorAll('[data-admin-link]').forEach(a => a.hidden = user?.role !== 'admin');
    $('#accountNav').innerHTML = user ? `<a href="/account" ${current==='/account'?'aria-current="page"':''}><span class="account-name">${esc(user.username)}</span><span class="account-caption">账户设置</span></a><button class="link" id="logoutBtn">退出登录</button>` : '<a href="/login">登录 / 注册</a>';
    $('#logoutBtn')?.addEventListener('click', async () => { try{ await api('/api/auth/logout', {method:'POST'}); location.replace('/login'); }catch(e){ toast(e.message); } });
  }).catch(() => {});
  Promise.all([configReady, sessionReady]).then(([c, {user}]) => {
    if(c.storage_backend === 'local' && user?.role === 'admin'){
      $('#localNav').hidden = false;
      $('#localNav').innerHTML = [['/operations','云端运维'],['/update','版本更新']].map(([h,l])=>`<a href="${h}" ${h===current?'aria-current="page"':''}>${icon('settings')}<span>${l}</span></a>`).join('');
    }
  }).catch(() => {});
}

// 各页面共用的小工具
const $ = s => document.querySelector(s);
const esc = t => String(t ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
function toast(m, ms = 2800){
  let t = $("#toast"); if(!t){ t = document.createElement("div"); t.id = "toast"; document.body.appendChild(t); }
  t.textContent = m; t.hidden = false; clearTimeout(t._h); t._h = setTimeout(() => t.hidden = true, ms);
}
function accessToken(){ try{ return localStorage.getItem("rw_access") || ""; }catch(e){ return ""; } }
let sessionState = {user:null, csrf:""};
const sessionReady = fetch('/api/auth/me', {credentials:'same-origin'}).then(async r => {
  if(!r.ok) throw new Error('无法读取登录状态');
  sessionState = await r.json(); return sessionState;
});
sessionReady.catch(() => {});
async function api(path, opts = {}){
  await sessionReady;
  for(let tries = 0; ; tries++){
    const headers = {"Content-Type": "application/json", "X-Access-Token": accessToken(), "X-CSRF-Token":sessionState.csrf, ...(opts.headers || {})};
    const r = await fetch(path, {...opts, headers, body: opts.body ? JSON.stringify(opts.body) : undefined, credentials: "same-origin"});
    let data = {};
    try{ data = await r.json(); }catch(e){}
    // 私有部署：第一次访问要输入读者口令，存在本机浏览器里
    if(r.status === 403 && data.error === '需要读者口令' && tries < 3){
      const t = prompt(tries ? "口令不对，请重新输入读者口令" : "这个网站只对受邀读者开放，请输入读者口令");
      if(t === null) throw new Error("需要读者口令");
      try{ localStorage.setItem("rw_access", t.trim()); }catch(e){}
      continue;
    }
    if(r.status === 401 && !path.startsWith('/api/auth/') && location.pathname !== '/login'){
      location.replace('/login?next=' + encodeURIComponent(location.pathname));
    }
    if(!r.ok){ const e = new Error(data.error || ("请求失败：" + r.status)); e.status = r.status; throw e; }
    return data;
  }
}
function header(current){
  const links = [["/", "擂台对战"], ["/read", "单篇打分"], ["/results", "排行榜"], ["/submit", "提交写法"], ["/about", "关于"]];
  const el = document.createElement("header"); el.className = "top";
  el.innerHTML = `<div class="in"><a class="brand" href="/" id="siteName"><span class="brand-mark" aria-hidden="true">✳</span> 人味擂台</a><p class="brand-caption">让文字，回到人的感受。</p>
    <nav class="nav">${links.map(([h, l]) => `<a href="${h}" ${h === current ? 'aria-current="page"' : ""}>${l}</a>`).join("")}</nav>
    <span class="grow"></span><span class="meta" id="topMeta"></span><div class="account-nav" id="accountNav"></div></div>`;
  document.body.prepend(el);
  document.body.classList.add('with-sidebar');
  api("/api/config").then(c => { $("#siteName").innerHTML = `<span class="brand-mark" aria-hidden="true">✳</span> ${esc(c.site_name)}`; document.title = document.title.replace("人味擂台", c.site_name); }).catch(() => {});
  sessionReady.then(({user}) => {
    $('#accountNav').innerHTML = user ? `${user.role === 'admin' ? '<a href="/admin">管理工作台</a><a href="/settings">服务设置</a><a href="/operations">云端运维</a><a href="/update">版本更新</a>' : ''}<a href="/account">${esc(user.username)} · 账户</a><button class="link" id="logoutBtn">退出登录</button>` : '<a href="/login">登录 / 注册</a>';
    $('#logoutBtn')?.addEventListener('click', async () => { try{ await api('/api/auth/logout', {method:'POST'}); location.replace('/login'); }catch(e){ toast(e.message); } });
  }).catch(() => {});
}

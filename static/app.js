// 各页面共用的小工具
const $ = s => document.querySelector(s);
const esc = t => String(t ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
function toast(m, ms = 2800){
  let t = $("#toast"); if(!t){ t = document.createElement("div"); t.id = "toast"; document.body.appendChild(t); }
  t.textContent = m; t.hidden = false; clearTimeout(t._h); t._h = setTimeout(() => t.hidden = true, ms);
}
function accessToken(){ try{ return localStorage.getItem("rw_access") || ""; }catch(e){ return ""; } }
async function api(path, opts = {}){
  for(let tries = 0; ; tries++){
    const headers = {"Content-Type": "application/json", "X-Access-Token": accessToken(), ...(opts.headers || {})};
    const r = await fetch(path, {...opts, headers, body: opts.body ? JSON.stringify(opts.body) : undefined, credentials: "same-origin"});
    let data = {};
    try{ data = await r.json(); }catch(e){}
    // 私有部署：第一次访问要输入读者口令，存在本机浏览器里
    if(r.status === 403 && tries < 3){
      const t = prompt(tries ? "口令不对，请重新输入读者口令" : "这个网站只对受邀读者开放，请输入读者口令");
      if(t === null) throw new Error("需要读者口令");
      try{ localStorage.setItem("rw_access", t.trim()); }catch(e){}
      continue;
    }
    if(!r.ok){ const e = new Error(data.error || ("请求失败：" + r.status)); e.status = r.status; throw e; }
    return data;
  }
}
function header(current){
  const links = [["/try", "试用调教"], ["/", "擂台对战"], ["/read", "单篇打分"], ["/results", "排行榜"], ["/submit", "提交写法"], ["/about", "关于"]];
  const el = document.createElement("header"); el.className = "top";
  el.innerHTML = `<div class="in"><a class="brand" href="/" id="siteName">人味擂台</a>
    <nav class="nav">${links.map(([h, l]) => `<a href="${h}" ${h === current ? 'aria-current="page"' : ""}>${l}</a>`).join("")}</nav>
    <span class="grow"></span><span class="meta" id="topMeta"></span></div>`;
  document.body.prepend(el);
  api("/api/config").then(c => { $("#siteName").textContent = c.site_name; document.title = document.title.replace("人味擂台", c.site_name); }).catch(() => {});
}

App.mount(({ $, api, document, header, sessionReady, setInterval, setTimeout, toast, on }) => {
header("");
let token = sessionStorage.getItem("novel-blind-eval_admin") || "", current = null, candidate = "";
const adminApi = (path, opts = {}) => api(path, {...opts, headers:{"X-Admin-Token":token}});
const mailEditor = new MailSettingsEditor($("#mailSettings"), adminApi);
const fields = [
  ["SITE_NAME","网站名称","text"],["LLM_BASE_URL","模型 API 地址","url"],["LLM_MODEL","模型名称","text"],
  ["LLM_TEMPERATURE","生成温度","number"],["LLM_CONCURRENCY","同时生成篇数（1–10）","number"],
  ["LLM_TIMEOUT","模型超时秒数（10–600）","number"],["CHAPTER_CHARS","生成章节字数","number"],
  ["EXCERPT_CHARS","读者看到的片段字数","number"],["CONTEXT_CHARS","续写前文字数","number"],
  ["CONT_MAX_CHARS","续写章节最大字数","number"],["REVEAL_AFTER","单篇每几次揭晓（0 为关闭）","number"],
  ["ARENA_MIN_SECONDS","擂台最低阅读秒数","number"],["SUBMIT_LIMIT_PER_DAY","每日提交次数","number"],
  ["RATE_LIMIT_PER_MIN","每分钟请求上限","number"]
];

function showSection(name, updateUrl=false){
  const tab=[...document.querySelectorAll('[data-section]')].find(el=>el.dataset.section===name);
  if(!tab || tab.disabled)name='storage';
  document.querySelectorAll("[data-panel]").forEach(el=>el.classList.toggle("settings-active",el.dataset.panel===name));
  document.querySelectorAll("[data-section]").forEach(el=>{if(el.dataset.section===name)el.setAttribute("aria-current","page");else el.removeAttribute("aria-current");});
  const selected=$('[data-section][aria-current]'), nav=$('.settings-nav');
  nav.scrollLeft += selected.getBoundingClientRect().left - nav.getBoundingClientRect().left - (nav.clientWidth-selected.offsetWidth)/2;
  if(updateUrl)history.replaceState(history.state,'','#'+name);

  if(name==='import')loadBooks().catch(e=>toast(e.message));
  if(name==='downloads')loadDownloads().catch(e=>$('#downloadNotice').textContent=e.message);
}

const downloadRoot='/api/admin/system/downloads';
const downloadLabels={queued:'等待下载',running:'正在采集',saved:'已存云盘',failed:'下载失败',interrupted:'已中断',cancelled:'已取消'};
let downloadsLoading=false, downloadsConfigured=false, downloadSignature='', downloadChecked=false;
async function loadDownloads(){
  if(downloadsLoading)return;downloadsLoading=true;
  try{
    const r=await adminApi(downloadRoot);
    downloadsConfigured=r.configured;
    $('#downloadSubmit').disabled=!r.configured;
    if(!downloadChecked){
      $('#downloadBadge').textContent=r.configured?'已配置 · 待检测':'未配置';
      $('#downloadConnection').textContent=r.configured?'已配置采集服务。点击“检查采集服务”查看连通性和允许的域名。':'尚未配置采集服务。请按部署说明完成配置，现有 TXT 上传功能仍可使用。';
    }
    $('#downloadCounts').textContent=Object.entries(downloadLabels).map(([k,v])=>`${v} ${r.counts[k]||0}`).join(' · ')+'。显示最近 100 个任务；运行中的单本任务最多等待 10 分钟。';
    const signature=JSON.stringify(r.items);
    if(signature===downloadSignature)return;downloadSignature=signature;
    $('#downloadTasks').innerHTML=r.items.map(t=>`<article class="download-task" data-state="${esc(t.status)}"><div class="download-task-heading"><strong>${esc(t.title)}</strong><span class="mini-badge">${esc(downloadLabels[t.status]||t.status)}</span></div><p class="download-url">${esc(t.url)}</p><p>${esc(t.message||'已排队，等待采集服务处理')}</p><p class="meta">尝试 ${t.attempts} 次${t.bytes?` · ${(t.bytes/1024).toFixed(1)} KiB · 识别到 ${t.chapters} 个有效章节`:''}</p><div class="download-actions">${t.status==='queued'?`<button class="ghost" data-download-action="cancel" data-id="${esc(t.id)}">取消排队</button>`:''}${['failed','interrupted','cancelled'].includes(t.status)?`<button class="ghost" data-download-action="retry" data-id="${esc(t.id)}">重新下载</button>`:''}${t.file_id?`<button class="ghost" data-download-preview="${esc(t.file_id)}">预览原文</button><button class="solid" data-download-import="${esc(t.file_id)}">设置导入参数</button>`:''}</div></article>`).join('')||'<p class="meta">尚无下载任务。提交第一份书单开始收集。</p>';
  }finally{downloadsLoading=false;}
}
async function downloadClick(b){
  b.disabled=true;
  try{
    if(b.id==='downloadCheck'){
      const r=await adminApi(downloadRoot+'/check',{method:'POST'});
      downloadChecked=true;
      $('#downloadBadge').textContent=r.ready?'采集服务可用':'采集服务未就绪';
      $('#downloadConnection').textContent=`So Novel · ${r.revision||''} · 允许域名：${(r.allowed_hosts||[]).join('、')||'尚未配置'}`;
    }else if(b.id==='downloadSubmit'){
      const lines=$('#downloadUrls').value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
      if(!lines.length||lines.length>20)throw new Error('请填写 1–20 本小说的链接');
      if(!$('#downloadRights').checked)throw new Error('请先确认下载与使用授权');
      const books=lines.map(line=>{const i=line.indexOf('|');return i<0?{url:line}:{title:line.slice(0,i).trim(),url:line.slice(i+1).trim()};});
      const r=await adminApi(downloadRoot,{method:'POST',body:{books,rights_confirmed:true}});
      $('#downloadNotice').textContent=`新增 ${r.items.filter(x=>!x.existing).length} 个任务，${r.items.filter(x=>x.existing).length} 个链接已有记录（失败任务请点击重新下载）。`;
      $('#downloadUrls').value='';$('#downloadRights').checked=false;App.saved($('.download-form'));await loadDownloads();
    }else if(b.dataset.downloadAction){
      await adminApi(downloadRoot+'/'+b.dataset.id+'/'+b.dataset.downloadAction,{method:'POST'});await loadDownloads();
    }else if(b.dataset.downloadPreview){
      const r=await adminApi('/api/admin/system/books/preview',{method:'POST',body:{file_id:b.dataset.downloadPreview}});
      $('#downloadPreview').hidden=false;$('#downloadPreviewInfo').textContent=`${r.name} · ${r.chapters} 个有效章节`;
      $('#downloadPreviewText').textContent=r.preview;$('#downloadPreview').scrollIntoView({behavior:'smooth',block:'start'});
    }else if(b.dataset.downloadImport){
      showSection('import',true);
      $('#bookStatus').textContent='请设置抽取章节数和题材，然后点击下方按钮。导入会将必要文本发送给模型服务。';
      let button=$('#importDownloaded');
      if(!button){button=document.createElement('button');button.id='importDownloaded';button.className='solid';$('#bookStatus').after(button);}
      button.dataset.bookImport=b.dataset.downloadImport;button.textContent='确认导入这本下载的小说（调用模型）';
    }else if(b.id==='downloadRefresh'){await loadDownloads();}
  }catch(e){$('#downloadNotice').textContent=e.message;}
  finally{b.disabled=b.id==='downloadSubmit'&&!downloadsConfigured;}
}
setInterval(()=>{if($('.settings-active')?.dataset.panel==='downloads'&&!document.hidden)loadDownloads().catch(e=>$('#downloadNotice').textContent=e.message);},5000);

let booksNext='', booksLoading=false;
async function loadBooks(more=false){
  if(booksLoading)return;
  booksLoading=true;
  try{
    const r=await adminApi('/api/admin/system/books'+(more?'?page='+encodeURIComponent(booksNext):''));
    const html=r.books.map(book=>`<div class="file-row"><span>${esc(book.name)}</span><button class="ghost" data-book-preview="${esc(book.id)}">预览</button><button class="ghost" data-book-import="${esc(book.id)}">从云盘导入</button></div>`).join('');
    if(more)$('#cloudBooks').insertAdjacentHTML('beforeend',html);else $('#cloudBooks').innerHTML=html||'<p>还没有上传小说。</p>';
    booksNext=r.next_page||'';$('#moreBooks').hidden=!booksNext;
  }finally{booksLoading=false;}
}
on(window,'hashchange',()=>showSection(location.hash.slice(1)));

function renderUpdates(u){
  const sha=/^[a-f0-9]{40}$/.test(u.current || '') ? u.current : '';
  $('#currentVersion').textContent=u.version ? 'v'+u.version : sha ? '未标记版本' : '初始安装';
  $('#versionChannel').textContent=u.channel==='release' ? 'Release 安装包' : '源码版本';
  $('#currentCommit').textContent=sha ? '提交 '+sha.slice(0,8) : '此安装未记录提交编号';
  $('#versionDetails').hidden=!sha;$('#fullCommit').textContent=sha;
  $('#updateStatus').textContent=`${u.supervised ? '支持网页更新与自动重启' : '首次安装需通过 launcher.py 启动才能使用网页更新'}${u.message || u.last_result ? '\n'+(u.message || u.last_result) : ''}`;
  $('#rollback').disabled=!u.supervised || !u.previous_available;

}

function renderStorage(s){
  $("#connectionBadge").textContent=s.backend==="local"?"本地演示":s.ready?"已连接":s.authorized?"凭据已保存 · 未连接":"尚未保存授权";
  $("#connectionBadge").dataset.ready=String(s.ready && s.backend!=="local");
  $("#storageStatus").textContent = s.backend === "local" ? "当前为本地演示 / 兼容模式。正式部署请启用 Drive 模式。" :
    `${s.ready ? "已与云盘同步 · 每次修改立即保存" : "已暂停："+(s.error || "正在维护")}\n${((s.bytes||0)/1024/1024).toFixed(2)} MiB${s.saved_at ? " · 最近确认保存 "+new Date(s.saved_at).toLocaleString() : ""}${s.backup_error ? "\n"+s.backup_error : ""}`;
}

async function load(){
  current = await adminApi("/api/admin/system");
  $("#login").hidden=true; $("#panel").hidden=false; $("#logout").hidden=!token;$("#settingsLoading").hidden=true;
  const s=current.storage;
  renderStorage(s);
  $(".connection-details").open=!s.ready;
  document.querySelectorAll("[data-section]").forEach(el=>{el.disabled=el.dataset.section!=="storage" && (s.backend==="local" || !(s.ready || (el.dataset.section==="files" && s.recovery_available)));});
  showSection(location.hash.slice(1) || $('[data-section][aria-current]')?.dataset.section || 'storage');
  $("#driveLink").replaceChildren();
  if(s.folder_url){const a=document.createElement("a");a.href=s.folder_url;a.target="_blank";a.rel="noopener noreferrer";a.textContent="打开云盘工作目录";$("#driveLink").append(a);}
  $("#redirectUri").value=current.redirect_uri;
  $("#googleClientId").value=current.google_client_id || "";
  $("#connected").hidden=!(s.ready || s.recovery_available) || s.backend !== "drive";
  document.querySelectorAll(".ready-only").forEach(el=>el.hidden=!s.ready);
  $("#backup").disabled=!s.ready; $("#export").disabled=!s.ready;
  if(current.settings && s.backend === "drive"){
    await mailEditor.load();
    const v=current.settings.values;
    $("#settingsFields").innerHTML=fields.map(([key,label,type])=>`<label class="f"><span>${esc(label)}</span><input id="setting_${key}" type="${type}" ${type === "number" ? 'step="any"' : ""} value="${esc(v[key] ?? "")}"></label>`).join("")+
      `<label class="f"><span>流式接收模型输出</span><select id="setting_LLM_STREAM"><option value="1">开启（推荐）</option><option value="0">关闭</option></select></label>`+
      `<label class="f"><span>擂台投票后揭晓</span><select id="setting_ARENA_REVEAL"><option value="1">开启</option><option value="0">关闭</option></select></label>`+
      `<label class="f"><span>揭晓内容</span><select id="setting_REVEAL_DETAIL"><option value="kind">只说真人或 AI</option><option value="name">同时显示写法名称</option></select></label>`;
    $("#setting_LLM_STREAM").value=v.LLM_STREAM ? "1" : "0";
    $("#setting_ARENA_REVEAL").value=v.ARENA_REVEAL ? "1" : "0";
    $("#setting_REVEAL_DETAIL").value=v.REVEAL_DETAIL;
    $("#githubRepo").value=v.GITHUB_REPOSITORY || ""; $("#githubRef").value=v.GITHUB_REF || "main";
    $("#secretStatus").textContent=`读者口令：${current.settings.reader_password_set ? "已设置" : "未设置"}；模型密钥：${current.settings.llm_key_set ? "已设置" : "未设置"}；GitHub 令牌：${current.settings.github_key_set ? "已设置" : "未设置"}`;
  }
  renderUpdates(current.updates);
}

async function encodedFile(input, max){
  const f=$(input).files[0];if(!f)throw new Error("请先选择文件");
  if(!f.size || f.size>max)throw new Error("文件为空或超过大小限制");
  const bytes=new Uint8Array(await f.arrayBuffer());let binary="";
  for(let i=0;i<bytes.length;i+=32768)binary+=String.fromCharCode(...bytes.subarray(i,i+32768));
  return {name:f.name,data:btoa(binary)};
}

async function listFiles(){
  const result=await adminApi("/api/admin/system/files");
  $("#files").innerHTML=result.files.map(f=>`<div class="file-row"><span>${esc(f.name)} <small>${esc(f.modifiedTime || "")}</small></span><a href="https://drive.google.com/file/d/${encodeURIComponent(f.id)}/view" target="_blank" rel="noopener noreferrer">在云盘打开</a>${["backup","auto-backup"].includes(f.kind) ? `<button class="ghost" data-restore="${esc(f.id)}">恢复此备份</button>` : ""}</div>`).join("") || "<p>还没有额外备份或上传文件。</p>";
}

document.addEventListener("click",async e=>{
  const b=e.target.closest("button");if(!b)return;
  if(b.closest('[data-panel="downloads"]')&&!b.dataset.section){await downloadClick(b);return;}
  if(b.closest('[data-mail-editor]'))return;
  if(b.dataset.section){showSection(b.dataset.section,true);return;}
  if(b.classList.contains("menu-toggle"))return;
  if(b.id==="logout"){sessionStorage.removeItem("novel-blind-eval_admin");token="";location.reload();return;}
  b.disabled=true;
  try{
    if(b.id==="loginBtn"){token=$("#adminToken").value.trim();await load();sessionStorage.setItem("novel-blind-eval_admin",token);$("#adminToken").value="";}
    else if(b.id==="refresh")await load();
    else if(b.id==="authorize"){
      const r=await adminApi("/api/admin/system/oauth/start",{method:"POST",body:{client_id:$("#googleClientId").value,client_secret:$("#googleClientSecret").value}});
      $("#googleClientSecret").value="";location.assign(r.url);
    }else if(b.id==="reconnect"){await adminApi("/api/admin/system/reconnect",{method:"POST"});await load();}
    else if(b.id==="saveSettings"){
      const body=Object.fromEntries(fields.map(([k,,type])=>[k,type==="number" ? Number($("#setting_"+k).value) : $("#setting_"+k).value]));
      body.LLM_STREAM=$("#setting_LLM_STREAM").value==="1";body.ARENA_REVEAL=$("#setting_ARENA_REVEAL").value==="1";body.REVEAL_DETAIL=$("#setting_REVEAL_DETAIL").value;
      if($("#clearReader").checked)body.ACCESS_TOKEN="";else if($("#readerToken").value)body.ACCESS_TOKEN=$("#readerToken").value;
      await adminApi("/api/admin/system/settings",{method:"PUT",body});
      if($("#llmKey").value)await adminApi("/api/admin/system/credentials",{method:"PUT",body:{llm_api_key:$("#llmKey").value}});
      $("#readerToken").value="";$("#llmKey").value="";$("#clearReader").checked=false;App.saved();toast("设置已保存");await load();
    }else if(b.id==="saveGithub"){
      await adminApi("/api/admin/system/settings",{method:"PUT",body:{GITHUB_REPOSITORY:$("#githubRepo").value,GITHUB_REF:$("#githubRef").value}});
      if($("#githubToken").value)await adminApi("/api/admin/system/credentials",{method:"PUT",body:{github_token:$("#githubToken").value}});
      $("#githubToken").value="";candidate="";$("#installUpdate").disabled=true;$('#candidatePanel').hidden=true;toast("仓库配置已保存");await load();
    }else if(b.id==="importNovel" || b.id==='uploadNovel'){

      const upload=await encodedFile("#novelFile",16*1024*1024);
      const file=await adminApi('/api/admin/system/books',{method:'POST',body:upload});
      $("#novelFile").value="";App.saved();$('#bookStatus').textContent='TXT 已保存并校验，可随时从云盘读取。';await loadBooks();
      if(b.id==='importNovel'){const r=await adminApi('/api/admin/system/import',{method:'POST',body:{file_id:file.id,n:Number($('#novelCount').value),genre:$('#novelGenre').value}});$('#bookStatus').textContent=`正在从云盘导入，任务 #${r.job_id}`;}
    }else if(b.dataset.bookImport){const r=await adminApi('/api/admin/system/import',{method:'POST',body:{file_id:b.dataset.bookImport,n:Number($('#novelCount').value),genre:$('#novelGenre').value}});$('#bookStatus').textContent=`正在从云盘导入，任务 #${r.job_id}`;
    }else if(b.dataset.bookPreview){const r=await adminApi('/api/admin/system/books/preview',{method:'POST',body:{file_id:b.dataset.bookPreview}});$('#bookPreview').hidden=false;$('#bookPreview').textContent=`${r.name} · ${r.chapters} 章 · ${r.bytes} 字节\n\n${r.preview}`;
    }else if(b.id==='refreshBooks'){await loadBooks();
    }else if(b.id==='moreBooks'){await loadBooks(true);
    }else if(b.id==="backup" || b.id==="export"){
      await adminApi(b.id==="backup" ? "/api/admin/backup" : "/api/admin/export_save",{method:"POST"});toast("已保存到 Google Drive");await listFiles();
    }else if(b.id==="listFiles")await listFiles();
    else if(b.dataset.restore || b.id==="restoreUpload"){
      if(!confirm("恢复会替换当前数据。系统会先在云盘保存恢复前备份。继续？"))return;
      const body=b.dataset.restore ? {file_id:b.dataset.restore} : await encodedFile("#legacyDb",128*1024*1024);
      await adminApi("/api/admin/system/restore",{method:"POST",body:{...body,confirm:"恢复"}});toast("数据已恢复");await load();
    }else if(b.id==="checkUpdate"){
      candidate='';$('#installUpdate').disabled=true;$('#candidatePanel').hidden=true;
      const r=await adminApi("/api/admin/system/update/check",{method:"POST"});candidate=r.sha;
      $('#candidatePanel').hidden=false;
      $("#updateCandidate").textContent=`${r.available ? "发现更新" : "已是最新提交"} · ${r.sha.slice(0,8)}\n${r.message}`;
      $("#installUpdate").disabled=!r.available || !current.updates.supervised;
    }else if(b.id==="installUpdate"){
      if(!confirm(`安装提交 ${candidate.slice(0,8)}？更新期间网站会短暂重启。`))return;
      await adminApi("/api/admin/system/update/install",{method:"POST",body:{sha:candidate,confirm:"更新"}});toast("更新已开始，稍后刷新状态",6000);
    }else if(b.id==="rollback"){
      if(!confirm("回到上一个代码版本？当前云盘数据会先备份；手动代码回滚保留当前数据。"))return;
      await adminApi("/api/admin/system/update/rollback",{method:"POST",body:{confirm:"回滚"}});toast("正在回滚，稍后刷新网页",6000);
    }else if(b.id==="rotateAdmin"){
      const value=$("#newAdminToken").value;
      await adminApi("/api/admin/system/credentials",{method:"PUT",body:{admin_token:value}});token=value;sessionStorage.setItem("novel-blind-eval_admin",value);$("#newAdminToken").value="";toast("管理口令已更换");
    }
  }catch(err){toast(err.message,7000);if(/管理口令/.test(err.message)){$("#login").hidden=false;$("#panel").hidden=true;}}
  finally{b.disabled=false;}
});
$("#adminToken").addEventListener("keydown",e=>{if(e.key==="Enter")$("#loginBtn").click();});
setInterval(async()=>{
  if((!token && sessionState.user?.role !== "admin") || document.hidden || $("#panel").hidden)return;
  try{const next=await adminApi("/api/admin/system");if(next.storage.ready!==current.storage.ready){await load();}else{renderStorage(next.storage);current.updates=next.updates;renderUpdates(next.updates);}}catch(e){$("#storageStatus").textContent="暂时无法获取保存状态，请检查连接后刷新。";}
},20000);
sessionReady.then(async()=>{try{await load();}catch(err){$('#settingsLoading').hidden=true;if(err.status===401||err.status===403){$('#login').hidden=false;$('#panel').hidden=true;}else{$('#settingsLoading').hidden=false;$('#settingsLoading').textContent=err.message;}}});

});

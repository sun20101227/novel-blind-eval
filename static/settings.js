App.mount(({ $, api, document, header, sessionReady, adminAccess, poll, pollStatus, setTimeout, toast, on, signal }) => {
header("");
let token = sessionStorage.getItem("novel-blind-eval_admin") || "", current = null, candidate = "";
if(token.startsWith('nbe_admin_')){sessionStorage.removeItem('novel-blind-eval_admin');token='';}
const adminApi = (path, opts = {}) => api(path, {...opts, headers:{"X-Admin-Token":token,...opts.headers}});
const mailEditor = new MailSettingsEditor($("#mailSettings"), adminApi);
const modelEditor = new ModelServicesEditor($("#modelServices"), adminApi, setTimeout);
const keyEditor = new AdminKeyEditor($('#adminKeySettings'), adminApi, on, signal, adminAccess,()=>{current=null;$('#panel').hidden=true;$('#login').hidden=false;renderAccess();},()=>adminAccess?.state().verified===true||(!token&&sessionState.user?.is_primary_admin===true));
const governanceEditor = new ModelGovernanceEditor($('#modelGovernance'), api, on, signal);
const setupAssistant = new SetupAssistant($('#setupAssistant'), adminApi, on, signal, ()=>modelEditor.load(false));
const panelLoads=new Map();
let settingsAttempt=0;
function renderAccess(){
  const state=adminAccess?.state();
  if($('#adminAccessStatus'))$('#adminAccessStatus').textContent=state?.configured?(state.verified?'正在使用管理员 API 密钥。':'管理员 API 密钥未通过验证，请更换或清除。'):(token?'正在使用旧管理口令；密钥生命周期操作仍需主管理员账号或有效管理员密钥。':'使用账号会话管理，或配置管理员 API 密钥。');
  if($('#clearAdminKey'))$('#clearAdminKey').hidden=!state?.configured;
  if($('#changeAdminKey')){$('#changeAdminKey').hidden=false;$('#changeAdminKey').textContent=state?.configured?'更换管理员密钥':'配置管理员密钥';}
}
renderAccess();
const unsubscribeAccess=adminAccess?.subscribe(renderAccess);
signal?.addEventListener('abort',()=>unsubscribeAccess?.(),{once:true});
signal?.addEventListener('abort',()=>{$('#adminToken').value='';},{once:true});
function loadPanel(name,force=false){
  const loaders={model:async()=>{await Promise.all([setupAssistant.load(),modelEditor.load(false)]);await governanceEditor.load();},mail:()=>mailEditor.load(),security:()=>keyEditor.load()};
  if(!loaders[name])return Promise.resolve();
  if(force)panelLoads.delete(name);
  if(!panelLoads.has(name)){const task=loaders[name]().catch(e=>{panelLoads.delete(name);throw e;});panelLoads.set(name,task);}
  return panelLoads.get(name);
}
const fields = [
  ["SITE_NAME","网站名称","text"],
  ["LLM_CONCURRENCY","全站模型请求并发（1–10）","number"],
  ["CHAPTER_CHARS","生成章节字数","number"],
  ["EXCERPT_CHARS","读者看到的片段字数","number"],["CONTEXT_CHARS","续写前文字数","number"],
  ["CONT_MAX_CHARS","续写章节最大字数","number"],["REVEAL_AFTER","单篇每几次揭晓（0 为关闭）","number"],
  ["ARENA_MIN_SECONDS","擂台最低阅读秒数","number"],["SUBMIT_LIMIT_PER_DAY","每日提交次数","number"],
  ["RATE_LIMIT_PER_MIN","每分钟请求上限","number"]
];

function showSection(name, updateUrl=false){
  const previous=$('[data-section][aria-current]')?.dataset.section;
  if(name!=='security')keyEditor.clear();
  if(name==='import'){App.navigate('/library');return;}
  const tab=[...document.querySelectorAll('[data-section]')].find(el=>el.dataset.section===name);
  if(!tab || tab.disabled)name='storage';
  document.querySelectorAll("[data-panel]").forEach(el=>el.classList.toggle("settings-active",el.dataset.panel===name));
  document.querySelectorAll("[data-section]").forEach(el=>{if(el.dataset.section===name)el.setAttribute("aria-current","page");else el.removeAttribute("aria-current");});
  const selected=$('[data-section][aria-current]'), nav=$('.settings-nav');
  nav.scrollLeft += selected.getBoundingClientRect().left - nav.getBoundingClientRect().left - (nav.clientWidth-selected.offsetWidth)/2;
  if(updateUrl)history.replaceState(history.state,'','#'+name);
  if(previous!==name)App.motion.enter($('[data-panel="'+name+'"]'));


  if(current)loadPanel(name).catch(e=>toast(e.message));
  if(name==='downloads')loadDownloads().catch(e=>$('#downloadNotice').textContent=e.message);
}

const downloadRoot='/api/admin/system/downloads';
const downloadLabels={queued:'等待下载',running:'正在采集',saved:'已存云盘',failed:'下载失败',interrupted:'已中断',cancelled:'已取消'};
let downloadsConfigured=false, downloadSignature='', downloadChecked=false;
let downloadSourceDirty=false, downloadSourceVersion=0;
on($('#downloadSourceForm'),'input',()=>{downloadSourceDirty=true;downloadSourceVersion++;});
function loadDownloads(){return downloadPoll.refresh();}
async function loadDownloadStatus(){
    const r=await adminApi(downloadRoot);
    downloadsConfigured=r.configured;
    $('#downloadSubmit').disabled=!r.configured;
    if(!downloadChecked){
      $('#downloadBadge').textContent=r.configured?'已配置 · 待检测':'未配置';
      $('#downloadConnection').textContent=r.configured?'已配置采集服务。点击“检查采集服务”查看连通性和允许的域名。':'尚未配置采集服务。请按部署说明完成配置，现有 TXT 上传功能仍可使用。';
    }
    $('#downloadCounts').textContent=Object.entries(downloadLabels).map(([k,v])=>`${v} ${r.counts[k]||0}`).join(' · ')+'。显示最近 100 个任务；运行中的单本任务最多等待 10 分钟。';
    $('#downloadToggle').textContent=r.enabled?'停用下载':'启用下载';
    const schedule=r.schedule||{};
    const interval=$('#downloadScheduleInterval');
    if(interval && document.activeElement!==interval)interval.value=String(schedule.interval_seconds||0);
    const pause=$('#downloadSchedulePause');
    if(pause)pause.textContent=schedule.paused?'恢复定时任务':'暂停定时任务';
    const discovery=(r.discovery||{}).sources||[];
    const source=discovery[0];
    $('#downloadDiscoveryStatus').textContent=(r.discovery||{}).state==='unconfigured'?'尚未配置。没有来源适配器时不会猜测榜单，也不会自动抓取。':source?`${source.name} · ${source.enabled?'已启用':'已停用'} · 最近运行 ${source.last_run_at?new Date(source.last_run_at*1000).toLocaleString():'尚未运行'}${source.last_error_code?' · 上次错误 '+source.last_error_code:''}`:'云盘暂不可用';
    if(source&&!downloadSourceDirty){$('#downloadSourceAdapter').value=source.adapter||'collector-discover-v1';$('#downloadSourceId').value=source.id;$('#downloadSourceName').value=source.name;$('#downloadSourceCategory').value=source.category||'';$('#downloadSourceInterval').value=source.interval_seconds;$('#downloadSourceLimit').value=source.max_batch;$('#downloadSourceEnabled').checked=source.enabled;$('#downloadSourceUpdate').checked=source.update_existing!==false;}
    $('#downloadSubmit').disabled=!r.configured || !r.enabled;
    const signature=JSON.stringify(r.items);
    if(signature===downloadSignature)return;downloadSignature=signature;
    App.motion.patch($('#downloadTasks'),r.items.map(t=>`<article class="download-task" data-motion-key="download-${esc(t.id)}" data-state="${esc(t.status)}"><div class="download-task-heading"><strong>${esc(t.title)}</strong><span class="mini-badge">${esc(downloadLabels[t.status]||t.status)}</span></div><p class="download-url">${esc(t.url)}</p>${t.source_name?`<p class="meta">来源：${esc(t.source_name)}${t.source_item_id?` · 条目 ${esc(t.source_item_id)}`:''}</p>`:''}<p>${esc(t.message||'已排队，等待采集服务处理')}</p><p class="meta">尝试 ${t.attempts} 次${t.resume_count?` · 恢复 ${t.resume_count} 次`:''}${t.bytes?` · ${(t.bytes/1024).toFixed(1)} KiB · 识别到 ${t.chapters} 个有效章节`:''}</p><div class="download-actions">${['failed','interrupted'].includes(t.status)?`<button class="ghost" data-download-error="${esc(t.id)}">查看处理建议</button>`:''}<button class="ghost" data-download-log="${esc(t.id)}">查看任务日志</button>${t.status==='queued'?`<button class="ghost" data-download-action="cancel" data-id="${esc(t.id)}">取消排队</button>`:''}${t.status==='interrupted'?`<button class="ghost" data-download-action="resume" data-id="${esc(t.id)}">恢复任务</button>`:''}${['failed','cancelled'].includes(t.status)?`<button class="ghost" data-download-action="retry" data-id="${esc(t.id)}">重新下载</button>`:''}${t.file_id?`<button class="ghost" data-download-preview="${esc(t.file_id)}">预览原文</button><button class="solid" data-download-import="${esc(t.file_id)}">设置导入参数</button>`:''}</div></article>`).join('')||'<p class="meta">尚无下载任务。提交第一份书单开始收集。</p>');
}
async function downloadClick(b){
  b.disabled=true;
  try{
    if(b.id==='downloadCheck'){
      const r=await adminApi(downloadRoot+'/check',{method:'POST'});
      downloadChecked=true;
      $('#downloadBadge').textContent=r.ready?'采集服务可用':'采集服务未就绪';
      $('#downloadConnection').textContent=`So Novel · ${r.revision||''} · 允许域名：${(r.allowed_hosts||[]).join('、')||'尚未配置'}`;
      const states={configured:'榜单配置有效，尚未验证上游；请运行一次发现',unconfigured:'外部 JSON 榜单未配置',invalid:'榜单配置无效，请核对采集器环境变量',proxy_unavailable:'榜单代理尚未就绪',unsupported:'采集器未提供发现健康协议，请更新采集器'};
      $('#downloadConnection').textContent+=' · '+(states[r.discovery?.state]||states.unsupported);
      if(r.fanqie_ranking?.configured)$('#downloadConnection').textContent+=' · 番茄公开榜单已配置（仅发现，未验证上游，下载不可用）';
    }else if(b.id==='downloadRecover'){
      const id=crypto.randomUUID();
      const r=await adminApi(downloadRoot+'/recover',{method:'POST',body:{request_id:id}});
      $('#downloadNotice').textContent=r.message||`已恢复 ${r.recovered||0} 个任务`;
      await loadDownloads();
    }else if(b.id==='downloadDiscoverySave'){
      const version=downloadSourceVersion;
      const source={id:$('#downloadSourceId').value.trim(),name:$('#downloadSourceName').value.trim(),adapter:$('#downloadSourceAdapter').value,enabled:$('#downloadSourceEnabled').checked,rights_scope:$('#downloadSourceScope').value.trim(),category:$('#downloadSourceCategory').value.trim(),interval_seconds:Number($('#downloadSourceInterval').value),max_batch:Number($('#downloadSourceLimit').value),update_existing:$('#downloadSourceUpdate').checked};
      await adminApi(downloadRoot+'/discovery',{method:'PUT',body:{sources:[source]}});
      if(version===downloadSourceVersion){downloadSourceDirty=false;App.saved($('#downloadSourceForm'));}
      $('#downloadNotice').textContent='热门来源配置已保存；只有启用且填写授权范围后才会自动发现。';await loadDownloads();
    }else if(b.id==='downloadDiscoveryRun'){
      const r=await adminApi(downloadRoot+'/discovery/run',{method:'POST'});
      const states={unconfigured:'暂无到期的已启用来源；请检查配置或等待发现间隔。',paused:'发现已暂停，请先恢复定时任务。',disabled:'下载功能已停用。',busy:'已有发现请求正在运行，请等待结果。',storage_unavailable:'云盘暂不可用，请先重连核对。',error:`发现失败：${r.error_code||'collector_failure'}。请核对部署文档中的处理建议。`};
      $('#downloadNotice').textContent=r.state==='discovery_only'?`番茄榜单发现 ${r.discovered||0} 本；下载后端未接入，未排队、未入库。\n`+(r.items||[]).map(x=>`${x.title} ${x.url}`).join('\n'):(states[r.state]||`本次发现 ${r.discovered||0} 本，新增排队 ${r.queued||0} 本。`);await loadDownloads();
    }else if(b.id==='downloadToggle'){
      const action=$('#downloadToggle').textContent==='停用下载'?'disable':'enable';
      await adminApi(downloadRoot+'/'+action,{method:'POST'});await loadDownloads();
    }else if(b.id==='downloadScheduleSave'){
      const interval=Number($('#downloadScheduleInterval').value);
      if(!Number.isInteger(interval)||interval<0||interval>86400)throw new Error('自动检查间隔应为 0–86400 秒');
      await adminApi(downloadRoot+'/schedule',{method:'PUT',body:{enabled:true,interval_seconds:interval}});
      $('#downloadNotice').textContent='定时设置已保存';await loadDownloads();
    }else if(b.id==='downloadSchedulePause'){
      const paused=b.textContent.includes('恢复');
      await adminApi(downloadRoot+'/'+(paused?'resume':'pause'),{method:'POST'});
      $('#downloadNotice').textContent=paused?'定时任务已恢复':'定时任务已暂停';await loadDownloads();
    }else if(b.id==='downloadDryRun'){
      const lines=$('#downloadUrls').value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
      if(!lines.length||lines.length>20)throw new Error('请填写 1–20 本小说的链接');
      const books=lines.map(line=>{const i=line.indexOf('|');return i<0?{url:line}:{title:line.slice(0,i).trim(),url:line.slice(i+1).trim()};});
      const r=await adminApi(downloadRoot,{method:'POST',body:{books,rights_confirmed:true,dry_run:true}});
      $('#downloadNotice').textContent=`预览：${r.new} 个新任务，${r.existing} 个链接已有记录；未加入队列。`;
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
    }else if(b.dataset.downloadLog){
      const r=await adminApi(downloadRoot+'/'+b.dataset.downloadLog+'/log');
      const log=$('#downloadLog');
      log.textContent=(r.events||[]).map(e=>`${e.created_at} · ${e.event} · ${e.message||''}`).join('\\n')||'暂无任务事件';
      log.hidden=false;
      $('#downloadNotice').textContent='已加载任务日志';
    }else if(b.dataset.downloadError){
      const r=await adminApi(downloadRoot+'/'+b.dataset.downloadError+'/error');
      const detail=$('#downloadError');
      detail.textContent=[r.summary,r.next_step,`错误类别：${r.error_code}`,r.error_id&&`错误编号：${r.error_id}`,r.retryable?'修复后可以重新下载':'请先核对配置或云盘状态'].filter(Boolean).join('\n');
      detail.hidden=false;
      $('#downloadNotice').textContent='已加载处理建议';
    }else if(b.dataset.downloadPreview){
      const r=await adminApi('/api/admin/system/books/preview',{method:'POST',body:{file_id:b.dataset.downloadPreview}});
      $('#downloadPreview').hidden=false;$('#downloadPreviewInfo').textContent=`${r.name} · ${r.chapters} 个有效章节`;
      $('#downloadPreviewText').textContent=r.preview;App.motion.enter($('#downloadPreview'));$('#downloadPreview').scrollIntoView({behavior:'instant',block:'start'});
    }else if(b.dataset.downloadImport){
      await App.navigate('/library?import_file='+encodeURIComponent(b.dataset.downloadImport));
    }else if(b.id==='downloadRefresh'){await loadDownloads();}
  }catch(e){$('#downloadNotice').textContent=e.message;}
  finally{b.disabled=b.id==='downloadSubmit'&&!downloadsConfigured;}
}
const downloadPoll=poll(loadDownloadStatus,{paused:()=>$('.settings-active')?.dataset.panel!=='downloads'||$('#panel').hidden,
  onState:s=>{if(s.error)$('#downloadNotice').textContent=s.error.message+' · 将稍后重新获取任务状态';}});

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
  const r=s.recovery, labels={idle:'尚未启动',waiting:'等待自动恢复',probing:'正在核对云盘',ready:'连接正常',paused:'自动恢复已暂停',exhausted:'自动恢复次数已用完，请手动重连',needs_authorization:'需要重新授权',needs_action:'需要在网页处理'};
  $('#storageRecovery').textContent=r?`${labels[r.state]||'等待核对'}${r.busy?' · 正在等待已有任务结束':''}${r.attempts?` · 已探测 ${r.attempts}/${r.maximum} 次`:''}${r.next_retry_at?` · 下次检查 ${new Date(r.next_retry_at*1000).toLocaleString()}`:''}${r.last_error?'\n'+r.last_error:''}`:'';
  $('#cancelStorageRecovery').hidden=!r||!['waiting','probing'].includes(r.state);
}

const mib=n=>((n||0)/1024/1024).toFixed(1)+' MiB';
function renderHealth(h){
  const box=$('#healthSummary');
  if(!h){box.hidden=true;return;}
  const s=h.storage||{}, cap=s.capacity, w=s.commits, b=h.business, e=h.errors||{count:0,latest:[]};
  const lines=[];
  if(cap)lines.push(`主库容量：${mib(cap.bytes)} / ${mib(cap.limit_bytes)}（${Math.round(cap.ratio*100)}%）${cap.level==='danger'?' · 接近上限，每次保存都要整库上传，请尽快清理或归档':cap.level==='warning'?' · 已过半，请留意增长':''}`);
  if(w)lines.push(w.count?`云盘保存耗时：中位 ${w.p50_ms} ms · 95% ${w.p95_ms} ms · 最慢 ${w.max_ms} ms（最近 ${w.count} 次）${w.failures?` · 未确认 ${w.failures} 次`:''}`:`云盘保存耗时：本次启动后尚无保存${w.failures?` · 未确认 ${w.failures} 次`:''}`);
  if(b){
    lines.push(`运行中的生成任务：${b.running_jobs} · 后台任务：${s.active_tasks||0}`);
    const g=b.budget;lines.push(`今日模型预算（${g.day} UTC）：调用 ${g.used.calls} / ${g.daily_calls} · 令牌 ${g.used.tokens} / ${g.daily_tokens}${g.paused?' · 已暂停':''}`);
  }else if(h.business_error)lines.push('任务与预算：'+h.business_error);
  lines.push(e.count?`最近一小时错误：${e.count} 次`+e.latest.map(x=>`\n  ${x.timestamp?new Date(x.timestamp).toLocaleString():''} ${x.operation||''} · 编号 ${x.error_id||'-'}${x.summary?' · '+x.summary:''}`).join(''):'最近一小时错误：无');
  $('#healthStatus').textContent=lines.join('\n');
  box.dataset.level=cap?.level||'ok';
  box.hidden=false;
}

async function load(){
  current = await adminApi("/api/admin/system");
  $("#login").hidden=true; $("#panel").hidden=false; $("#logout").hidden=!token;$("#settingsLoading").hidden=true;$('#settingsRecovery').hidden=true;renderAccess();
  const s=current.storage;
  renderStorage(s);
  renderHealth(current.health);
  $(".connection-details").open=!s.ready;
  document.querySelectorAll("[data-section]").forEach(el=>{el.disabled=!['storage','security'].includes(el.dataset.section) && (!(s.ready || (el.dataset.section==="files" && s.recovery_available)));});
  showSection(location.hash.slice(1) || $('[data-section][aria-current]')?.dataset.section || 'storage');

  $("#driveLink").replaceChildren();
  if(s.folder_url){const a=document.createElement("a");a.href=s.folder_url;a.target="_blank";a.rel="noopener noreferrer";a.textContent="打开云盘工作目录";$("#driveLink").append(a);}
  $("#redirectUri").value=current.redirect_uri;
  $("#googleClientId").value=current.google_client_id || "";
  $("#connected").hidden=!(s.ready || s.recovery_available);
  document.querySelectorAll(".ready-only").forEach(el=>el.hidden=!s.ready);
  $("#backup").disabled=!s.ready; $("#export").disabled=!s.ready;
  if(current.settings && s.ready){

    const v=current.settings.values;
    $("#settingsFields").innerHTML=fields.map(([key,label,type])=>`<label class="f"><span>${esc(label)}</span><input id="setting_${key}" type="${type}" ${type === "number" ? 'step="any"' : ""} value="${esc(v[key] ?? "")}"></label>`).join("")+
      `<label class="f"><span>擂台投票后揭晓</span><select id="setting_ARENA_REVEAL"><option value="1">开启</option><option value="0">关闭</option></select></label>`+
      `<label class="f"><span>揭晓内容</span><select id="setting_REVEAL_DETAIL"><option value="kind">只说真人或 AI</option><option value="name">同时显示写法名称</option></select></label>`;
    // Drive settings use typed values while the legacy integration endpoint
    // returns strings. Normalize both representations for the select.
    $("#setting_ARENA_REVEAL").value=(v.ARENA_REVEAL === true || v.ARENA_REVEAL === 1 || String(v.ARENA_REVEAL) === "1") ? "1" : "0";
    $("#setting_REVEAL_DETAIL").value=v.REVEAL_DETAIL || "kind";
    $("#githubRepo").value=v.GITHUB_REPOSITORY || ""; $("#githubRef").value=v.GITHUB_REF || "main";
    $("#secretStatus").textContent=`读者口令：${current.settings.reader_password_set ? "已设置" : "未设置"}；GitHub 令牌：${current.settings.github_key_set ? "已设置" : "未设置"}`;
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
  const b=e.target.closest("button");if(!b||b.disabled)return;
  if(b.closest('[data-mail-editor], #modelServices, #setupAssistant, #adminKeySettings'))return;
  if(b.closest('[data-panel="downloads"]')&&!b.dataset.section){await downloadClick(b);return;}
  if(b.dataset.section){showSection(b.dataset.section,true);return;}
  if(b.classList.contains("menu-toggle"))return;
  if(b.id==='changeAdminKey'){$('#login').hidden=false;$('#adminCredentialKind').value='api';$('#adminToken').focus();return;}
  if(b.id==='clearAdminKey'){settingsAttempt++;adminAccess.clear();current=null;panelLoads.clear();keyEditor.clear();$('#adminToken').value='';$('#panel').hidden=true;$('#login').hidden=false;renderAccess();return;}
  if(b.id==="logout"){sessionStorage.removeItem("novel-blind-eval_admin");token="";location.reload();return;}
  b.disabled=true;
  try{
    if(b.id==="loginBtn"){
      settingsAttempt++;
      const value=$('#adminToken').value.trim(),kind=$('#adminCredentialKind')?.value||(value.startsWith('nbe_admin_')?'api':'legacy');
      if(kind==='api'){
        token='';sessionStorage.removeItem('novel-blind-eval_admin');
        try{await adminAccess.configure(value,signal);}finally{$('#adminToken').value='';renderAccess();}
      }else{
        if(value.startsWith('nbe_admin_'))throw new Error('这是管理员 API 密钥，请选择对应的认证方式');
        adminAccess?.clear();token=value;
      }
      panelLoads.clear();keyEditor.clear();await loadAuthorizedSettings(true);
      if(kind==='legacy')sessionStorage.setItem('novel-blind-eval_admin',token);
      $('#adminToken').value='';
    }
    else if(b.id==='settingsRetry')await loadAuthorizedSettings(true);
    else if(b.id==="refresh")await load();
    else if(b.id==="authorize"){
      const r=await adminApi("/api/admin/system/oauth/start",{method:"POST",body:{client_id:$("#googleClientId").value,client_secret:$("#googleClientSecret").value}});
      $("#googleClientSecret").value="";location.assign(r.url);
    }else if(b.id==="reconnect"){await adminApi("/api/admin/system/reconnect",{method:"POST"});await load();}
    else if(b.id==='cancelStorageRecovery'){
      const r=await adminApi('/api/admin/system/recovery/cancel',{method:'POST',body:{}});
      if(current){current.storage.recovery=r.recovery;renderStorage(current.storage);}
    }
    else if(b.id==="saveSettings"){
      const body=Object.fromEntries(fields.map(([k,,type])=>[k,type==="number" ? Number($("#setting_"+k).value) : $("#setting_"+k).value.trim()]));
      body.ARENA_REVEAL=$("#setting_ARENA_REVEAL").value === "1";
      body.REVEAL_DETAIL=$("#setting_REVEAL_DETAIL").value;
      if($("#clearReader").checked)body.ACCESS_TOKEN="";else if($("#readerToken").value)body.ACCESS_TOKEN=$("#readerToken").value;
      await adminApi("/api/admin/system/settings",{method:"PUT",body});
      $("#readerToken").value="";$("#clearReader").checked=false;App.saved();toast("设置已保存");await load();
    }else if(b.id==="saveGithub"){
      await adminApi("/api/admin/system/settings",{method:"PUT",body:{GITHUB_REPOSITORY:$("#githubRepo").value,GITHUB_REF:$("#githubRef").value}});
      if($("#githubToken").value)await adminApi("/api/admin/system/credentials",{method:"PUT",body:{github_token:$("#githubToken").value}});
      $("#githubToken").value="";candidate="";$("#installUpdate").disabled=true;$('#candidatePanel').hidden=true;toast("仓库配置已保存");await load();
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
  }catch(err){if(!signal?.aborted&&err.name!=='AbortError'){toast(err.message,7000);if(['loginBtn','refresh','settingsRetry'].includes(b.id))settingsFailed(err);else if(/管理口令/.test(err.message)){$("#login").hidden=false;$("#panel").hidden=true;}}}
  finally{if(!signal?.aborted)b.disabled=false;}
});
$("#adminToken").addEventListener("keydown",e=>{if(e.key==="Enter")$("#loginBtn").click();});
const sync=document.createElement('p');sync.className='meta';sync.setAttribute('role','status');$('#storageStatus').after(sync);
let storageChanged=false;
poll(async()=>{
  const next=await adminApi('/api/admin/system');
  // Polling updates status only; it must never re-fill an edited form.
  storageChanged=current&&next.storage.ready!==current.storage.ready;
  renderStorage(next.storage);if(current)current.updates=next.updates;renderUpdates(next.updates);
},{interval:20000,maxDelay:120000,paused:()=>!current||(!token&&!adminAccess?.state().verified&&sessionState.user?.role!=='admin')||$('#panel').hidden,
  onState:s=>{pollStatus(sync,s);if(storageChanged)sync.textContent+=' · 云盘状态已变化，当前输入已保留；完成编辑后刷新页面以重新载入设置。';}});
function settingsFailed(err){
  if(signal?.aborted||err.name==='AbortError')return;
  $('#settingsLoading').hidden=false;
  $('#settingsLoading').textContent=err.status===401||err.status===403?'请使用管理员账户登录，或配置管理员 API 密钥 / 服务器管理口令。':'设置暂时无法加载，请检查连接后重试。已有登录状态和输入已保留。';
  $('#settingsRecovery').hidden=false;$('#login').hidden=false;
  if(!current||adminAccess?.state().configured&&!adminAccess.state().verified||err.status===401||err.status===403)$('#panel').hidden=true;
  renderAccess();
}
async function loadAuthorizedSettings(refresh=false){
  const attempt=++settingsAttempt;
  try{
  // Unknown cookie identity must not open a management panel. An explicitly
  // supplied host token instead authenticates at the protected recovery API.
  $('#settingsLoading').hidden=false;
  $('#settingsLoading').textContent=token?'正在读取管理员设置…':'正在验证管理员会话…';
  if(adminAccess?.state().configured){
    await adminAccess.validate(signal);
  }else if(!token){
    const {user}=await (refresh?refreshSession():sessionReady);
    if(signal?.aborted)return;
    if(user?.role!=='admin')throw Object.assign(new Error('需要管理员账号'),{status:user?403:401});
  }
  if(attempt!==settingsAttempt||signal?.aborted)return;
  return await load();
  }catch(error){if(attempt!==settingsAttempt||signal?.aborted)return;throw error;}
}
on(document,'nbe:retry-session',event=>{
  if($('#settingsRecovery').hidden)return;
  event.preventDefault();$('#settingsRetry').click();
});
loadAuthorizedSettings().catch(settingsFailed);

});

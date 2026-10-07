App.mount(({ $, api, document, header, sessionReady, poll, pollStatus, setTimeout, toast, on, signal }) => {
header("");
let token = sessionStorage.getItem("novel-blind-eval_admin") || "", current = null, candidate = "";
const adminApi = (path, opts = {}) => api(path, {...opts, headers:{"X-Admin-Token":token}});
const mailEditor = new MailSettingsEditor($("#mailSettings"), adminApi);
const modelEditor = new ModelServicesEditor($("#modelServices"), adminApi, setTimeout);
const keyEditor = new AdminKeyEditor($('#adminKeySettings'), adminApi, on, signal);
const governanceEditor = new ModelGovernanceEditor($('#modelGovernance'), api, on, signal);
const panelLoads=new Map();
function loadPanel(name,force=false){
  const loaders={model:async()=>{await modelEditor.load(false);await governanceEditor.load();},mail:()=>mailEditor.load(),security:()=>keyEditor.load()};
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
let downloadSources=[], downloadSelected=null, downloadEditing=null, downloadSourcesSignature='', downloadCopyRequest=null;
on($('#downloadSourceForm'),'input',()=>{downloadSourceDirty=true;downloadSourceVersion++;});
on($('#downloadSourceSelect'),'change',()=>{
  if(downloadSourceDirty){$('#downloadSourceSelect').value=downloadSelected||'';$('#downloadNotice').textContent='请先保存当前来源，或点击放弃编辑。';return;}
  downloadSelected=$('#downloadSourceSelect').value;$('#downloadSourceForm').open=true;showDownloadSources({sources:downloadSources});
});
function renderDownloadSource(){
  if(downloadSourceDirty)return;
  downloadEditing=downloadSources.find(s=>s.id===downloadSelected)||null;
  const s=downloadEditing||{id:'',name:'新来源',adapter:'collector-discover-v1',interval_seconds:3600,max_batch:10};
  $('#downloadSourceId').value=s.id;$('#downloadSourceId').disabled=!!downloadEditing;
  $('#downloadSourceName').value=s.name;$('#downloadSourceAdapter').value=s.adapter;
  $('#downloadSourceCategory').value=s.category||'';$('#downloadSourceScope').value=s.rights_scope||'';
  $('#downloadSourceInterval').value=s.interval_seconds;$('#downloadSourceLimit').value=s.max_batch;
  $('#downloadSourceEnabled').checked=!!s.enabled;$('#downloadSourceUpdate').checked=s.update_existing!==false;
  $('#downloadSourceRetry').value=s.auto_retry_limit||0;
  $('#downloadDiscoverySave').disabled=!!s.archived_at;
  $('#downloadSourceArchive').disabled=!downloadEditing||!!s.archived_at;
  $('#downloadSourceCopy').disabled=!downloadEditing;
}
function showDownloadSources(discovery){
  downloadSources=discovery.sources||[];
  if(downloadSelected===null)downloadSelected=downloadSources.find(s=>!s.archived_at)?.id||'';
  const signature=JSON.stringify(downloadSources.map(s=>[s.id,s.name,s.archived_at,s.enabled]));
  if(signature!==downloadSourcesSignature){
    downloadSourcesSignature=signature;
    $('#downloadSourceSelect').innerHTML='<option value="">新增来源…</option>'+downloadSources.map(s=>`<option value="${esc(s.id)}">${esc(s.name)} · ${s.archived_at?'已归档':s.enabled?'已启用':'已停用'}</option>`).join('');
    $('#downloadSourceSelect').value=downloadSelected||'';
  }
  const s=downloadSources.find(s=>s.id===downloadSelected);
  const stamp=x=>x?new Date(typeof x==='number'?x*1000:x).toLocaleString():'尚无';
  $('#downloadDiscoveryStatus').textContent=discovery.state==='storage_unavailable'?'云盘暂不可用':s?
    `${s.name} · ${s.archived_at?'已归档':s.enabled?'已启用':'已停用'} · 最近发现成功 ${stamp(s.last_success_at)} · 最近入库 ${stamp(s.last_import_at)}。上轮发现 ${s.last_discovered||0}，排队 ${s.last_queued||0}，未入队 ${s.last_skipped||0}。${s.download_ready===false?' 此来源仅发现书目，正文尚不支持。':''}${s.last_error_code?' 错误：'+s.last_error_code+' · '+(s.last_error_summary||'')+'；'+(s.last_error_hint||''):''}`:
    '新增独立来源；保存不会覆盖已有来源。复制默认停用，归档保留原文与历史任务。';
  renderDownloadSource();
}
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
    showDownloadSources(r.discovery||{});
    $('#downloadSubmit').disabled=!r.configured || !r.enabled;
    const signature=JSON.stringify(r.items);
    if(signature===downloadSignature)return;downloadSignature=signature;
    App.motion.patch($('#downloadTasks'),r.items.map(t=>`<article class="download-task" data-motion-key="download-${esc(t.id)}" data-state="${esc(t.status)}"><div class="download-task-heading"><strong>${esc(t.title)}</strong><span class="mini-badge">${esc(downloadLabels[t.status]||t.status)}</span></div><p class="download-url">${esc(t.url)}</p>${t.source_name?`<p class="meta">来源：${esc(t.source_name)}${t.source_item_id?` · 条目 ${esc(t.source_item_id)}`:''}</p>`:''}<p>${esc(t.message||'已排队，等待采集服务处理')}</p><p class="meta">尝试 ${t.attempts} 次${t.resume_count?` · 恢复 ${t.resume_count} 次`:''}${t.last_success_at?` · 最近成功 ${esc(new Date(t.last_success_at).toLocaleString())}`:''}${t.retry_at?` · 第 ${t.auto_retry_count} 次自动重试 · 预计 ${esc(new Date(t.retry_at*1000).toLocaleString())}`:''}${t.original_recovery?` · 原文待核验（${t.original_recovery.retained?'正文暂存于当前进程':'无内存正文，仅核验云端'}）`:''}${t.bytes?` · ${(t.bytes/1024).toFixed(1)} KiB · 识别到 ${t.chapters} 个有效章节`:''}</p><div class="download-actions">${['failed','interrupted'].includes(t.status)?`<button class="ghost" data-download-error="${esc(t.id)}">查看处理建议</button>`:''}<button class="ghost" data-download-log="${esc(t.id)}">查看任务日志</button>${(t.original_recovery&&t.status!=='cancelled')||t.status==='queued'||t.retry_at?`<button class="ghost" data-download-action="cancel" data-id="${esc(t.id)}">取消后续处理</button>`:''}${t.status==='interrupted'&&!t.original_recovery?`<button class="ghost" data-download-action="resume" data-id="${esc(t.id)}">恢复任务</button>`:''}${['failed','cancelled'].includes(t.status)&&!t.original_recovery?`<button class="ghost" data-download-action="retry" data-id="${esc(t.id)}">重新下载</button>`:''}${t.original_recovery&&t.status!=='cancelled'?`<button class="ghost" data-download-action="reconcile" data-id="${esc(t.id)}">核验原文</button>`:''}${t.file_id?`<button class="ghost" data-download-preview="${esc(t.file_id)}">预览原文</button><button class="solid" data-download-import="${esc(t.file_id)}">设置导入参数</button>`:''}</div></article>`).join('')||'<p class="meta">尚无下载任务。提交第一份书单开始收集。</p>');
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
    }else if(b.id==='downloadSourceDiscard'){
      downloadSourceDirty=false;downloadSourceVersion++;App.saved($('#downloadSourceForm'));renderDownloadSource();
      $('#downloadNotice').textContent='已放弃当前未保存编辑';
    }else if(['downloadSourceNew','downloadSourceCopy','downloadSourceArchive'].includes(b.id)){
      if(downloadSourceDirty)throw new Error('请先保存当前来源，或点击放弃编辑。');
      if(b.id==='downloadSourceNew'){
        downloadSelected='';$('#downloadSourceSelect').value='';renderDownloadSource();
        $('#downloadSourceId').value='source-'+crypto.randomUUID().replaceAll('-','');
        downloadSourceDirty=true;downloadSourceVersion++;
        $('#downloadSourceForm').open=true;$('#downloadSourceName').focus();
      }else{
        if(!downloadEditing)throw new Error('请先选择来源');
        const source=downloadEditing;
        const copying=b.id==='downloadSourceCopy';
        if(copying&&(!downloadCopyRequest||downloadCopyRequest.source!==source.id||downloadCopyRequest.body.revision!==source.revision))downloadCopyRequest={source:source.id,body:{id:'source-'+crypto.randomUUID().replaceAll('-',''),name:(source.name+' 副本').slice(0,80),revision:source.revision}};
        const body=copying?downloadCopyRequest.body:{revision:source.revision};
        const r=await adminApi(downloadRoot+'/discovery/sources/'+encodeURIComponent(source.id)+(copying?'/copy':'/archive'),{method:'POST',body});
        if(copying){downloadSelected=body.id;downloadCopyRequest=null;}
        showDownloadSources(r);
        $('#downloadSourceSelect').value=downloadSelected;
        $('#downloadNotice').textContent=copying?'已复制为停用来源，编辑并确认后启用。':'来源已归档，停止新发现与排队；正在运行的一本允许完成，文件和历史保留。';
        await loadDownloads();
      }
    }else if(b.id==='downloadDiscoverySave'){
      const version=downloadSourceVersion;
      const source={id:$('#downloadSourceId').value.trim(),name:$('#downloadSourceName').value.trim(),adapter:$('#downloadSourceAdapter').value,enabled:$('#downloadSourceEnabled').checked,rights_scope:$('#downloadSourceScope').value.trim(),category:$('#downloadSourceCategory').value.trim(),interval_seconds:Number($('#downloadSourceInterval').value),max_batch:Number($('#downloadSourceLimit').value),update_existing:$('#downloadSourceUpdate').checked,auto_retry_limit:Number($('#downloadSourceRetry').value)};
      const editing=downloadEditing;
      const r=await adminApi(downloadRoot+'/discovery/sources'+(editing?'/'+encodeURIComponent(editing.id):''),{method:editing?'PUT':'POST',body:editing?{...source,revision:editing.revision}:source});
      if(version===downloadSourceVersion){downloadSourceDirty=false;downloadSelected=source.id;App.saved($('#downloadSourceForm'));showDownloadSources(r);$('#downloadSourceSelect').value=source.id;}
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
  finally{b.disabled=b.id==='downloadSubmit'&&!downloadsConfigured;if(!downloadSourceDirty)renderDownloadSource();}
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

async function load(){
  current = await adminApi("/api/admin/system");
  $("#login").hidden=true; $("#panel").hidden=false; $("#logout").hidden=!token;$("#settingsLoading").hidden=true;
  const s=current.storage;
  renderStorage(s);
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
  if(b.closest('[data-mail-editor], #modelServices, #adminKeySettings'))return;
  if(b.closest('[data-panel="downloads"]')&&!b.dataset.section){await downloadClick(b);return;}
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
  }catch(err){toast(err.message,7000);if(/管理口令/.test(err.message)){$("#login").hidden=false;$("#panel").hidden=true;}}
  finally{b.disabled=false;}
});
$("#adminToken").addEventListener("keydown",e=>{if(e.key==="Enter")$("#loginBtn").click();});
const sync=document.createElement('p');sync.className='meta';sync.setAttribute('role','status');$('#storageStatus').after(sync);
let storageChanged=false;
poll(async()=>{
  const next=await adminApi('/api/admin/system');
  // Polling updates status only; it must never re-fill an edited form.
  storageChanged=current&&next.storage.ready!==current.storage.ready;
  renderStorage(next.storage);if(current)current.updates=next.updates;renderUpdates(next.updates);
},{interval:20000,maxDelay:120000,paused:()=>!current||(!token&&sessionState.user?.role!=='admin')||$('#panel').hidden,
  onState:s=>{pollStatus(sync,s);if(storageChanged)sync.textContent+=' · 云盘状态已变化，当前输入已保留；完成编辑后刷新页面以重新载入设置。';}});
sessionReady.then(async()=>{try{await load();}catch(err){$('#settingsLoading').hidden=true;if(err.status===401||err.status===403){$('#login').hidden=false;$('#panel').hidden=true;}else{$('#settingsLoading').hidden=false;$('#settingsLoading').textContent=err.message;}}});

});

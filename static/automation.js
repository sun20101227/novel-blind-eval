App.mount(({ $, api, header, poll, pollStatus, toast, on, document, signal }) => {
  header('/automation');
  const root='/api/admin/automation', labels={queued:'等待处理',running:'正在处理',waiting:'等待读者反馈',failed:'处理失败',paused:'已暂停',interrupted:'已中断',uncertain:'模型结果未确认',budget_wait:'等待每日预算'};
  let selected='', uploadKey='', uploadBody='', lastList='', lastDetail='',preview=null,settings=null;
  const notice = value => $('#autoNotice').textContent=value;
  function invalidate(){preview=null;$('#autoSubmit').disabled=true;$('#autoReview').hidden=true;}
  const body=()=>({title:$('#autoTitle').value,source_id:$('#autoSource').value,source_kind:$('#autoKind').value,genre:$('#autoGenre').value,text:$('#autoText').value,sample_count:Number($('#autoSamples').value),max_rounds:Number($('#autoRounds').value),min_readers:Number($('#autoReaders').value),auto_improve:$('#autoImprove').checked});
  function estimate(){
    const n=Number($('#autoSamples').value), rounds=Number($('#autoRounds').value);
    $('#autoEstimate').textContent=`首轮预计 ${2+2*n} 次模型调用，每个后续版本 ${1+n} 次，全部 ${rounds} 版预计 ${2+2*n+(rounds-1)*(1+n)} 次。失败重试另计；未达到读者门槛不会开始下一版。`;
  }
  async function loadSettings(){
    const s=await api(root+'/settings');
    settings=s;$('#autoEnableWarning').hidden=!s.enabled;
    $('#autoEnabled').checked=s.enabled; $('#autoDaily').value=s.daily_calls; $('#autoPending').value=s.max_pending;
    $('#autoUsage').textContent=`今日已预留 / 调用 ${s.calls_today} 次。请求结果不确定时仍占用预算。`;
    $('#autoEndpoint').value=s.endpoint;
    $('#autoTokenState').textContent=s.token_configured?'已配置专用上传令牌。':'尚未配置专用上传令牌。';
    notice(s.enabled?'自动接收与处理已开启。':'自动接收与处理已关闭，保存开关后生效。');
  }
  async function list(){
    const r=await api(root+'/texts'), signature=JSON.stringify(r);
    if(signature===lastList)return;lastList=signature;
    App.motion.patch($('#autoTasks'),r.items.map(t=>`<button class="ghost automation-task" data-id="${esc(t.id)}"><strong>${esc(t.title)}</strong> · 第 ${t.round} 版 · ${esc(labels[t.status]||t.status)}<br><span class="meta">${esc(t.message || '已保存原文，等待后台处理')}<br>${esc(t.id)}</span></button>`).join('') || '<p class="meta">尚无自动导入任务。</p>');
  }
  async function detail(){
    if(!selected)return;
    const sid=selected, r=await api(root+'/texts/'+sid), target=$('#autoDetail');
    if(sid!==selected)return;
    const signature=JSON.stringify(r);if(signature===lastDetail)return;
    const same=target.dataset.task===sid, expanded=new Map([...target.querySelectorAll('details[data-key]')].map(d=>[d.dataset.key,d.open]));
    lastDetail=signature;target.dataset.task=sid;target.hidden=false;
    App.motion.patch(target,`<h2>${esc(r.title)} · ${esc(labels[r.status]||r.status)}</h2><p>${esc(r.message)}</p>${r.status==='budget_wait'?'<p class="note">每日预算已用完，等待预算恢复。提高预算前请在上方确认额度；恢复仍复用已保存阶段。</p>':r.status==='waiting'?'<p class="note">等待足够的有效读者反馈；未达到门槛时不会生成下一版。</p>':r.status==='paused'?'<p class="note">任务已暂停；继续可能调用模型，原文和历史版本保留。</p>':''}<p class="meta">原文：${r.options.source_kind==='human'?'真人创作':'AI 创作'} · 已预留 / 调用 ${r.calls} 次 · 已知 token ${r.tokens} · 当前版本 ${r.round}/${r.options.max_rounds}</p><p>当前版有效反馈 ${r.feedback.votes} 条，来自 ${r.feedback.readers}/${r.options.min_readers} 位读者。</p><div class="automation-actions">${['failed','paused','interrupted','budget_wait','uncertain'].includes(r.status)?'<button class="solid" data-action="retry">从已保存阶段继续</button>':''}${['queued','running','waiting','budget_wait'].includes(r.status)?'<button class="ghost" data-action="pause">暂停后续处理</button>':''}${r.status==='waiting'&&r.round<r.options.max_rounds?`<button class="solid" data-action="improve" ${r.feedback.sufficient?'':'disabled'}>根据有效反馈生成下一版</button>`:''}</div><p class="meta">同一读者看过揭晓的原文后不会再次拿到该原文；后续版本需要未见过它的新读者。</p>`+
      r.rounds.map(v=>`<details data-key="round-${v.number}" ${v.number===r.round?'open':''}><summary>第 ${v.number} 版${v.variant_id?' · 写法 #'+v.variant_id:''}</summary>${v.variant?`<p><a href="${esc(v.arena_url)}">进入本版竞技场</a> · <a href="/admin">内容管理与完整榜单</a></p><h3>系统提示词</h3><pre class="automation-code">${esc(v.variant.system_prompt)}</pre><h3>写作前提示</h3><pre class="automation-code">${esc(v.variant.final_prefix)}</pre>`:'<p>正在提炼提示词。</p>'}<h3>本版依据的反馈</h3><pre class="automation-code">${esc(JSON.stringify(v.feedback,null,2))}</pre></details>`).join('')+
      '<details data-key="stages"><summary>阶段记录（仅管理员可见）</summary>'+r.steps.map(s=>`<details data-key="step-${s.round}-${esc(s.stage)}"><summary>第 ${s.round} 版 · ${esc(s.stage)}</summary><pre class="automation-code">${esc(s.output)}</pre></details>`).join('')+'</details>',{reset:!same});
    if(same)target.querySelectorAll('details[data-key]').forEach(d=>{if(expanded.has(d.dataset.key))d.open=expanded.get(d.dataset.key);});
  }
  $('#autoSave').onclick=async()=>{const button=$('#autoSave');button.disabled=true;try{await api(root+'/settings',{method:'PUT',body:{enabled:$('#autoEnabled').checked,daily_calls:Number($('#autoDaily').value),max_pending:Number($('#autoPending').value)}});await loadSettings();invalidate();App.saved(button.closest('section'));toast(settings.enabled?'已启用后台处理，任务按预算执行':'已暂停后续处理；已发送请求可能仍在完成');}catch(e){notice(e.message);}finally{button.disabled=false;}};
  on($('#autoEnabled'),'change',()=>{$('#autoEnableWarning').hidden=!$('#autoEnabled').checked;});
  on($('#autoInput'),'input',()=>{invalidate();estimate();});
  on($('#autoInput'),'change',invalidate);
  $('#autoPreviewBtn').onclick=async()=>{
    const button=$('#autoPreviewBtn');button.disabled=true;invalidate();const value=body(),signature=JSON.stringify(value);
    try{
      if(!value.title.trim()||!value.source_id.trim()||!value.source_kind||!value.text.trim())throw new Error('请填写书名、稳定来源编号、原文来源与正文');
      if(![value.sample_count,value.max_rounds].every(n=>Number.isInteger(n)&&n>=1&&n<=5)||!Number.isInteger(value.min_readers)||value.min_readers<3||value.min_readers>50)throw new Error('抽样与版本数为1–5，读者门槛为3–50');
      const [modelData,cfg]=await Promise.all([api('/api/admin/model-groups'),api(root+'/settings')]);
      if(signature!==JSON.stringify(body()))throw new Error('内容已经改变，请重新预览');
      settings=cfg;const routeNames={generation:'生成',analysis:'原文分析',improvement:'提示词改进'};
      const routes=Object.keys(routeNames).map(key=>{const id=modelData.routing[key]||modelData.routing.generation,p=modelData.profiles.find(p=>p.id===id);return {key,p};});
      $('#autoModels').textContent=routes.map(({key,p})=>routeNames[key]+'：'+(p?.name||'未配置')).join(' · ');
      if(routes.some(({p})=>!p?.available))throw new Error('默认用途含未配置或不可用模型，请先到系统设置 → 模型服务处理');
      const first=2+2*value.sample_count,max=first+(value.max_rounds-1)*(1+value.sample_count),remaining=Math.max(0,cfg.daily_calls-cfg.calls_today);
      $('#autoReview').hidden=false;$('#autoReview').textContent=`抽取 ${value.sample_count} 篇；首轮预计 ${first} 次调用，最多 ${value.max_rounds} 版约 ${max} 次（重试另计）。今日剩余预算 ${remaining} 次。${remaining<first?'本轮可能因预算不足暂停，等待预算恢复。':''}${value.auto_improve?'达到反馈门槛后会自动生成下一版。':'下一版须手动确认，不会自动改写。'} 每版至少 ${value.min_readers} 位有效读者。`;
      if(!cfg.enabled)throw new Error('后台接收已暂停；请先在接收与预算中明确启用，再重新预览');
      preview=signature;$('#autoSubmit').disabled=false;$('#autoInputStatus').textContent='预览完成，尚未上传或调用模型。确认后才开始本轮。';App.motion.enter($('#autoReview'));
    }catch(e){$('#autoInputStatus').textContent=e.message;}finally{button.disabled=false;}
  };
  $('#autoToken').onclick=()=>{$('#autoTokenConfirm').hidden=false;};
  $('#autoTokenNo').onclick=()=>{$('#autoTokenConfirm').hidden=true;};
  $('#autoTokenYes').onclick=async()=>{try{const r=await api(root+'/token',{method:'POST'});$('#autoTokenValue').textContent=r.token;$('#autoTokenResult').hidden=false;$('#autoTokenConfirm').hidden=true;await loadSettings();}catch(e){notice(e.message);}};
  $('#autoFile').onchange=async()=>{try{const f=$('#autoFile').files[0];if(!f)return;if(f.size>16*1024*1024)throw new Error('TXT 超过 16 MiB');const raw=await f.arrayBuffer();try{$('#autoText').value=new TextDecoder('utf-8',{fatal:true}).decode(raw);}catch(e){$('#autoText').value=new TextDecoder('gb18030',{fatal:true}).decode(raw);}if(!$('#autoTitle').value)$('#autoTitle').value=f.name.replace(/\.txt$/i,'');invalidate();}catch(e){notice(e.message);}};
  $('#autoSubmit').onclick=async()=>{
    const button=$('#autoSubmit');button.disabled=true;
    try{
      const value=body();if(preview!==JSON.stringify(value))throw new Error('请先预览当前内容与预算');
      const serialized=JSON.stringify(value);if(serialized!==uploadBody){uploadKey=crypto.randomUUID();uploadBody=serialized;}
      const r=await api(root+'/texts',{method:'POST',headers:{'Idempotency-Key':uploadKey},body:value});selected=r.id;
      notice(r.existing?'已找到相同任务，没有重复创建。':'原文已保存云盘，后台任务已排队。');App.saved(button.closest('section'));invalidate();await taskPoll.refresh();
    }catch(e){$('#autoInputStatus').textContent=e.message;}finally{button.disabled=preview===null;}
  };
  $('#autoTasks').onclick=async e=>{const b=e.target.closest('[data-id]');if(!b)return;selected=b.dataset.id;try{await detail();$('#autoDetail').scrollIntoView({behavior:'instant',block:'start'});}catch(e){notice(e.message);}};
  $('#autoDetail').onclick=async e=>{const b=e.target.closest('[data-action]');if(!b)return;b.disabled=true;try{if(b.dataset.action!=='pause'&&!confirm('继续会调用模型。已保存阶段会复用；若上次请求结果未确认，再试可能再次计费。确认继续？'))return;await api(root+'/texts/'+selected+'/'+b.dataset.action,{method:'POST',body:{confirm_retry:b.dataset.action==='retry'}});await taskPoll.refresh();}catch(e){notice(e.message);}finally{b.disabled=false;}};
  $('#autoRefresh').onclick=()=>taskPoll.refresh().catch(e=>notice(e.message));
  on($('#autoSamples'),'input',estimate);on($('#autoRounds'),'input',estimate);estimate();
  const sync=document.createElement('p');sync.className='meta';sync.setAttribute('role','status');$('#autoTasks').before(sync);
  const taskPoll=poll(()=>Promise.all([list(),detail()]),{onState:s=>pollStatus(sync,s)});
  loadSettings().catch(e=>notice(e.message));
});

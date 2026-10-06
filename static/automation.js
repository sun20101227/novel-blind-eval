App.mount(({ $, api, header, poll, pollStatus, toast, on, document, signal }) => {
  header('/automation');
  const root='/api/admin/automation', labels={queued:'等待处理',running:'正在处理',waiting:'等待读者反馈',failed:'处理失败',paused:'已暂停',interrupted:'已中断',budget_wait:'等待每日预算'};
  let selected='', uploadKey='', uploadBody='', lastList='', lastDetail='';
  const notice = value => $('#autoNotice').textContent=value;
  function estimate(){
    const n=Number($('#autoSamples').value), rounds=Number($('#autoRounds').value);
    $('#autoEstimate').textContent=`首轮预计 ${2+2*n} 次模型调用，每个后续版本 ${1+n} 次，全部 ${rounds} 版预计 ${2+2*n+(rounds-1)*(1+n)} 次。失败重试另计；未达到读者门槛不会开始下一版。`;
  }
  async function loadSettings(){
    const s=await api(root+'/settings');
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
    App.motion.patch(target,`<h2>${esc(r.title)} · ${esc(labels[r.status]||r.status)}</h2><p>${esc(r.message)}</p><p class="meta">原文：${r.options.source_kind==='human'?'真人创作':'AI 创作'} · 已预留 / 调用 ${r.calls} 次 · 已知 token ${r.tokens} · 当前版本 ${r.round}/${r.options.max_rounds}</p><p>当前版有效反馈 ${r.feedback.votes} 条，来自 ${r.feedback.readers}/${r.options.min_readers} 位读者。</p><div class="automation-actions">${['failed','paused','interrupted','budget_wait'].includes(r.status)?'<button class="solid" data-action="retry">从已保存阶段继续</button>':''}${['queued','running','waiting','budget_wait'].includes(r.status)?'<button class="ghost" data-action="pause">暂停后续处理</button>':''}${r.status==='waiting'&&r.round<r.options.max_rounds?`<button class="solid" data-action="improve" ${r.feedback.sufficient?'':'disabled'}>根据有效反馈生成下一版</button>`:''}</div><p class="meta">同一读者看过揭晓的原文后不会再次拿到该原文；后续版本需要未见过它的新读者。</p>`+
      r.rounds.map(v=>`<details data-key="round-${v.number}" ${v.number===r.round?'open':''}><summary>第 ${v.number} 版${v.variant_id?' · 写法 #'+v.variant_id:''}</summary>${v.variant?`<p><a href="${esc(v.arena_url)}">进入本版竞技场</a> · <a href="/admin">内容管理与完整榜单</a></p><h3>系统提示词</h3><pre class="automation-code">${esc(v.variant.system_prompt)}</pre><h3>写作前提示</h3><pre class="automation-code">${esc(v.variant.final_prefix)}</pre>`:'<p>正在提炼提示词。</p>'}<h3>本版依据的反馈</h3><pre class="automation-code">${esc(JSON.stringify(v.feedback,null,2))}</pre></details>`).join('')+
      '<details data-key="stages"><summary>阶段记录（仅管理员可见）</summary>'+r.steps.map(s=>`<details data-key="step-${s.round}-${esc(s.stage)}"><summary>第 ${s.round} 版 · ${esc(s.stage)}</summary><pre class="automation-code">${esc(s.output)}</pre></details>`).join('')+'</details>',{reset:!same});
    if(same)target.querySelectorAll('details[data-key]').forEach(d=>{if(expanded.has(d.dataset.key))d.open=expanded.get(d.dataset.key);});
  }
  $('#autoSave').onclick=async()=>{try{await api(root+'/settings',{method:'PUT',body:{enabled:$('#autoEnabled').checked,daily_calls:Number($('#autoDaily').value),max_pending:Number($('#autoPending').value)}});await loadSettings();App.saved($('#autoSave').closest('section'));toast('设置已保存');}catch(e){notice(e.message);}};
  $('#autoToken').onclick=()=>{$('#autoTokenConfirm').hidden=false;};
  $('#autoTokenNo').onclick=()=>{$('#autoTokenConfirm').hidden=true;};
  $('#autoTokenYes').onclick=async()=>{try{const r=await api(root+'/token',{method:'POST'});$('#autoTokenValue').textContent=r.token;$('#autoTokenResult').hidden=false;$('#autoTokenConfirm').hidden=true;await loadSettings();}catch(e){notice(e.message);}};
  $('#autoFile').onchange=async()=>{try{const f=$('#autoFile').files[0];if(!f)return;if(f.size>16*1024*1024)throw new Error('TXT 超过 16 MiB');const raw=await f.arrayBuffer();try{$('#autoText').value=new TextDecoder('utf-8',{fatal:true}).decode(raw);}catch(e){$('#autoText').value=new TextDecoder('gb18030',{fatal:true}).decode(raw);}if(!$('#autoTitle').value)$('#autoTitle').value=f.name.replace(/\.txt$/i,'');}catch(e){notice(e.message);}};
  $('#autoSubmit').onclick=async()=>{
    const button=$('#autoSubmit');button.disabled=true;
    try{
      const body={title:$('#autoTitle').value,source_id:$('#autoSource').value,source_kind:$('#autoKind').value,genre:$('#autoGenre').value,text:$('#autoText').value,sample_count:Number($('#autoSamples').value),max_rounds:Number($('#autoRounds').value),min_readers:Number($('#autoReaders').value),auto_improve:$('#autoImprove').checked};
      const serialized=JSON.stringify(body);if(serialized!==uploadBody){uploadKey=crypto.randomUUID();uploadBody=serialized;}
      const r=await api(root+'/texts',{method:'POST',headers:{'Idempotency-Key':uploadKey},body});selected=r.id;
      notice(r.existing?'已找到相同任务，没有重复创建。':'原文已保存云盘，后台任务已排队。');App.saved(button.closest('section'));await taskPoll.refresh();
    }catch(e){notice(e.message);}finally{button.disabled=false;}
  };
  $('#autoTasks').onclick=async e=>{const b=e.target.closest('[data-id]');if(!b)return;selected=b.dataset.id;try{await detail();$('#autoDetail').scrollIntoView({behavior:'instant',block:'start'});}catch(e){notice(e.message);}};
  $('#autoDetail').onclick=async e=>{const b=e.target.closest('[data-action]');if(!b)return;b.disabled=true;try{await api(root+'/texts/'+selected+'/'+b.dataset.action,{method:'POST'});await taskPoll.refresh();}catch(e){notice(e.message);b.disabled=false;}};
  $('#autoRefresh').onclick=()=>taskPoll.refresh().catch(e=>notice(e.message));
  on($('#autoSamples'),'input',estimate);on($('#autoRounds'),'input',estimate);estimate();
  const sync=document.createElement('p');sync.className='meta';sync.setAttribute('role','status');$('#autoTasks').before(sync);
  const taskPoll=poll(()=>Promise.all([list(),detail()]),{onState:s=>pollStatus(sync,s)});
  loadSettings().catch(e=>notice(e.message));
});

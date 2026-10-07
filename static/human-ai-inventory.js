App.mount(({ $, api, header, sessionReady, poll, on, signal })=>{
  header('/long-context');
  const form=$('#inventoryForm'), status=$('#inventoryStatus'), root='/api/admin/human-ai/inventory';
  const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const states={queued:'已排队',running:'准备中',ready:'可领取',claimed:'已领取',cancelled:'已取消',failed:'失败待核对',uncertain:'结果未知，需核对计费',budget_wait:'等待预算或时段'};
  const stages={queued:'等待调度',selecting:'选择合格原文',extracting:'提炼写作提示',generating:'生成对照文章',ready:'已确认保存',claimed:'已领取',cancelled:'已停止',uncertain:'等待人工核对'};
  const service={disabled:'计划已停用',paused:'全站后台已暂停',storage_wait:'等待云盘恢复',worker_stopped:'调度器未启动，请管理员检查服务启动日志',schedule_wait:'等待运行时段',budget_wait:'等待每日预算恢复',scheduled:'服务端按计划检查并补货'};
  let busy=false,loading=false,dirty=false,initialized=false,canEdit=false,profiles=[],revision=0;
  const alive=()=>!signal?.aborted;
  function fillModels(selected){
    const field=form.elements.namedItem('profile_id');
    field.innerHTML='<option value="">保存时使用默认生成模型</option>'+profiles.map(p=>`<option value="${esc(p.id)}" ${p.available?'':'disabled'}>${esc(p.name)}${p.available?'':'（不可用）'}</option>`).join('');
    if(selected&&!profiles.some(p=>p.id===selected))field.innerHTML+=`<option value="${esc(selected)}" disabled>原绑定已不可用（保留旧任务）</option>`;
    field.value=selected||'';
  }
  function render(data,fill=false){
    const p=data.plan;canEdit=data.can_edit===true;
    $('#inventoryFields').disabled=!canEdit;$('#inventorySave').disabled=busy||!canEdit;
    $('#inventoryPermission').textContent=canEdit?'主管理员：可配置这个全站库存计划。':'当前为只读查看；配置需要主管理员登录会话。';
    if(fill||!initialized){
      for(const k of ['max_pending','interval_seconds','daily_calls','daily_tokens'])form.elements.namedItem(k).value=p[k]??'';
      fillModels(p.profile_id);
      form.elements.namedItem('enabled').value=p.enabled?'yes':'no';
      form.elements.namedItem('window').value=p.schedule?'scheduled':'all';
      if(p.schedule)for(const k of ['start','end','utc_offset','weekdays'])form.elements.namedItem(k).value=k==='weekdays'?p.schedule[k].join(','):p.schedule[k];
      $('#inventoryAccounts').innerHTML=data.accounts.map(a=>`<label><input type="checkbox" name="owner" value="${esc(a.participant_id)}" ${p.owners.includes(a.participant_id)?'checked':''}>${esc(a.username)}</label>`).join('');
      dirty=false;initialized=true;
    }
    const names=Object.fromEntries(data.accounts.map(a=>[a.participant_id,a.username]));
    $('#inventoryModels').textContent=`已保存的生成模型：${p.model_snapshot?.model||'尚未保存冻结配置'}。提炼模型：${data.extraction?.available?data.extraction.model:'默认模型当前不可用'}（系统默认 analysis，未设置时回退默认生成模型）。`;
    $('#inventorySummary').textContent=`今日调用 ${data.usage.calls} 次 · 预留 ${data.usage.reserved_tokens} token\n${data.inventory.map(r=>`${names[r.owner]||'已移除账号'} · ${states[r.status]||r.status} · ${r.count} 份`).join('\n')||'暂无库存'}`;
    $('#inventoryTasks').innerHTML=(data.tasks||[]).map(t=>`<article><h3>${esc(names[t.owner]||'已移除账号')} · ${esc(states[t.status]||t.status)}</h3><p>${esc(stages[t.stage]||t.stage)} · 生成：${esc(t.generation_model||'待绑定')} · 提炼：${esc(t.extraction_model||'选取原文时冻结')}</p><p>${esc(t.error||'')} ${t.error_code?'错误编号：'+esc(t.error_code):''}</p><small>任务 ${esc(t.id)} · 修订 ${esc(t.revision)} · 更新 ${esc(t.updated_at)}</small></article>`).join('')||'<p>暂无准备任务；启用后由后台自动准备，无需读者先进入擂台。</p>';
    $('#inventoryService').textContent=`${service[data.service_state]||'等待服务端状态'}。下次库存检查：${data.next_due?new Date(data.next_due*1000).toLocaleString():'下次调度轮询'}。`;
    status.textContent=dirty?'状态已刷新；保留尚未保存的配置。':'配置与状态已读取。';
  }
  async function load(){if(busy||loading||!alive())return;loading=true;const observed=revision;try{const data=await api(root);if(alive()&&!busy&&observed===revision)render(data,!dirty);}catch(e){if(alive()&&observed===revision)status.textContent=e.message;}finally{loading=false;}}
  for(const event of ['input','change'])on(form,event,()=>{dirty=true;status.textContent='配置尚未保存；后台状态仍会刷新。';});
  on(form,'submit',async e=>{
    e.preventDefault();if(busy||!canEdit||!alive())return;
    const values=new FormData(form), body={enabled:values.get('enabled')==='yes',owners:values.getAll('owner'),profile_id:form.elements.namedItem('profile_id').value||null,schedule:null};
    for(const k of ['max_pending','interval_seconds','daily_calls','daily_tokens'])body[k]=Number(values.get(k));
    if(values.get('window')==='scheduled')body.schedule={utc_offset:Number(values.get('utc_offset')),start:values.get('start'),end:values.get('end'),weekdays:String(values.get('weekdays')).split(/[,，\s]+/).filter(Boolean).map(Number)};
    revision++;busy=true;$('#inventorySave').disabled=true;$('#inventoryFields').disabled=true;
    try{const data=await api(root,{method:'PUT',body});if(alive())render(data,true);}catch(err){if(alive())status.textContent=err.message;}finally{busy=false;if(alive()){$('#inventorySave').disabled=!canEdit;$('#inventoryFields').disabled=!canEdit;}}
  });
  on($('#inventoryRefresh'),'click',load);
  sessionReady.then(async()=>{
    try{profiles=(await api('/api/admin/model-groups')).profiles||[];}catch(e){if(alive())$('#inventoryModelError').textContent='模型列表读取失败：'+e.message+'。可刷新页面重试；已冻结任务保留。';}
    if(alive())poll(load,{interval:5000});
  }).catch(e=>{if(alive())status.textContent=e.message;});
});
